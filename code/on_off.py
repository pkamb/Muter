"""Track whether detection is enabled. The audio input can still receive samples while detection
is off. Speaker activation relies on those samples to recognize a new connection.

The quiet and daily timers restore the startup state. In always mode this turns detection back
on after a manual off. In speaker and control modes it turns detection off.
"""
import datetime
import re
import time

TURN_ON = ("speaker", "control", "always")
OFF_WHEN_QUIET = 2   # hours
# Seconds. If a speaker reconnects this soon after the last sound, it may be a change of app, not someone choosing
# Muter.
GAP = 300
CLOCK_SET = 60       # seconds. If the clock jumps more than this, it was just set, as after the Raspberry Pi starts


class OnOff:
    """Track detection on the event loop. Controls work in every mode. In "speaker" mode a new
    connection can also enable detection. In "always" mode detection starts enabled."""

    def __init__(self, turn_on="speaker", off_at="", off_when_quiet=OFF_WHEN_QUIET):
        """`off_at` is a time of day, or "" for never. `off_when_quiet` is in hours, or 0 for never."""
        self.turn_on, self.off_at, self.off_when_quiet = turn_on, clock(off_at), off_when_quiet
        self.usual = self.on = turn_on == "always"  # the state it returns to by itself
        self.pressed_off = False  # whether someone turned it off, rather than Muter
        self.fresh = False  # whether a different show may be on: it was just turned on, or nothing had played for hours
        self.since = time.monotonic()  # when it was last turned on or off
        self.heard = self.connection = None  # when it last heard sound, and over which connection
        self.looked, self.due = (time.time(), self.since), False  # for off_at: the last check, and whether it's past

    def turn(self, on, why=None):
        self.on, self.pressed_off, self.since, self.due, self.fresh = on, False, time.monotonic(), False, on
        return why

    def over(self):
        """Return "quiet" for off_when_quiet, "morning" for off_at (any time of day), or None."""
        now, wall = time.monotonic(), time.time()
        if self.off_at:
            morning = datetime.datetime.combine(datetime.date.fromtimestamp(wall), self.off_at)
            if morning.timestamp() > wall:
                morning -= datetime.timedelta(days=1)
            was, then = self.looked
            clock_set = abs((wall - was) - (now - then)) > CLOCK_SET
            self.due |= not clock_set and was < morning.timestamp() <= wall
        self.looked = wall, now
        if self.off_when_quiet and now - max(self.heard or 0, self.since) >= self.off_when_quiet * 3600:
            return "quiet"
        return "morning" if self.due else None

    def press(self, on=None):
        """A control was used. `on` is what it asked for, or None to switch. Returns whether anything changed."""
        on = not self.on if on is None else on
        if on == self.on:
            self.since = time.monotonic() if on else self.since
            return False
        self.turn(on)
        self.pressed_off = not on
        return True

    def check(self, hidden=False):
        """Restore the startup state when a timer expires. Wait until the break is no longer hidden.
        Return "quiet" or "morning" for detection off, "back" for on, or None for no change."""
        over, why = self.over(), None
        if over and not hidden:
            if self.on != self.usual:
                why = self.turn(self.usual, "back" if self.usual else over)
            self.pressed_off = self.due = False
        return why

    def hear(self, connection=0):
        """Called for each second of sound, before the detector. `connection` counts how many times something
        connected to Muter as a speaker. Return "chosen" if that enabled detection, or None."""
        now, why = time.monotonic(), None
        gap = now - self.heard if self.heard is not None else GAP
        if self.off_when_quiet and gap >= self.off_when_quiet * 3600:
            self.fresh = True  # in "always" mode, it stayed on
        if self.turn_on == "speaker" and connection != self.connection:
            if not self.on and (not self.pressed_off or gap >= GAP):
                why = self.turn(True, "chosen")
            elif self.on and gap >= GAP:
                self.since = now
        self.heard, self.connection = now, connection
        return why

    def describe(self, ways=()):
        """Describe how to turn detection on and off. `ways` is what each control needs, such as "press the key"."""
        ways = (["choose Muter as a speaker"] if self.turn_on == "speaker" else []) + [way for way in ways if way]
        ways = list(dict.fromkeys(ways))
        ends = [f"once nothing has played for {hours(self.off_when_quiet)}"] if self.off_when_quiet else []
        ends += [f"at {self.off_at:%H:%M}"] if self.off_at else []
        if self.usual:
            said = f"Detection starts on. To turn it off, {either(ways + ['run ./muter off'])}."
            return said + (f" Then it comes back on {either(ends)}." if ends else "")
        said = f"Detection is off until you {either(ways or ['run ./muter on'])}."
        return said + (f" It turns itself off {either(ends)}." if ends else "")


def clock(text):
    """A time of day, such as "6:00", or None for "". Raises ValueError."""
    if isinstance(text, datetime.time):  # TOML has its own type for times, without quotes
        return text
    if text in ("", 0, False, None):
        return None
    match = re.fullmatch(r"(\d{1,2}):(\d\d)", str(text).strip())
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise ValueError(f"on_off.off_at is a time of day such as \"6:00\", or \"\" for never, not {text}")
    return datetime.time(int(match[1]), int(match[2]))


def hours(number):
    return f"{number:g} hour{'s' * (number != 1)}"


def either(words):
    return " or ".join(words) if len(words) < 3 else f"{', '.join(words[:-1])}, or {words[-1]}"


__all__ = ["OFF_WHEN_QUIET", "TURN_ON", "OnOff"]
