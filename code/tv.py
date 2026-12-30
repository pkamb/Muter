"""Coordinate the devices for one break.

Choose the targets when the break starts. Keep the same Change objects until restoration finishes
so retries know which operations ran. Sound changes come first. Optional screen effects supply
their own changes. See put_back() for the order when the viewer intervenes.
"""
import asyncio
import logging
import time

from changes import Change, Kept, Mute, Volume
from parts import READS, Abilities, Driver, Event, Unsupported, word_list
from sound import Wanted, choose_sound, sound_changes

log = logging.getLogger("muter")
BLINK = 0.4  # seconds to cut the sound to confirm a key press
ASK_VIEWER = 2  # seconds between checks for the viewer unmuting, when only the sound was changed
SHOWN, HIDING, HIDDEN, SHOWING = "shown", "hiding", "hidden", "showing"  # the stages of a break


class TV:
    """Coordinate all configured devices. The recovery file tracks changes across restarts."""

    def __init__(self, devices, wanted=Wanted(), screen=None, file=None):
        self.devices = [devices] if isinstance(devices, Driver) else list(devices)
        if not self.devices:
            raise Unsupported("No devices to use")
        guards = [d for d in self.devices if d.only_input]
        if len(guards) > 1:
            raise Unsupported("Give only_input on just the device that selects what you watch")
        if guards and not guards[0].reports_input:
            raise Unsupported(f"{guards[0].kind} can't report the selected input. "
                              "Set only_input on the device that selects the source or use a manual control.")
        self.input_device = guards[0] if guards else None
        self.only_input = guards[0].only_input if guards else ""
        self.current_input = ""
        self.input_lock = asyncio.Lock()
        self.playing = {}  # device -> whether it last said it's playing the program's sound
        self.notes = []  # what Muter will do differently from the settings, and other things to log at startup
        self.screen = None
        self.want(wanted, screen)
        self.stage = SHOWN
        self.changes = []  # the current break's changes, in order
        self.hidden_since = 0  # when the last break was hidden, or began to be
        self.lock = asyncio.Lock()  # only one thing at a time may show or hide a break
        self.kept, self.problem = Kept(file), None
        self.left = self.kept.read(self.devices)  # what Muter didn't put back before it stopped
        self.undone = False  # a device reported that the viewer undid one of the break's changes
        self.by_remote = False  # the viewer undid a change with the remote
        self.asked = 0  # when a device was last asked about that
        self.viewer_first = False  # the viewer brought the last break's sound back before Muter did
        self.notes += self.untried() + self.strays()
        for device in self.devices:
            device.followers += (self.heard,)

    def want(self, wanted, screen=None):
        """Changes what the next break does. Raises Unsupported, and changes nothing, if no device can do it."""
        if screen == self.screen:
            screen = self.screen  # the settings are the same, so keep its state
        sounds, notes = choose_sound(self.devices, wanted)
        if screen:
            notes = notes + screen.choose(self.devices)
        if self.screen and screen is not self.screen:
            self.screen.close()
        self.wanted, self.screen, self.sounds, self.notes = wanted, screen, sounds, notes

    @property
    def sound(self):
        """The best device that may be playing the sound, and how to change the sound on it."""
        return next((option for option in self.sounds if self.playing.get(option[0]) is not False), None)

    @property
    def hidden(self):
        """Whether Muter finished applying the break settings."""
        return self.stage == HIDDEN

    @property
    def shown(self):
        """True before a break or after restoration. During a transition both shown and hidden are False."""
        return self.stage == SHOWN

    @property
    def progress(self):
        """Explain a pending device change to someone checking status."""
        if self.left:
            return f"Waiting to restore {self.left[0].device.name}. Check it with the remote."
        if self.stage == SHOWING:
            return "Restoring the previous settings. Check the remote if this persists."
        if self.stage == HIDING:
            return "Applying the break settings."
        if self.sounds and not self.sound:
            return "Waiting for a device playing the program's sound."
        return ""

    @property
    def doing(self):
        """What Muter does in a break, in words."""
        return f"{self.wanted} and {self.screen}" if self.screen else str(self.wanted)

    def __str__(self):
        return f"{self.doing}, using {', '.join(d.name for d in self.used() or self.devices)}"

    async def probe(self, seconds=15):
        """Asks each device what it can do, without changing anything on screen, and then chooses devices again. Some
        know only once asked, such as a TV whose volume service has to be found. If a device doesn't answer, Muter
        trusts what its driver says. This runs when Muter starts and whenever sound starts, since a device may have
        been off before. Return whether every probe succeeded."""
        async with self.lock:
            unanswered = []

            async def ask(device):
                try:
                    found = await asyncio.wait_for(device.probe(), seconds)
                    if not isinstance(found, Abilities):
                        raise TypeError("probe() must return Abilities")
                    device.abilities = found
                except Exception as error:  # a failure here affects only this device
                    unanswered.append(f"{device.name} didn't answer ({str(error) or 'no reply'}), so Muter goes by what "
                                      "it should be able to do")

            await asyncio.gather(*map(ask, self.devices))
            self.want(self.wanted, self.screen)
            self.notes += unanswered + self.untried() + self.strays()
            await self.find_sound()
            return not unanswered

    def untried(self):
        """A note for each device whose driver hasn't been tested on a real one."""
        return [f"{device.name} uses a driver ({device.kind or type(device).__name__}) that hasn't been tried on a "
                f"real device yet: run a test break first (./muter try)"
                for device in self.devices if getattr(device, "status", "tested") != "tested"]

    def strays(self):
        """A note for each change left on a device that isn't in the settings now."""
        return [f"Muter stopped partway through a break, and the {item.get('device') or 'device'} whose {item['kind']} "
                f"it changed isn't in the settings now. Check it with its remote, then delete {self.kept.file}"
                for item in self.kept.strays]

    # Selected input and sound device

    async def matches_input(self):
        """Check only_input against a fresh report from the device that selects the source."""
        device = self.input_device
        if device is None:
            return True
        async with self.input_lock:
            try:
                source = await asyncio.wait_for(device.get_input(), 2)
                self.current_input = (source or "").strip().lower()
            except NotImplementedError:
                raise Unsupported(f"{device.name} can't report the selected input. Remove only_input and use a key.")
            except Exception:
                self.current_input = ""
            return self.current_input == device.only_input

    async def find_sound(self):
        """Ask which devices are playing the program audio. Only a definite False rules one out."""
        async def ask(device):
            try:
                self.playing[device] = await asyncio.wait_for(device.plays_sound(), 3)
            except Exception:  # the device didn't answer, or a plug-in failed. Either way, it can't tell now
                self.playing[device] = None

        if self.shown:  # a break keeps its devices until it ends
            await asyncio.gather(*(ask(device) for device, _ in self.sounds if device.abilities.knows_playing))

    # Applying and restoring break settings

    async def hide(self, on):
        """Apply the break settings for True or restore the devices for False. Retry to finish after a failure."""
        async with self.lock:
            if not on or self.stage == SHOWING:
                await self.show()
            if on:
                if self.left:
                    raise OSError("Waiting for recovery of the previous break. Check the TV with its remote.")
                if self.shown:
                    self.changes, self.undone, self.by_remote = self.next_changes(), False, False
                    if not self.changes:
                        raise OSError(self.progress or "No break settings to apply")
                    if self.sounds and not self.sound:
                        log.info("None of %s is playing the program's sound now, so Muter leaves the sound alone",
                                 word_list([device.name for device, _ in self.sounds], "or"))
                self.stage, self.hidden_since = HIDING, time.monotonic()
                await self.make(self.changes)
                self.stage, self.hidden_since = HIDDEN, time.monotonic()

    def next_changes(self):
        """What the next break will change, in order."""
        changes = sound_changes(*self.sound, self.wanted) if self.sound else []
        return changes + (self.screen.changes(changes) if self.screen else [])

    async def show(self):
        if self.shown:
            return
        self.stage = SHOWING
        await self.put_back(self.changes, self.by_remote)
        self.viewer_first = any(change.found_back for change in self.changes)
        self.stage, self.changes = SHOWN, []

    async def restore(self, tries=5):
        """Retry restoration before shutdown or after a test break. Return whether it succeeded."""
        for left in reversed(range(tries)):
            try:
                await self.hide(False)
                return True
            except Exception as error:
                if left:
                    await asyncio.sleep(1)
                else:
                    log.warning("Couldn't put the TV back: %s. Check it with the remote.", error)
        return False

    async def make(self, changes):
        for change in changes:
            if not change.made:
                await change.look()
                self.save()
                await change.make()
        self.save()

    async def put_back(self, changes, by_remote=False):
        """Undoes the changes, last one first. One that fails doesn't hold up the others, except those that must come
        after everything else.

        If the viewer used the remote, the order is different: first the TV's own messages, so it can show its volume,
        then the sound, then the rest, which may take seconds."""
        failed = None
        changes = (sorted(changes, key=lambda change: change.kind != "messages") if by_remote else
                   sorted(reversed(changes), key=lambda change: change.last))
        for step in (Change.put_back, Change.confirm):  # confirm last, so asking never delays the sound
            for change in changes:
                if not failed or by_remote or not change.last:
                    try:
                        await step(change)
                    except Exception as error:
                        failed = failed or error
        self.save()
        if failed:
            raise failed

    def save(self):
        self.kept.save(self.changes + self.left)

    async def put_back_left(self):
        wait = 0  # try immediately, then back off while a device is offline
        while self.left:
            await asyncio.sleep(wait)
            wait = min(wait * 2 or 1, 30)
            async with self.lock:
                if self.shown:
                    await self.recover()

    async def recover(self):
        """Tries once to put back what Muter left changed when it stopped."""
        try:
            await self.put_back(self.left)
        except Exception as error:
            if str(error) != self.problem:  # log it only once
                self.problem = str(error)
                log.warning("Can't put back yet what a break changed: %s", error)
            return
        if self.left:
            log.info("Put the TV back as it was: Muter had stopped partway through a break")
        self.left = []

    async def run(self):
        """Keeps the devices' connections open while Muter runs."""
        async def follow(device):
            try:
                await device.run()
            except Exception as error:
                # Losing one device must not close the others, or stop recovery.
                device.tell(Event("lost"))
                log.warning("Lost updates from %s: %s", device.name, error)

        tasks = [asyncio.create_task(follow(device)) for device in self.devices]
        tasks.append(asyncio.ensure_future(self.put_back_left()))
        try:
            # Commands may still work after every background connection has ended.
            await asyncio.Event().wait()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.close()

    async def close(self):
        if self.screen:
            self.screen.close()
        for device in self.devices:
            try:
                await device.close()
            except Exception as error:
                log.warning("Couldn't close %s: %s", device.name, error)

    def used(self):
        found = [self.sound[0]] if self.sound else []
        return list(dict.fromkeys(found + ([self.screen.device] if self.screen else [])))

    async def confirm(self, on, cut=True):
        """Show whether detection is on or, if allowed, cut sound once for on and twice for off.
        Reuse the normal change list so an interrupted confirmation can be restored by hide(False)."""
        for device in self.devices:
            if device.abilities.message:
                try:
                    await device.show_message("Muter is on" if on else "Muter is off")
                except (OSError, NotImplementedError) as error:
                    log.info("Couldn't show the message: %s", error)
                return
        if not cut:
            return
        async with self.lock:
            sound = self.sound
            if not sound or not self.shown or self.left:
                return
            device, _ = sound
            can = device.abilities.sound
            if not can.mute or can.reads_mute not in READS:
                return
            for _ in range(1 if on else 2):
                change = Mute(device)
                change.before = await device.get_mute()
                if change.before is not False:  # Never assume the sound is on for an optional cue.
                    return
                self.changes, self.stage = [change], HIDING
                await self.make(self.changes)
                await asyncio.sleep(BLINK)
                await self.show()
                if self.viewer_first:
                    break
                await asyncio.sleep(BLINK)
            self.undone = False  # that was Muter's own change, not the viewer's

    # What the viewer does with the remote

    def heard(self, event, device):
        """Track which devices play the program audio. During a break, watch for the viewer
        undoing a change, for example by unmuting or switching inputs."""
        if event.kind == "playing":
            self.playing[device] = event.value
        elif event.kind == "lost":
            self.playing.pop(device, None)
        for change in self.changes:
            if change.device is not device or change.kind != event.kind:
                continue
            if isinstance(change, Mute) and event.value is change.pending:
                change.pending = None
            elif isinstance(change, Volume) and event.value == change.to:
                change.landed = event.value
            if self.hidden:
                if event.kind == "volume":
                    self.asked = 0  # it may be a rounded level, so check it now
                else:
                    self.undone |= change.to != event.value

    async def viewer_took_over(self):
        """Whether device reports indicate that the viewer undid a change during the break."""
        if self.stage not in (HIDING, HIDDEN):
            return False
        if self.undone:
            self.undone, self.by_remote = False, True
            return True
        now, alone = time.monotonic(), len(self.changes) == 1
        ready = [change for change in self.changes if change.made and now - self.hidden_since >= change.settle]
        if not ready or alone and now - self.asked < ASK_VIEWER:
            return False
        async with self.lock:  # if the break is still being hidden, wait until it is
            if self.stage not in (HIDING, HIDDEN):
                return False
            self.asked = now
            for change in ready:
                try:
                    if await change.taken_back(alone):
                        self.by_remote = True
                        self.save()
                        return True
                except OSError:
                    pass  # a TV can miss a command while it handles the remote
            return False
