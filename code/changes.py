"""The changes a break can make to a device, and how each is put back.

tv.py makes changes in order and undoes the last one first. When a device reports its state, Muter can skip changes
the viewer made first or undid. Volume always needs a starting level. Mute also supports a blind toggle, which can
only be flipped back during the same run.
"""
import asyncio
import json
import logging
from functools import partial

from parts import POLL, PROBE, PUSH, READS, Uncertain, private_file

log = logging.getLogger("muter")
UNKNOWN = object()  # not read yet
SCREEN_TIMEOUT = 10  # a last resort, so a stuck picture change can't hold up the sound. Drivers limit each command
SETTLE = 2  # seconds a device may take to report a change
ROUNDING = 5  # how far from the level Muter asked for a device may land, during a fade
ASK_AGAIN = 0, 0.3, 0.7, 1  # seconds before each check that a device is back as it was, since some are slow to say


class Change:
    """One thing a break changes on a device, from its old value (`before`) to the wanted one (`to`). look(), make(),
    and put_back() raise if they can't reach the device, and carry on when called again."""
    kind = ""         # what it changes, as in Event (parts.py)
    usual = None      # the normal value, for a device that can't say. With UNKNOWN, it's left alone then
    last = False      # True to put it back only after everything else
    signs = False, False  # whether the device shows a sign, such as a volume bar, when it's made and when it's undone
    looks = False     # whether to read the value before putting it back, in case the viewer changed it. It's off for
                      # mute, where the sound must come back at once
    lasting = True    # whether a newly started Muter could still put it back safely
    confirms = False  # whether to ask the device afterwards that it really went back
    settle = SETTLE   # seconds after making it before checking whether the viewer undid it

    def __init__(self, device, to):
        self.device, self.to, self.before = device, to, UNKNOWN
        self.tried = self.made = False
        self.unsure = False  # put back, but not confirmed yet
        self.found_back = False  # the viewer had already put it back

    async def read(self):
        """The current value, or None if the device can't say."""
        return None

    async def set(self, value):
        """Sets the value. Setting it twice must do no harm. Returns False if the device says it was like that
        already."""
        raise NotImplementedError

    @property
    def stands(self):
        """Whether Muter changed it, or is about to, so it needs putting back."""
        return self.before is not UNKNOWN and self.before != self.to

    async def look(self):
        if self.before is UNKNOWN:
            now = await self.read()
            self.before = self.usual if now is None else now

    async def make(self):
        if self.stands:
            again, self.tried = self.tried, True  # from here on, the change may have happened, even if this fails
            if await self.set(self.to) is False and not again:
                self.before = self.to  # the viewer had it like that
        self.made = True

    async def put_back(self):
        if self.tried and self.stands and not (self.looks and self.made and await self.taken_over()):
            first, self.made = self.made, False
            # If the device says it was like that already, the viewer got there first.
            self.found_back = await self.set(self.before) is False and first
            self.unsure = self.confirms
        if not self.unsure:
            self.forget()

    async def confirm(self):
        """Retry restoration if the device still reports our change after the settling period.
        Keep an unverified toggle pending until it can be read safely."""
        if not self.unsure:
            return
        for wait in ASK_AGAIN:
            if wait:
                await asyncio.sleep(wait)
            try:
                if not self.still_changed(await self.read()):
                    break
            except OSError:
                if getattr(self, "how", None) == "toggle":
                    raise
                break
        else:
            raise OSError(f"{self.device.name} took the command, but its {self.kind} hasn't gone back")
        self.forget()

    def still_changed(self, now):
        return now is not None and now == self.to

    def forget(self):
        self.before, self.tried, self.made, self.unsure = UNKNOWN, False, False, False

    async def taken_over(self):
        """Whether the viewer has changed it since."""
        now = await self.read()
        return now != self.to and not (now is None and self.before == self.usual)

    async def taken_back(self, alone):
        """Whether the viewer has undone it, as far as the device can say. Called every so often during a break.
        `alone` is whether it's the break's only change."""
        return False

    def saved(self):
        """What to save on disk (Kept)."""
        return {"device_id": self.device.device_id, "device": self.device.kind, "kind": self.kind, "to": self.to,
                "before": self.before}


class Mute(Change):
    """Mute. `how` is "set" for separate on and off commands, "toggle" for one command that flips it on a device that
    can say whether it's muted, or "blind" for one that can't."""
    kind, usual, confirms = "mute", False, True

    def __init__(self, device, to=True, how=""):
        super().__init__(device, to)
        self.how = how or device.abilities.sound.mute
        self.lasting = self.how != "blind"
        if device.abilities.sound.reads_mute == PROBE:
            self.settle = 0  # it answers along with the command, so its answer is never late
        self.pending = None  # a toggle whose effect has yet to appear in the push cache
        self.flipped = self.lost = False  # whether Muter has it muted, for "blind", where only Muter keeps count

    def saved(self):
        return {**super().saved(), "how": self.how}  # a device that's off may not say what it can do

    async def read(self):
        now = await self.device.get_mute() if self.device.abilities.sound.reads_mute in READS else None
        if self.how == "toggle" and type(now) is not bool:
            raise OSError(f"Waiting for {self.device.name} to report mute. Check the sound with the remote.")
        return now

    async def set(self, on):
        if self.how == "set":
            return await self.device.set_mute(on)
        if self.how == "toggle":
            now = await self.read()
            if self.pending is not None and now != self.pending:
                raise OSError(f"Waiting for {self.device.name} to confirm mute. Check the sound with the remote.")
            self.pending = None
            if now == on:
                return False
            if self.device.abilities.sound.reads_mute == PUSH:
                self.pending = on
            try:
                await self.device.toggle_mute()
            except Uncertain:
                raise
            except OSError:  # nothing reached the device
                self.pending = None
                raise
        elif self.flipped != on and not self.lost:
            try:
                await self.device.toggle_mute()
            except (Uncertain, asyncio.CancelledError):
                self.lost = True  # it may or may not have flipped, so another flip could go the wrong way
                raise
            self.flipped = on

    async def taken_back(self, alone):
        """Some devices only say whether a command changed anything, so the only way to check is to mute again, which
        can show the mute sign. Muter does that only if the screen was changed too. Otherwise the viewer's remote has
        already brought everything back, and Muter finds out when it unmutes (found_back)."""
        reads = self.device.abilities.sound.reads_mute
        if reads == PROBE and self.how == "set" and not alone:
            back = await self.device.set_mute(True) is True
        else:
            back = reads == POLL and self.how != "blind" and await self.device.get_mute() is False
        if back:
            self.before = False  # respect the viewer's unmute even if the probe muted the device again
        return back


class Volume(Change):
    """The volume. `to` is a function that works out the new level from the current one. `down` and `up` each give the
    seconds to take, and whether to keep the volume bar off the screen."""
    kind, looks, confirms = "volume", True, True

    def __init__(self, device, to, down=(0, False), up=(0, False)):
        super().__init__(device, to)
        self.down, self.up = down, up
        self.landed = None  # the level the device settled on, which it may have rounded

    async def make(self):
        await super().make()
        if self.tried and self.landed is None and self.device.abilities.sound.reads_volume == POLL:
            # A polled device may round to a different level. A push cache can still hold an old value.
            try:
                level = await self.read()
            except OSError:
                return
            if level != self.before:
                self.landed = level

    def is_muters(self, level):
        """Whether this is the level Muter set or, until that's known, close enough to it."""
        if self.landed is not None:
            return level == self.landed
        return abs(level - self.to) <= 2

    async def taken_back(self, alone):
        if not self.stands:
            return False
        now = await self.read()
        if self.landed is None and now == self.before:
            return False  # it may be slow to report the change
        back = not self.is_muters(now)
        if not back:
            self.landed = now
        return back

    def forget(self):
        super().forget()
        self.landed = None

    async def taken_over(self):
        now = await self.read()
        return now != self.before and not self.is_muters(now)

    def still_changed(self, now):
        return now != self.before and self.is_muters(now) and not self.is_muters(self.before)

    async def read(self):
        sound = self.device.abilities.sound
        if sound.reads_volume not in READS:
            raise OSError(f"{self.device.name} hasn't confirmed it can report the volume")
        level = await self.device.get_volume()
        if type(level) is not int or level not in (sound.levels or range(101)):
            raise OSError(f"{self.device.name} didn't report a usable volume")
        return level

    async def look(self):
        if self.before is UNKNOWN:
            now = await self.read()
            if self.device.abilities.sound.reads_mute in READS and await self.device.get_mute():
                self.to = now  # the viewer has muted it
            elif callable(self.to):
                self.to = self.to(now)
            self.before = now

    async def set(self, level):
        """Sets the level at once, or gradually, with at most ten steps a second."""
        seconds, quiet = self.down if level == self.to else self.up
        direct = self.device.abilities.sound.levels and not seconds  # so there's no need to ask for the level first
        start = now = reported = level if direct else await self.read()
        moves = min(abs(level - start), max(1, int(seconds * 10))) if seconds else 1
        for number in range(1, moves + 1):
            goal, was = start + round((level - start) * number / moves), now
            now = await self.move(now, goal, quiet)
            if now == was != goal:
                return  # it won't go any further
            if number < moves:
                await asyncio.sleep(seconds / moves)
                if self.device.abilities.sound.reads_volume == POLL:
                    last, reported = reported, await self.read()
                    # A device may round the level or be slow to report it. Anything else was the viewer.
                    if not min(last, now) - ROUNDING <= reported <= max(last, now) + ROUNDING:
                        self.landed = now
                        return

    async def move(self, now, level, quiet):
        """Returns the level afterwards."""
        if self.device.abilities.sound.levels:
            await self.device.set_volume(level, quiet=quiet)
            return level
        return now + await self.device.step_volume(level - now, quiet=quiet) if level != now else now


class Soften(Change):
    """A night or speech mode."""
    kind, usual, confirms = "soften", False, True

    @property
    def mode(self):
        return self.device.abilities.sound.soften[0]

    async def read(self):
        try:
            return await self.device.get_soften(self.mode)
        except OSError:  # not every model can report it
            return None

    async def set(self, on):
        await self.device.set_soften(self.mode, on)


class Setting(Change):
    """Any other setting, by name (`kind`). The driver has set_NAME(value), and get_NAME() if it can report the value.
    That returns None or "" if it can't tell just now.

    `usual`, `looks`, and the rest are as in Change. `reads` is False if the reported value can't be set again. `wait`
    is how many seconds to leave what's on screen before the change."""

    def __init__(self, device, to, kind, usual=None, reads=True, looks=False, last=False, lasting=True, confirms=False,
                 wait=0):
        super().__init__(device, to)
        self.kind, self.usual, self.reads, self.looks, self.last = kind, usual, reads, looks, last
        self.lasting, self.confirms, self.wait = lasting, confirms, wait

    def saved(self):
        return {**super().saved(), "last": self.last, "looks": self.looks}

    async def read(self):
        ask = getattr(self.device, f"get_{self.kind}", None) if self.reads else None
        async with asyncio.timeout(SCREEN_TIMEOUT):
            now = await ask() if ask else None
        if self.kind == "input" and self.tried and not now:
            raise OSError(f"Waiting for {self.device.name} to report the selected input")
        return None if now == "" else now

    async def set(self, value):
        if self.wait and value == self.to:
            await asyncio.sleep(self.wait)
        async with asyncio.timeout(SCREEN_TIMEOUT):
            await getattr(self.device, f"set_{self.kind}")(value)


KINDS = {change.kind: change for change in (Mute, Volume, Soften)}


class Kept:
    """Save pending device changes for recovery after a restart. Without a `file`, save nothing."""

    def __init__(self, file=None):
        self.file, self.saved = file, []
        self.strays = []  # changes to devices that aren't in the settings now, kept in case they return

    def save(self, changes):
        """Replace the file atomically. Skip fsync on the mute path, so sudden power loss can lose recent changes."""
        saved = self.strays + [change.saved() for change in changes if change.lasting and change.stands]
        if not self.file or saved == self.saved:
            return
        try:
            if saved:
                with private_file(self.file) as file:
                    file.write(json.dumps(saved).encode())
            else:
                self.file.unlink(missing_ok=True)
        except OSError as error:
            raise OSError(f"Can't update the recovery file {self.file}: {error}") from error
        self.saved = saved

    def read(self, devices):
        """What Muter changed on `devices`, and didn't put back before it stopped."""
        by_id, changes, self.strays = {device.device_id: device for device in devices}, [], []
        if self.file and len(by_id) != len(devices):
            raise ValueError("Recovery needs a unique device_id for each device")
        try:
            self.saved = json.loads(self.file.read_text()) if self.file and self.file.exists() else []
            for item in self.saved:
                device = by_id.get(item["device_id"])
                if not device or device.kind != item.get("device") or not hasattr(device, f"set_{item['kind']}"):
                    self.strays.append(item)
                    continue
                change = KINDS.get(item["kind"], partial(Setting, kind=item["kind"]))(device, item["to"])
                change.before, change.tried, change.made = item["before"], True, True
                for name in {"how", "last", "looks"} & set(item):
                    setattr(change, name, item[name])
                changes.append(change)
        except (OSError, ValueError, KeyError, TypeError) as error:
            log.warning("Can't read what was changed on the TV before: %s", error)
            self.strays = []
            return []
        return changes
