"""Controls Muter with a key: on a USB remote or keypad, on the remote you already use, or a button wired to the
Raspberry Pi.

Stop Muter, run ./muter key, and press the key. Put what it prints in settings.toml:

  [[control]]
  device = "/dev/input/by-id/usb-remote-event-kbd"
  key = 28
  does = "toggle"     # or on, off, show, hide, flip, or such as "set screen=pip". Add a [[control]] for each key

If the TV can't show a message and the sound device reports that it's unmuted, Muter briefly cuts the sound
once for on and twice for off. The input and app filters apply.

Muter keeps every key of that device to itself while it runs, so don't use the Raspberry Pi's only keyboard. If reading
keys isn't allowed, run sudo usermod -aG input $USER, then log out and back in.

The remote you already use: a FLIRC USB receiver needs no wiring. Or, with the Raspberry Pi off, wire a 38 kHz infrared
receiver such as a TSOP38238: power to pin 1 (3.3 V, never 5 V), ground to pin 6, and signal to pin 16 (GPIO 23). Add
dtoverlay=gpio-ir,gpio_pin=23 to the end of /boot/firmware/config.txt. Run the next line to accept the common kinds of
remotes, and restart the Raspberry Pi. Then use a key that the TV ignores, such as a colored one. Remotes that use
Bluetooth or radio can't be heard.

  echo 'ACTION=="add", SUBSYSTEM=="rc", ENV{DRV_NAME}=="gpio_ir_recv", ATTR{protocols}="+nec +rc-5 +rc-6 +sony +jvc +sanyo +sharp"' | sudo tee /etc/udev/rules.d/70-muter-remote.rules

A button on the Raspberry Pi: turn it off, and wire a push button between pin 11 (GPIO 17) and pin 9 (ground). Add
dtoverlay=gpio-key,gpio=17,keycode=148,label=muter to the end of /boot/firmware/config.txt, and restart it.
"""
import asyncio
import fcntl
import glob
import logging
import os
import select
import struct
import sys
import time

import commands
from parts import Control

RETRY = 5            # seconds before looking again for a missing device
EVENT = struct.Struct("llHHi")  # Linux's input_event: the time (two numbers), type, code, and value
KEY, PRESSED = 1, 1  # the event type for keys, and the value for a press (0 is a release, 2 a repeat)
# The type and code of the event an infrared receiver sends for every key, even one that Linux has no name for. The
# value is the remote's own number for the key. It repeats while the key is held.
SCAN = 4, 4
HELD = 0.5           # two of those this many seconds apart are two presses
GRAB = 0x40044590    # EVIOCGRAB: takes a device's keys away from everything else, such as the login prompt

LATER = ("To add a key later, run ./muter key. Until then, ./muter on "
         "turns detection on")
KEEPS = "Muter keeps that remote or keyboard to itself while it runs, so don't use one the Raspberry Pi needs."

log = logging.getLogger("muter")


class Key(Control):
    kind, name = "key", "the key"
    sound_cue = True
    about = "key on a USB remote or keypad, on any remote through an infrared receiver, or wired to the Raspberry Pi"

    @classmethod
    def setup(cls, asker, settings):
        """Asks the person to press the key."""
        ready = asker.yes("Is it plugged in, and ready to press?", True)
        while ready:
            asker.say("Press the key to use.")
            try:
                found, problem, again = learn(), "No key was pressed", True
            except OSError as error:
                found, problem, again = None, str(error), False
            if found:
                asker.say("Got it. " + KEEPS)
                return {**settings, **found}
            asker.say(f"{problem}.")
            ready = asker.yes("Try again?", again)
        asker.note(LATER)
        return None

    def __init__(self, device="", key=None, scan=None, does="toggle"):
        if not device or not (isinstance(key, int) or isinstance(scan, int)):
            raise ValueError("A key needs device, and key or scan: ./muter key says what to put")
        commands.check(does)
        self.does, self.how = does, "press the key" if does in ("on", "toggle") else ""
        self.device, self.key, self.scan, self.scanned = device, key, scan, 0.0

    def pressed(self, event):
        kind, code, value = event
        if (kind, code, value) == (KEY, self.key, PRESSED):
            return True
        if (kind, code) == SCAN and self.scan is not None and value & 0xffffffff == self.scan:
            now, previous = time.monotonic(), self.scanned
            self.scanned = now
            return now - previous > HELD
        return False

    # EVIOCGRAB gives all of a device's keys to one open file, so controls on the same remote share it.
    readers = {}

    async def run(self, send):
        loop = asyncio.get_running_loop()
        remote = loop, os.path.realpath(self.device)
        if remote not in self.readers:
            bindings = {}
            self.readers[remote] = bindings, loop.create_task(self.read(bindings))
        bindings, task = self.readers[remote]
        bindings[self] = send
        try:
            await asyncio.shield(task)
        finally:
            del bindings[self]
            if not bindings:
                del self.readers[remote]
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def read(self, bindings):
        missing = False
        while True:
            try:
                file = os.open(self.device, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as error:
                if not missing:
                    log.warning("Can't use the key (%s): %s", self.device, error.strerror)
                    missing = True
                await asyncio.sleep(RETRY)
                continue
            if missing:
                log.info("The key is back")
                missing = False
            try:
                await self.follow(file, bindings)
            except OSError:  # unplugged
                await asyncio.sleep(RETRY)
            finally:
                os.close(file)

    @staticmethod
    async def follow(file, bindings):
        """Sends the command each time a key goes down, until the device disappears."""
        try:
            fcntl.ioctl(file, GRAB, 1)
        except OSError:
            pass  # not a real input device, or another program has it. Its keys still arrive here
        loop, ready = asyncio.get_running_loop(), asyncio.Event()
        loop.add_reader(file, ready.set)
        rest = b""
        try:
            while True:
                await ready.wait()
                ready.clear()
                try:
                    data = os.read(file, EVENT.size * 64)
                except BlockingIOError:
                    continue
                if not data:
                    raise OSError("the key's device closed")
                rest += data
                for event in events(rest):
                    for button, send in bindings.items():
                        if button.pressed(event):
                            try:
                                send(button.does)
                            except ValueError as error:
                                log.info("%s", error)
                rest = rest[len(rest) // EVENT.size * EVENT.size:]
        finally:
            loop.remove_reader(file)


def events(data):
    """The complete events in `data`, as (type, code, value)."""
    return [event[2:] for event in EVENT.iter_unpack(data[:len(data) // EVENT.size * EVENT.size])]


def devices():
    """Every device with keys, by a name that stays the same when it's plugged in again."""
    found = {}
    for path in sorted(glob.glob("/dev/input/event*")) + sorted(glob.glob("/dev/input/by-path/*")) + sorted(
            glob.glob("/dev/input/by-id/*")):
        found[os.path.realpath(path)] = path  # later names win: by-id, then by-path, then event*
    return {real: name for real, name in found.items() if os.path.basename(real).startswith("event")}


def learn(seconds=20):
    """Waits for a key on any device. Returns the settings for it, or None if none was pressed. Raises OSError if
    there are no devices, or reading them isn't allowed."""
    names, files = devices(), {}
    denied = False
    for real, name in names.items():
        try:
            files[os.open(real, os.O_RDONLY | os.O_NONBLOCK)] = name
        except PermissionError:
            denied = True
        except OSError:
            continue
    if not files:
        raise OSError("not allowed to read the keys: sudo usermod -aG input $USER, then log out and in" if denied
                      else "nothing with keys is plugged in")
    until = time.monotonic() + seconds
    try:
        while (left := until - time.monotonic()) > 0:
            for file in select.select(list(files), [], [], left)[0]:
                try:
                    data = os.read(file, EVENT.size * 64)
                except OSError:
                    continue
                said = events(data)
                for kind, code, value in said:
                    if (kind, value) == (KEY, PRESSED):
                        return {"device": files[file], "key": code}
                # Keyboards send these too, but always along with the key.
                scans = [value & 0xffffffff for kind, code, value in said if (kind, code) == SCAN]
                if scans and not any(kind == KEY for kind, _, _ in said):
                    return {"device": files[file], "scan": scans[0]}
    finally:
        for file in files:
            os.close(file)
    return None


def show():
    """Prints what to put in the settings for the key that's pressed."""
    print("Press the key to use for turning detection on and off.", flush=True)
    try:
        found = learn()
    except OSError as error:
        sys.exit(f"Can't look for a key: {error}")
    if not found:
        sys.exit("No key was pressed.")
    device = found.pop("device")
    [(name, number)] = found.items()
    print(f'\nPut this in settings.toml:\n\n[[control]]\ndevice = "{device}"\n{name} = {number}\n\n{KEEPS}')
