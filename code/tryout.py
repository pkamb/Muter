"""Tries out the settings, for ./muter plan, check, pair, and try, and for setup."""
import asyncio
import logging
import sys
import threading
import time
from itertools import pairwise
from math import isfinite

from audio_input import SILENT, decibels
from process import stop_gently
from parts import POLL, PROBE, PUSH
from whats_on import WhatsOn

log = logging.getLogger("muter")


class Ear:
    """Keep only timestamps and sound levels for this test break. None marks a disconnect."""

    def __init__(self, audio_input):
        self.audio_input, self.levels = audio_input, []  # (time, dB, or None if disconnected)
        self.stopped = threading.Event()
        threading.Thread(target=self.follow, daemon=True).start()

    def follow(self):
        try:
            for samples in self.audio_input.seconds():
                if self.stopped.is_set():
                    break
                self.levels.append((time.monotonic(), None if samples is None else decibels(samples)))
        except Exception as error:
            log.info("Can't listen to %s: %s", self.audio_input.name, error)


def require_sound(audio_input, levels, began):
    """Don't mute unless there's a signal to compare with the sound during the test."""
    before = [level for when, level in levels if began - 3 <= when <= began]
    if not before or before[-1] is None or not any(level is not None and level >= SILENT for level in before):
        raise OSError(f"No sound came from {audio_input.name}. Skipping the test. Play steady speech and try again. "
                      f"{audio_input.hint}".strip())


def still_heard(audio_input, levels, hidden, end):
    """Check the signal after the TV's and Bluetooth's buffers have settled."""
    start = hidden + 3
    during = [(when, level) for when, level in levels if start <= when <= end]
    heard = [when for when, level in during if level is not None and level >= SILENT]
    if not heard or during[-1][1] is None or end - heard[-1] > 2.5:
        raise OSError(f"Muter stopped hearing audio through {audio_input.name} during the break. It needs audio "
                      "to tell when ads end. Try a separate output such as optical (HARDWARE.md).")
    # A buffered second, or a stream that stopped and resumed, must not count as a pass.
    gaps = [b - a for a, b in pairwise([start, *heard, end])]
    if len(heard) < 2 or any(level is None for _, level in during) or max(gaps) > 2.5:
        raise OSError(f"Sound from {audio_input.name} was intermittent. Repeat with steady speech and a longer break "
                      "(./muter try 15).")
    return (f"Muter still heard audio through {audio_input.name} during the break. "
            "Check that the sound changed as expected and returned to normal.")


async def try_break(tv, seconds_hidden, audio_input=None):
    """Apply the configured changes for a test break. Check only_input but skip app filters and detection."""
    if not isfinite(seconds_hidden) or seconds_hidden <= 0:
        raise ValueError("The break must last a positive, finite number of seconds.")
    if tv.left:
        raise OSError("An earlier break still needs to be restored. Check the recovery notice in ./muter plan first.")
    stop_gently()
    try:
        await tv.probe()
        if tv.sounds and not tv.sound:
            raise OSError("No configured device is playing the program's sound. Skipping the test.")
        if not await tv.matches_input():
            raise OSError(f"Select {tv.input_device.only_input} on {tv.input_device.name} first. "
                          f"It reports {tv.current_input or 'no input'}.")
    except BaseException:
        await tv.close()
        raise
    for note in tv.notes:
        log.info("Note: %s", note)
    connection = asyncio.create_task(tv.run())
    ear = Ear(audio_input) if audio_input else None
    try:
        if ear:
            log.info("Listening for 4 seconds first")
            await asyncio.sleep(4)
            if not await tv.matches_input():
                raise OSError("The selected input is no longer available. Skipping the test.")
            require_sound(audio_input, ear.levels.copy(), time.monotonic())
        log.info("Starting a test break: %s", tv)
        try:
            await tv.hide(True)
            hidden = time.monotonic()
            if tv.input_device:
                while (left := hidden + seconds_hidden - time.monotonic()) > 0:
                    await asyncio.sleep(min(left, 2))
                    if left > 2 and not await tv.matches_input():
                        raise OSError("The selected input changed or stopped responding. Ending the test.")
            else:
                await asyncio.sleep(seconds_hidden)
            end = time.monotonic()
        finally:
            log.info("Restoring sound and picture")
            if not await tv.restore():
                raise OSError("The sound may still be off. Use the remote, then check the connection")
        if ear and seconds_hidden >= 6:
            log.info("%s", still_heard(audio_input, ear.levels.copy(), hidden, end))
        elif ear:
            log.warning("Too short to verify the audio input. Use ./muter try 15 to check it.")
    finally:
        if ear:
            ear.stopped.set()
        connection.cancel()
        await asyncio.gather(connection, return_exceptions=True)


HOW = {"set": "mute on and off", "toggle": "checking whether it's muted, then flipping mute",
       "zero": "setting the volume to 0 and back", "blind": "flipping mute, without being able to check",
       "to": "setting the volume", "soften": "a night or speech mode"}
READ_WORDS = {PUSH: "tells Muter", POLL: "answers when asked", PROBE: "can tell by trying"}


def describe(device):
    """What a device can do, in words, one line each."""
    abilities, lines = device.abilities, []
    sound = abilities.sound
    if sound.mute:
        lines.append(f"mutes ({'separate on and off' if sound.mute == 'set' else 'a toggle'})"
                     + (f"; whether it's muted: {READ_WORDS[sound.reads_mute]}" if sound.reads_mute else ""))
    if sound.levels:
        lines.append(f"sets the volume, {sound.levels[0]} to {sound.levels[-1]}")
    if sound.steps:
        lines.append("steps the volume up and down")
    if sound.reads_volume:
        lines.append(f"the volume: {READ_WORDS[sound.reads_volume]}")
    if sound.quiet:
        lines.append("changes the volume without its volume bar" if sound.quiet == "flag"
                     else "can turn its on-screen messages off, hiding the volume bar")
    if sound.soften:
        lines.append(f"softens the sound: {', '.join(sound.soften)}")
    if abilities.screen:
        import screen
        lines += screen.describe(device)
    if abilities.knows_playing:
        lines.append("says whether it's playing the TV's sound")
    if abilities.knows_program:
        lines.append(f"what's on: {READ_WORDS[abilities.knows_program]}")
    if abilities.message:
        lines.append("shows a line of text on screen")
    return lines or ["nothing Muter uses"]


def preview(tv, audio_input, controls, state, detector):
    """Prints what Muter would do, without contacting devices or printing addresses, keys, or names."""
    print("Local plan only. No devices probed or audio captured. Live capabilities can differ.")
    print(f"Audio from {audio_input.kind}. Detector {detector.kind}.")
    methods = ["commands", *(c.kind for c in controls)]
    print(f"Activation {state.on_off.turn_on}. Controls: {', '.join(methods)}.")
    print(state.on_off.describe([control.how for control in controls]))
    for source in [audio_input, *(getattr(c, "audio_input", None) for c in controls)]:
        if getattr(source, "speaker", False):
            print(f"Requires a separately configured {source.kind} speaker.")
    for index, device in enumerate(tv.devices, 1):
        jobs = ", ".join(sorted(device.jobs))
        print(f"Device {index} ({device.kind}, {device.status}): {jobs}.")
        if device.only_input:
            print(f"  Only on input {device.only_input}. Verify it on other inputs and in standby.")
    screen = tv.screen
    for job, device, by in (("Sound", tv.sound and tv.sound[0], tv.sound and HOW[tv.sound[1]]),
                            ("Screen", screen and screen.device, screen and screen.by)):
        print(f"{job} via device {tv.devices.index(device) + 1}: {by}." if device else f"{job} unchanged.")
    if any(how == "to" and d.abilities.sound.reads_volume == PROBE for d, how in tv.sounds):
        print("Lowering needs volume feedback. Verify it with ./muter check before use.")
    if len(tv.sounds) > 1:
        print('Warning: multiple sound targets. Assign jobs = ["sound"] only to the device you want to control.')
    if any(how == "blind" for _, how in tv.sounds):
        print("Warning: a blind mute toggle cannot detect a remote unmute. Use ./muter show to skip a break.")
    if screen and screen.how != screen.kind:
        print(f"Warning: the requested screen action {screen.kind} would be replaced.")
    if state.include_apps or state.exclude_apps:
        print(f"App restriction: {state.where}. {state.unknown_app}.")
        if not WhatsOn(tv.devices).knows_app:
            print("No device is set up to report the app. Add a device with the program job and verify with status.")
    if tv.kept.strays:
        print("Unmatched recovery data. Check the previous equipment with its remote before continuing.")
    if tv.left:
        print("A previous break needs restoration. Starting Muter can change the equipment.")


async def check(tv, audio_input, controls, state, detector):
    """Prints what Muter will do, and what each device says it can do."""
    try:
        answered = await tv.probe()
        if tv.input_device:
            matches = await tv.matches_input()
            print(f"Only on {tv.input_device.name} input {tv.input_device.only_input}. "
                  f"Currently {tv.current_input or 'unknown'} ({'matched' if matches else 'waiting'}).")
        whats_on = WhatsOn(tv.devices)
        await whats_on.ask()
        report(tv, whats_on, audio_input, controls, state, detector)
        if not answered:
            raise OSError("A device check failed. See the notes above before trying a break.")
    finally:
        await tv.close()


def report(tv, whats_on, audio_input, controls, state, detector):
    print(f"Detector: {detector.kind} ({detector.about})")
    print(f"Muter hears the TV {audio_input.about}." + (f" {audio_input.hint}" if audio_input.hint else ""))
    print(f"In ads, Muter will {tv.doing}, {state.where}.")
    if (state.include_apps or state.exclude_apps) and not whats_on.knows_app:
        print(f"No device reports the current app. {state.unknown_app} (HARDWARE.md)")
    print(state.on_off.describe([control.how for control in controls]))
    for note in tv.notes:
        print(f"Note: {note}")
    if tv.sound:
        print(f"The sound: {tv.sound[0].name}, by {HOW[tv.sound[1]]}")
    if tv.screen:
        print(f"The screen: {tv.screen.device.name}, by {tv.screen.by}")
    if tv.sounds and not tv.sound:
        print("No configured device is playing the program's sound right now.")
    for device in tv.devices:
        print(f"\n{device.name} can:\n  " + "\n  ".join(describe(device)))
    if whats_on.program.app:
        print(f"Current app: {whats_on.program.app}")


def pairs(audio_input, controls, devices):
    """Everything that needs pairing: devices, a Bluetooth speaker, and the HomeKit switch."""
    controls = [getattr(control, "audio_input", control) for control in controls]
    return [thing for thing in [audio_input, *controls, *devices] if hasattr(thing, "pair")]


async def ask(question):
    """Asks a question. Cancelling it, as when pairing times out, must not leave a thread that takes the next
    answer."""
    if not sys.stdin.isatty():
        return await asyncio.to_thread(input, question)
    print(question, end="", flush=True)
    loop, ready = asyncio.get_running_loop(), asyncio.Event()
    loop.add_reader(sys.stdin, ready.set)
    try:
        await ready.wait()
        return input()
    finally:
        loop.remove_reader(sys.stdin)


async def pair(things):
    """Pairs with each. Every part keeps its own pairing data."""
    failed = False
    for thing in things:
        try:
            await thing.pair(ask)
        except OSError as error:
            failed = True
            print(f"{thing.name}: {error}")
        except EOFError:  # nobody can answer
            raise
        except Exception as error:  # each library has its own errors, such as for a mistyped code
            failed = True
            print(f"{thing.name}: pairing failed. Check the code, and try again ({str(error) or type(error).__name__})")
        finally:
            if hasattr(thing, "close"):
                await thing.close()
    if failed:
        raise OSError("Pairing failed for one or more devices. Check the messages above before continuing.")
    if not things:
        print("None of the devices in the settings need pairing.")
