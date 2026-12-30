"""Coordinate the audio worker, viewer controls, and device operations.

Only the event loop updates State. When several events arrive during a device operation,
match() applies the latest decision without replaying every intermediate state.
"""
import asyncio
import logging
import time

from commands import Commands
from controls.command_line import CommandLine
from parts import Second, Verdict
from process import Worker, stop_gently
from state import State
from whats_on import WhatsOn

log = logging.getLogger("muter")
DETECTOR_TIMEOUT = 5  # seconds without a new verdict before a break ends, in case the detector is stuck
NEW_STREAM = 10  # the same while an app starts a new stream, which can take several seconds
ASK_EVERY = 10  # seconds between program updates and checks of the detection timers
PATIENCE = 2  # seconds a break waits for a device that's slow to say what it can do, such as one that's off
INPUT_EVERY = 2  # seconds between input checks during a break. Some drivers wait longer outside breaks.


class Muter:
    """One running configuration. follow() reads audio and runs the detector on a shared worker thread."""

    def __init__(self, tv, audio_input, make_detector, controls=(), on_off=None,
                 include_apps=(), exclude_apps=(), reread=None):
        """The CLI supplies `on_off` from Settings.make_on_off(). `reread` applies live settings changes."""
        self.tv, self.audio_input, self.make_detector = tv, audio_input, make_detector
        self.controls = [*controls, CommandLine()]
        self.state = State(on_off, include_apps, exclude_apps, tv.only_input)
        self.commands = Commands(self.state, tv, reread)
        self.whats_on = WhatsOn(tv.devices, audio_input, self.look)
        self.changed = asyncio.Event()
        self.probe_due = False  # whether to ask the devices what they can do
        self.asking = None    # the task that's asking them, or the last one
        self.given = None     # the last Status given to the controls and the screen effect, and which effect that was
        self.problem = None   # last device operation failure, logged only once
        self.hearing = list(self.controls)  # the controls that get each second of sound. One that fails is dropped
        self.arriving = False  # whether sound is arriving

    async def run(self):
        stop_gently()
        try:
            await self.tv.probe()
            await self.whats_on.ask()
            if self.state.on:
                await self.tv.matches_input()
        except BaseException:
            await self.tv.recover()  # run() won't start, so this is the last chance
            await self.tv.close()
            raise
        self.introduce()
        self.look()
        connection = asyncio.create_task(self.tv.run())
        # Muter needs the audio worker and, with only_input set, the selected input checks.
        needed = [asyncio.create_task(self.follow())]
        if self.tv.input_device:
            needed.append(asyncio.create_task(self.watch_input()))
        for task in needed:
            task.add_done_callback(lambda _: self.changed.set())
        # Muter can go on without these.
        others = [asyncio.create_task(task) for task in (self.watch_remote(), self.keep_asking(),
                                                         *map(self.run_control, self.controls))]
        try:
            while not (over := [task for task in needed if task.done()]):
                self.changed.clear()  # a change during a device operation must wake the next iteration
                await self.match()
                if not self.changed.is_set():
                    self.show_status()
                await self.a_change()
                if self.probe_due and self.tv.shown and (not self.asking or self.asking.done()):
                    self.probe_due = False
                    self.asking = asyncio.create_task(self.ask_devices())
            over[0].result()  # raises the error, if there was one
        finally:
            others += [self.asking] if self.asking else []
            for task in (*needed, *others):
                task.cancel()
            await self.put_back()
            connection.cancel()
            await asyncio.gather(connection, *needed, *others, return_exceptions=True)

    async def a_change(self):
        """Waits for a change. While something is or may be hidden, it waits at most a second, to retry a failed
        change and to notice a stuck detector."""
        try:
            await asyncio.wait_for(self.changed.wait(), None if self.tv.shown else 1)
        except asyncio.TimeoutError:
            pass

    def update(self, said=None):
        """Wake run() to apply the latest State. Another update can supersede this one."""
        self.changed.set()
        if said:
            log.info("%s", said)

    def introduce(self):
        """Logs how Muter is set up."""
        state, tv = self.state, self.tv
        log.info("Starting Muter: in ads, %s. Press Ctrl-C to stop.", tv)
        log.info("%s", state.on_off.describe([control.how for control in self.controls]))
        if state.only_input:
            log.info("Detection also requires input %s. An unknown input pauses detection.", state.only_input)
        for note in tv.notes:
            log.info("Note: %s", note)
        if (state.include_apps or state.exclude_apps) and not self.whats_on.knows_app:
            log.warning("No device reports the current app. %s", state.unknown_app)
        elif state.include_apps or state.exclude_apps:
            log.info("App filter active. %s", state.unknown_app)

    # The sound

    async def follow(self):
        """Read audio continuously. Send samples to the detector only while state.listening is true."""
        worker, audio_input, state = Worker(), self.audio_input, self.state
        detector = await worker.do(self.make_detector)
        log.info("Audio input: %s. %s", audio_input.name, audio_input.hint)
        seconds, ended = await worker.do(lambda: iter(audio_input.seconds())), object()
        listening = False  # whether the detector heard the last second
        streams = audio_input.streams
        while (samples := await worker.do(next, seconds, ended)) is not ended:
            until = time.monotonic() + DETECTOR_TIMEOUT
            restarted, streams = audio_input.streams != streams, audio_input.streams
            if samples is None and restarted and listening and state.listening and not state.on_off.fresh:
                log.info("What's playing started a new stream")
                session, deadline = state.session, time.monotonic() + NEW_STREAM
                verdict = await worker.do(detector.restarted)
                if session == state.session and state.listening:
                    state.heard(verdict, deadline)
                    self.update()
                continue  # not the viewer's pause, so the detector decides what it means
            self.arrived(samples)
            overruled, state.overruled = state.overruled, None  # it applies to this second only
            if samples is not None and state.listening:
                if not listening:
                    log.info("Detecting commercials on %s", audio_input.name)
                    listening = self.probe_due = True
                    self.update()
                session = state.session
                if state.on_off.fresh:
                    state.on_off.fresh = False
                    await worker.do(detector.turned_on)
                    if session != state.session or not state.listening:
                        continue
                program = state.program
                verdict = await worker.do(detector.hear, Second(
                    samples, program, audio_input.stereo, audio_input.hiss, overruled))
                if session == state.session and state.listening:
                    state.heard(verdict, until)
                    self.update()
            elif listening:
                listening = False
                await worker.do(detector.hear, None)  # tell the detector once, then nothing more is heard or learned

    def arrived(self, samples):
        """Everything that follows the sound, except the detector. `samples` is one second, or None when the sound
        stops."""
        state = self.state
        if samples is not None:
            self.give_controls(samples)
            if how := state.on_off.hear(self.audio_input.connections):
                self.update(state.turned(how))
        elif self.arriving:
            log.info("The sound from %s stopped. Waiting for it.", self.audio_input.name)
        self.arriving = samples is not None
        self.look()

    def look(self):
        """Update the selected input and program details. Clear automatic detection of a break if
        audio stops or a filter blocks detection, even while the detector is busy."""
        state, program = self.state, self.whats_on.program
        if self.tv.current_input != state.input:
            self.update(state.switched(self.tv.current_input))
        if program != state.program:
            self.update(state.told(program))
        if not (self.arriving and state.listening) and (state.ad or state.skipping):
            state.heard(Verdict(False, "paused"))
            self.update()

    def give_controls(self, samples):
        for control in list(self.hearing):
            try:
                control.hear(samples)
            except Exception as error:  # as in run_control
                self.hearing.remove(control)
                log.warning("%s stopped working: %s", control.name.capitalize(), error)

    # The devices, the remote, and the controls

    async def ask_devices(self):
        """Asks again what the devices can do, since one that was off when Muter started may be on now."""
        said = self.tv.notes
        try:
            await self.tv.probe()
        except ValueError as error:
            log.warning("%s", error)
        await self.whats_on.ask()
        for note in self.tv.notes:
            if note not in said:
                log.info("Note: %s", note)

    async def stop_asking(self):
        """Gives the devices a moment to say what they can do. If one takes longer, all are asked again after the
        break."""
        if self.asking and not self.asking.done():
            await asyncio.wait([self.asking], timeout=PATIENCE)
            if not self.asking.done():
                self.probe_due = True
                self.asking.cancel()
                await asyncio.wait([self.asking])

    async def keep_asking(self):
        while True:
            await asyncio.sleep(ASK_EVERY)
            if how := self.state.on_off.check(hidden=not self.tv.shown):
                self.update(self.state.turned(how, playing=self.arriving))
            if self.state.on:
                await asyncio.gather(self.tv.find_sound(), self.whats_on.ask())

    async def watch_input(self):
        interval = self.tv.input_device.input_interval
        due = time.monotonic() + interval
        while True:
            await asyncio.sleep(INPUT_EVERY)
            if self.state.on and (not self.tv.shown or time.monotonic() >= due):
                await self.check_input()  # an unknown input blocks muting until a match returns
                due = time.monotonic() + interval

    async def check_input(self):
        await self.tv.matches_input()
        self.look()

    async def watch_remote(self):
        """Check whether the viewer undid a sound or screen change with the remote."""
        state = self.state
        while True:
            await asyncio.sleep(0.5)
            if not self.tv.shown and not state.skipping:
                try:
                    took_over = await self.tv.viewer_took_over()
                except Exception:
                    continue  # a cable problem will show up when Muter tries to unmute
                if took_over:
                    self.update(state.viewer_showed("the remote"))

    async def run_control(self, control):
        def send(command):
            said, answer = self.commands.do(command, control)
            self.look()
            if said:
                self.update(said)
            return answer

        try:
            await control.run(send)
        except Exception as error:  # a plug-in's mistake must not stop Muter
            log.warning("%s stopped working: %s", control.name.capitalize(), error)

    def show_status(self):
        status, screen = self.state.status(self.tv.hidden), self.tv.screen
        if (status, screen) == self.given:
            return
        self.given = status, screen
        for part in [*self.controls, *([screen] if screen else [])]:
            try:
                part.changed(status)
            except Exception as error:
                log.warning("%s can't show how things are: %s", part.name.capitalize(), error)

    # Apply and restore device changes

    async def match(self):
        """Apply or restore the break settings as requested by State.hide. Retry unfinished changes."""
        state, tv = self.state, self.tv
        if state.hide and tv.shown or state.confirm is not None:
            await self.stop_asking()
        if tv.input_device and state.on and (state.confirm is not None or state.hide and not tv.hidden):
            await self.check_input()  # check again just before muting
        hide, confirm, state.confirm = state.hide, state.confirm, None
        if tv.hidden if hide else tv.shown:
            if confirm is not None and state.here:
                try:
                    await tv.confirm(state.on, cut=confirm)
                except Exception as error:
                    log.warning("Couldn't show whether Muter is on: %s", error)
            return
        action = "hide" if hide else "show"
        try:
            await tv.hide(hide)
        except Exception as error:
            failure = f"TV {action} failed: {str(error) or repr(error)}"
            if failure != self.problem:
                self.problem = failure
                log.warning("%s", failure)
            return
        self.problem = None
        log.info("%s", state.why(hide))
        if not hide and tv.viewer_first:
            state.viewer_was_first()

    async def put_back(self):
        """Attempt restoration even if the break failed halfway through."""
        if not self.tv.shown and await self.tv.restore():
            log.info("Stopped: unmuted")
