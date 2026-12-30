"""What a break does to the sound: what the viewer wants (Wanted), which device does it, and how.

It works from the abilities each driver lists, and never contacts a device. tv.py makes the changes. The screen is
separate (screen.py).
"""
import re
from dataclasses import dataclass

from changes import Mute, Setting, Soften, Volume
from parts import HIDE, KEEP, LOWER, MUTE, PROBE, READS, SHOW, SOFTEN, SOUNDS, Unsupported, word_list


@dataclass(frozen=True)
class Lower:
    """How far to lower the volume: by steps, by a share of the current level, to a level, or to a share of the top
    level."""
    amount: float = 10
    unit: str = "steps"  # "steps", "%", "level", or "% of top"

    @classmethod
    def parse(cls, text):
        words = str(text).strip().lower()
        found = re.fullmatch(r"(to\s+)?(\d+(?:\.\d+)?)\s*(%|steps?)?", words)
        if not found:
            raise ValueError(f'Lower by "10 steps", "50%", "to 8", or "to 20%", not "{text}"')
        to, amount, unit = found.groups()
        amount = float(amount)
        if to:
            if unit and unit.startswith("step"):
                raise ValueError(f'"to" goes with a level or a share: "to 8" or "to 20%", not "{text}"')
            unit = "% of top" if unit == "%" else "level"
        else:
            unit = "%" if unit == "%" else "steps"
        if unit == "steps" and not 1 <= amount <= 100 or unit.startswith("%") and not 0 <= amount <= 100:
            raise ValueError(f'Lower by 1 to 100 steps, or 0 to 100%, not "{text}"')
        return cls(amount, unit)

    def target(self, now, top, bottom=0):
        """The level to lower to from `now`, never above it."""
        if self.unit == "steps":
            goal = now - self.amount
        elif self.unit == "%":
            goal = now * (1 - self.amount / 100)
        elif self.unit == "level":
            goal = self.amount
        else:
            goal = top * self.amount / 100
        return min(now, max(bottom, round(goal)))

    def __str__(self):
        amount = f"{self.amount:g}"
        return {"steps": f"by {amount} steps", "%": f"by {amount}%", "level": f"to {amount}",
                "% of top": f"to {amount}% of the top"}[self.unit]


@dataclass(frozen=True)
class Wanted:
    """What to do to the sound in a break, whatever the devices."""
    sound: str = MUTE              # MUTE, LOWER, SOFTEN, or KEEP
    lower: Lower = Lower()
    fade_down: float = 0           # seconds to take lowering the volume. 0 is at once
    fade_up: float = 0             # seconds to take bringing it back
    volume_bar: str = "auto"       # whether the TV shows its mute sign and volume bar: auto, show, or hide

    def __post_init__(self):
        if isinstance(self.lower, str):
            object.__setattr__(self, "lower", Lower.parse(self.lower))
        checks = [
            (self.sound in SOUNDS, f"Sound is {', '.join(SOUNDS)}, not {self.sound}"),
            (self.fade_down >= 0 and self.fade_up >= 0, "Fade down and fade up are numbers of seconds"),
            (self.volume_bar in ("auto", SHOW, HIDE), "volume_bar is auto, show, or hide"),
        ]
        for ok, problem in checks:
            if not ok:
                raise ValueError(problem)

    def __str__(self):
        return {MUTE: "mute", LOWER: f"lower the volume {self.lower}", SOFTEN: "soften the sound",
                KEEP: "leave the sound"}[self.sound]


def choose_sound(devices, wanted):
    """Every device that can do what's wanted, and how, best first, since the one playing the sound can change. Also
    returns notes on what may go wrong. Raises Unsupported, saying why, if none can."""
    devices = [d for d in devices if "sound" in d.jobs]
    if wanted.sound == KEEP:
        return [], []
    if not devices:
        raise Unsupported('Give a device the sound job or set sound = "keep" for picture changes only.')
    names = word_list([d.name for d in devices], "or")
    if wanted.sound == MUTE:
        ladder = [("set", lambda s: s.mute == "set"),
                  ("toggle", lambda s: s.mute == "toggle" and s.reads_mute in READS),
                  ("zero", lambda s: s.levels is not None and 0 in s.levels and s.reads_volume in READS),
                  ("blind", lambda s: s.mute == "toggle")]
        # Keep each device's best method. Methods come in order of preference, then devices in the order of the
        # settings.
        best = {}
        for how, fits in ladder:
            for device in devices:
                if device not in best and fits(device.abilities.sound):
                    best[device] = how
        options = list(best.items())
        if not options:
            raise Unsupported(f"{names} can't mute")
        notes = [f"{device.name} can't say whether it's muted. Use ./muter show to hear the rest of a break. "
                 "Unmuting with the remote can leave the show muted."
                 for device, how in options if how == "blind"]
        return options, notes
    if wanted.sound == LOWER:
        # Counting key presses can't tell us how many actually lowered the volume before it reached zero.
        options = [(d, "to") for d in devices if d.abilities.sound.reads_volume in (*READS, PROBE)
                   and (d.abilities.sound.levels or d.abilities.sound.steps)]
        if not options:
            raise Unsupported(f"{names} can't turn the volume down and report the level. Use mute or another device.")
        return options, []
    options = [(d, "soften") for d in devices if d.abilities.sound.soften]
    if not options:
        raise Unsupported(f"{names} can't soften the sound (that takes a soundbar with a night or speech mode)")
    return options, []


def sound_changes(device, how, wanted):
    """What a break changes on this device, in order."""
    can, down, up = device.abilities.sound, wanted.volume_bar, wanted.volume_bar
    if down == "auto":
        down, up = SHOW, SHOW if how == "to" else HIDE
    first = []
    if down == HIDE and can.quiet == "messages off":
        first.append(Setting(device, False, "messages", usual=True, last=True))
    main = change(device, how, wanted, down == HIDE and can.quiet == "flag", up == HIDE and can.quiet == "flag")
    main.signs = not first and how != "soften", up == SHOW
    return [*first, main]


def change(device, how, wanted, quiet_down, quiet_up):
    if how == "soften":
        return Soften(device, True)
    if how == "zero":
        return Volume(device, 0, (0, quiet_down), (0, quiet_up))
    fades = (wanted.fade_down, quiet_down), (wanted.fade_up, quiet_up)
    if how == "to":
        sound = device.abilities.sound
        bottom = sound.levels[0] if sound.levels else 0
        return Volume(device, lambda now: wanted.lower.target(now, sound.top, bottom), *fades)
    return Mute(device, how=how)
