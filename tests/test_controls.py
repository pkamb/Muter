"""Tests the ways to control Muter, with pretend keys and connections."""
import asyncio
import os
import queue
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

from tests.pretend import Folder
import plugins
from controls import command_line, key
from parts import AudioInput, Status


def event(code, value):
    return key.EVENT.pack(0, 0, key.KEY, code, value)


class KeyTests(Folder):
    def test_only_its_key_going_down_counts_and_it_survives_being_unplugged(self):
        path = self.folder / "remote"
        os.mkfifo(path)
        presses = []

        async def run():
            task = asyncio.create_task(key.Key(str(path), 28).run(presses.append))
            for _ in range(2):  # plugged in, unplugged, and plugged in again
                writer = await asyncio.to_thread(os.open, path, os.O_WRONLY)
                events = event(30, 1) + event(28, 1) + event(28, 2) + event(28, 0)
                os.write(writer, events[:10])
                await asyncio.sleep(0.05)
                os.write(writer, events[10:])
                await asyncio.sleep(0.1)
                os.close(writer)
                await asyncio.sleep(0.1)
            task.cancel()

        with patch.object(key, "RETRY", 0.02):
            asyncio.run(asyncio.wait_for(run(), 5))
        self.assertEqual(presses, ["toggle", "toggle"])

    def test_two_buttons_on_one_remote_share_one_grab_and_keep_event_order(self):
        path = self.folder / "remote"
        os.mkfifo(path)
        alias = self.folder / "by-id"
        alias.symlink_to(path)
        sent = []

        async def run():
            first = asyncio.create_task(key.Key(str(path), 28).run(sent.append))
            second = asyncio.create_task(key.Key(str(alias), 105, does="flip").run(sent.append))
            writer = await asyncio.to_thread(os.open, path, os.O_WRONLY)
            try:
                os.write(writer, event(105, 1) + event(28, 1) + event(105, 2) + event(105, 1))
                while len(sent) < 3:
                    await asyncio.sleep(0.01)
                first.cancel()
                await asyncio.gather(first, return_exceptions=True)
                os.write(writer, event(28, 1) + event(105, 1))
                while len(sent) < 4:
                    await asyncio.sleep(0.01)
            finally:
                os.close(writer)
                first.cancel()
                second.cancel()
                await asyncio.gather(first, second, return_exceptions=True)

        with patch.object(key.fcntl, "ioctl") as grab:
            asyncio.run(asyncio.wait_for(run(), 3))
        grab.assert_called_once()
        self.assertEqual(sent, ["flip", "toggle", "flip", "flip"])
        self.assertFalse(key.Key.readers)

    def test_any_key_of_an_infrared_remote(self):
        remote = key.Key("/dev/x", scan=0x80EA41)
        scan, other = (struct.pack("llHHi", 0, 0, 4, 4, code) for code in (0x80EA41, 0x80EA42))
        with patch.object(key.time, "monotonic", side_effect=[10, 10.1, 10.2, 12]):
            self.assertEqual([remote.pressed(key.events(e)[0]) for e in (scan, scan, other, scan, scan)], [1, 0, 0, 0, 1])  # held, then again

    def test_learning_an_infrared_key_but_not_a_key_let_go(self):
        path = self.folder / "event4"
        os.mkfifo(path)

        def send():
            remote = os.open(path, os.O_WRONLY)
            os.write(remote, struct.pack("llHHi", 0, 0, 4, 4, 0x70028) + event(28, 0))  # Return, let go
            time.sleep(0.1)
            os.write(remote, struct.pack("llHHi", 0, 0, 4, 4, 0x80EA41))

        threading.Timer(0.2, send).start()
        with patch.object(key, "devices", return_value={str(path): "/dev/input/by-path/ir"}):
            self.assertEqual(key.learn(3), {"device": "/dev/input/by-path/ir", "scan": 0x80EA41})

    def test_learning_a_button(self):
        path = self.folder / "event3"
        os.mkfifo(path)
        threading.Timer(0.2, lambda: os.write(os.open(path, os.O_WRONLY), event(172, 1))).start()
        with patch.object(key, "devices", return_value={str(path): "/dev/input/by-id/usb-remote-event-kbd"}):
            self.assertEqual(key.learn(3), {"device": "/dev/input/by-id/usb-remote-event-kbd", "key": 172})


class SpeakerTests(unittest.IsolatedAsyncioTestCase):
    """The speaker control enables detection while the wired input supplies the audio."""

    async def test_choosing_it_turns_it_on_and_leaving_it_out_turns_it_off(self):
        plays = queue.Queue()

        class Fake(AudioInput):
            kind, speaker = "fake", True

            def seconds(self):
                while not isinstance(samples := plays.get(), str):
                    yield samples
                raise OSError("unplugged")

        loud, silent = np.full(96000, 3000, np.int16), np.zeros(96000, np.int16)
        with patch("plugins.plugins", return_value=[plugins.Plugin("mine", "here", [Fake])]):
            speaker = plugins.make("control", {"kind": "fake"})
        pressed = []
        task = asyncio.create_task(speaker.run(pressed.append))

        async def play(*sounds, tv=()):
            for samples in sounds:
                plays.put(samples)
            await asyncio.sleep(0.05)
            for samples in tv:
                speaker.hear(samples)
            await asyncio.sleep(0.01)

        await play(silent, tv=[loud] * 20)
        self.assertEqual(pressed, [])  # the wired audio input alone doesn't enable detection
        await play(loud, loud)
        self.assertEqual(pressed, ["on"])
        await play(None, tv=[silent] * 60)  # paused, so the TV's silent too
        await play(loud, tv=[loud] * 5)
        self.assertEqual(pressed, ["on"])
        await play(None, tv=[loud] * 7)
        self.assertEqual(pressed, ["on", "off"])
        await play(loud)
        self.assertEqual(pressed, ["on", "off", "on"])
        plays.put("broken")
        with self.assertRaisesRegex(OSError, "unplugged"):
            await asyncio.wait_for(task, 2)


class HomeKitTests(unittest.IsolatedAsyncioTestCase):
    """The switch in the Home app, against a stand-in for HAP-python."""

    async def test_flipping_it_controls_muter_and_it_shows_whether_muter_is_on(self):
        made = []

        class Accessory:
            def __init__(self, driver, name):
                self.name, self.switch = name, Mock()

            def add_preload_service(self, service):
                return self

            def configure_char(self, name, setter_callback):
                self.flipped = setter_callback
                return self.switch

        class AccessoryDriver:
            paired, add_accessory = False, Mock()

            def __init__(self, **options):
                self.options, self.state = options, Mock(paired=self.paired)
                self.async_start, self.async_stop = AsyncMock(), AsyncMock()
                made.append(self)

        pyhap = {"pyhap": Mock(), "pyhap.accessory": Mock(Accessory=Accessory), "pyhap.const": Mock(CATEGORY_SWITCH=8),
                 "pyhap.accessory_driver": Mock(AccessoryDriver=AccessoryDriver)}
        sent = []
        with patch.dict(sys.modules, pyhap), patch("plugins.missing", return_value=[]):
            switch = plugins.make("control", {"kind": "homekit"})
            with self.assertRaisesRegex(OSError, "./muter pair"):
                await switch.run(sent.append)
            made[0].async_start.assert_not_awaited()  # so nothing is announced on the network before it's paired
            with patch("builtins.print") as output:
                await switch.pair(AsyncMock())
            self.assertIn("HomeKit Device", output.call_args_list[0].args[0])
            self.assertIn("numeric code", output.call_args_list[0].args[0])
            made[1].async_start.assert_awaited_once()
            made[1].async_stop.assert_awaited_once()
            AccessoryDriver.paired = True
            ask = AsyncMock()
            with patch("builtins.print"):
                await switch.pair(ask)
            ask.assert_not_awaited()
            made[-1].async_start.assert_not_awaited()
            task = asyncio.create_task(switch.run(sent.append))
            await asyncio.sleep(0.01)
        accessory = AccessoryDriver.add_accessory.call_args.args[0]
        accessory.flipped(True)
        accessory.flipped(False)
        self.assertEqual(sent, ["on", "off"])
        switch.changed(Status(on=True))
        accessory.switch.set_value.assert_called_with(True)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        made[-1].async_stop.assert_awaited_once()


class CommandLineTests(unittest.IsolatedAsyncioTestCase):
    async def test_immediate_stop_removes_the_socket(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as folder, \
                patch.dict(os.environ, MUTER_SETTINGS=str(Path(folder) / "room.toml")):
            path = Path(folder) / "muter.sock"
            task = asyncio.create_task(command_line.CommandLine().run(str))
            await asyncio.sleep(0)
            self.assertTrue(path.exists())
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertFalse(path.exists())

    async def test_commands_reach_the_muter_thats_running_and_only_this_user_can_send_them(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as folder, \
                patch.dict(os.environ, MUTER_SETTINGS=str(Path(folder) / "room.toml")):
            path = Path(folder) / "muter.sock"
            with self.assertRaises(OSError):
                command_line.ask("on")
            task = asyncio.create_task(command_line.CommandLine().run(lambda word: f"heard {word}"))
            await asyncio.sleep(0.05)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(await asyncio.to_thread(command_line.ask, "toggle"), "heard toggle")
            with patch.dict(os.environ, MUTER_SETTINGS=str(Path(folder) / "other" / "room.toml")):
                with self.assertRaises(OSError):
                    await asyncio.to_thread(command_line.ask, "off")
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertFalse(path.exists())
