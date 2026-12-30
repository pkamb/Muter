"""Tests how Muter hears the TV, with pretend programs and pipes."""
import asyncio
import base64
import os
import queue
import stat
import sys
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

from tests.pretend import Folder
import plugins
import settings
import tryout
from audio_input import SECOND, airplay, bluetooth, bluetooth_pairing, line
from parts import Program


def program(folder, name, text):
    """A pretend program, first in the PATH during the test."""
    path = Path(folder) / name
    path.write_text(f"#!{sys.executable}\n{text}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class AirPlayTests(Folder):
    def setUp(self):
        super().setUp()
        self.pipe, self.news = self.folder / "sound", self.folder / "news"
        self.enterContext(patch.object(airplay, "PIPE", str(self.pipe)))
        self.enterContext(patch.object(airplay, "METADATA", str(self.news)))
        self.enterContext(patch.object(airplay, "RETRY", 0.05))
        self.audio_input = airplay.AirPlay()
        self.heard = self.audio_input.seconds()
        self.addCleanup(self.heard.close)
        self.output = queue.Queue()

    def read(self, count):
        def listen():
            for _ in range(count):
                self.output.put(next(self.heard))
        thread = threading.Thread(target=listen, daemon=True)
        thread.start()
        return thread

    def take(self):
        return self.output.get(timeout=3)

    @staticmethod
    def item(kind, code, value=b""):
        return (f"<item><type>{kind.encode().hex()}</type><code>{code.encode().hex()}</code>"
                f'<length>{len(value)}</length>\n<data encoding="base64">\n{base64.b64encode(value).decode()}'
                "</data></item>\n").encode()

    def test_sound_then_a_pause_then_sound(self):
        os.mkfifo(self.pipe)
        os.mkfifo(self.news)
        thread = self.read(3)
        with open(self.pipe, "wb", buffering=0) as sound, open(self.news, "wb", buffering=0) as said:
            said.write(self.item("ssnc", "conn"))
            sound.write(b"\x00\x10" * (SECOND // 2))
            self.assertEqual(set(self.take()), {4096})
            sound.write(b"\x00\x20" * 1000)
            time.sleep(0.05)
            said.write(self.item("ssnc", "paus"))
            self.assertIsNone(self.take())
            connections = self.audio_input.connections
            said.write(self.item("ssnc", "pres"))
            sound.write(b"\x00\x30" * (SECOND // 2))
            self.assertEqual(set(self.take()), {12288})
            thread.join(3)
        self.assertEqual(self.audio_input.connections, connections)

    def test_tells_a_new_stream_from_a_pause(self):
        os.mkfifo(self.pipe)
        os.mkfifo(self.news)
        thread = self.read(6)
        with open(self.pipe, "wb", buffering=0) as sound, open(self.news, "wb", buffering=0) as said:
            for codes, streams in ((("paus", "pend", "conn", "pbeg"), 1), (("paus",), 1), (("pend",), 1)):
                sound.write(b"\x00\x10" * (SECOND // 2))
                self.assertIsNotNone(self.take())
                for code in codes:
                    said.write(self.item("ssnc", code))
                    time.sleep(0.03)
                self.assertIsNone(self.take())
                self.assertEqual(self.audio_input.streams, streams)
                said.write(self.item("ssnc", "pres"))
                time.sleep(0.05)
            thread.join(3)

    def test_says_whats_on_until_the_stream_ends(self):
        data = (self.item("core", "minm", b"The Game") + self.item("core", "asar", b"ESPN") +
                self.item("core", "asgn", b"Sports") + self.item("ssnc", "mden"))
        first, rest = airplay.parse(data[:20])
        items, rest = airplay.parse(rest + data[20:])
        self.assertFalse(first)
        self.assertFalse(rest.strip())
        self.audio_input.update(items)
        self.assertEqual(self.audio_input.program, Program(title="The Game", channel="ESPN", more={"genre": "Sports"}))
        self.assertTrue(self.audio_input.update([("ssnc", "pend", b"")]))
        self.assertEqual(self.audio_input.program, Program())

    def test_being_chosen_again_counts_and_disconnect_clears_a_pause(self):
        self.audio_input.update([("ssnc", "conn", b""), ("core", "minm", b"Movie"), ("ssnc", "paus", b"")])
        self.assertTrue(self.audio_input.paused)
        self.assertTrue(self.audio_input.update([("ssnc", "disc", b""), ("ssnc", "conn", b"")]))
        self.assertEqual(self.audio_input.connections, 2)
        self.assertFalse(self.audio_input.paused)
        self.assertEqual(self.audio_input.program, Program())

    def test_receiver_starts_late_and_reconnects_without_metadata(self):
        with self.assertLogs("muter", level="WARNING") as logs:
            thread = self.read(3)
            time.sleep(0.15)
            os.mkfifo(self.pipe)
            with open(self.pipe, "wb", buffering=0) as sound:
                sound.write(bytes(SECOND))
                sound.write(b"\x00\x10" * (SECOND // 2))
                self.assertEqual(set(self.take()), {4096})
                sound.write(b"\x00\x20" * 1000)
            self.assertIsNone(self.take())
            before = self.audio_input.connections
            with open(self.pipe, "wb", buffering=0) as sound:
                sound.write(b"\x00\x30" * (SECOND // 2))
                self.assertEqual(set(self.take()), {12288})
            thread.join(3)
        self.assertGreater(self.audio_input.connections, before)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("setup-airplay.sh", logs.output[0])

    def test_a_silent_keepalive_cannot_override_pause_but_real_sound_can(self):
        os.mkfifo(self.pipe)
        os.mkfifo(self.news)
        thread = self.read(3)
        with open(self.pipe, "wb", buffering=0) as sound, open(self.news, "wb", buffering=0) as said:
            sound.write(b"\x00\x10" * (SECOND // 2))
            self.take()
            said.write(self.item("ssnc", "paus"))
            self.assertIsNone(self.take())
            sound.write(bytes(SECOND * 5))
            self.assertTrue(self.audio_input.paused)
            sound.write(b"\x00\x20" * (SECOND // 2 * airplay.MISSED))
            sound.write(b"\x00\x30" * (SECOND // 2))
            self.assertEqual(set(self.take()), {12288})
            thread.join(3)

    def test_metadata_that_never_finishes_is_bounded(self):
        _, tail = airplay.parse(b"x" * 1000000)
        self.assertLess(len(tail), 200000)
        items, _ = airplay.parse(tail + self.item("ssnc", "paus"))
        self.assertEqual(items, [("ssnc", "paus", b"")])

    def test_sender_updates_alone_cannot_keep_a_break_muted(self):
        os.mkfifo(self.pipe)
        os.mkfifo(self.news)
        with patch.object(airplay, "STALL", 0.12):
            thread = self.read(2)
            with open(self.pipe, "wb", buffering=0) as sound, open(self.news, "wb", buffering=0) as said:
                sound.write(b"\x00\x10" * (SECOND // 2))
                self.take()
                for _ in range(15):
                    said.write(self.item("ssnc", "prgr"))
                    time.sleep(0.02)
                    if not thread.is_alive():
                        break
                self.assertIsNone(self.output.get_nowait())
            thread.join(3)


class CommandTests(Folder):
    def hear(self, audio_input, count):
        heard = audio_input.seconds()
        return [next(heard) for _ in range(count)]

    def test_a_program_that_ends_is_started_again(self):
        program(self.folder, "arecord", "import sys\nsys.stdout.buffer.write(b'\\x00\\x10' * 96000)\n"
                                        "sys.exit('arecord: read error')")
        with self.assertLogs("muter", level="WARNING") as logs:
            audio_input = bluetooth.Bluetooth("AA:BB:CC:DD:EE:02")
            first, stop, again = self.hear(audio_input, 3)
        self.assertEqual(audio_input.connections, 2)
        self.assertEqual((len(first), stop, len(again)), (96000, None, 96000))
        self.assertEqual(len(logs.output), 1)
        self.assertIn("read error", logs.output[0])

    def test_silence_counts_as_stopped_but_a_short_one_does_not(self):
        program(self.folder, "arecord", "import sys, time\n"
                "for loud in [1] + [0] * 3 + [1] + [0] * 20 + [1]:\n"
                "    sys.stdout.buffer.write((b'\\x00\\x10' if loud else b'\\x00\\x00') * 96000)\n"
                "sys.stdout.flush(); time.sleep(5)")
        heard = self.hear(bluetooth.Bluetooth("AA:BB:CC:DD:EE:02"), 5 + 9 + 1 + 1)
        said = "".join("-" if s is None else "x" if np.any(s) else "." for s in heard)
        self.assertEqual(said, "x...x" + "." * 9 + "-x")

    def test_a_missing_program_says_what_to_install(self):
        audio_input = line.Line("Device")
        with patch.dict(os.environ, PATH=str(self.folder)):
            chunk, problem = next(audio_input.chunks())
        self.assertIsNone(chunk)
        self.assertIn("alsa-utils", audio_input.explain(problem))

    def test_linux_player_uses_only_the_named_playback_output(self):
        output = "alsa_output.pci-0000_00_1f.3.hdmi-stereo"
        audio_input = plugins.make("audio_input", {"kind": "pipewire", "output": output})
        for name in ("", "auto", "66", "alsa_input.mic", "--help"):
            with self.assertRaisesRegex(ValueError, "alsa_output"):
                type(audio_input)(name)
        for raw in (True, False):
            program(self.folder, "pw-record", "import sys\n"
                    f"if '--help' in sys.argv: print({'--raw' if raw else 'usage'!r}); sys.exit()\n"
                    "sys.stdout.buffer.write(b'\\x00\\x10' * 96000)\n")
            command = audio_input.command()
            self.assertEqual("--raw" in command, raw)
            self.assertIn("--target=" + output, command)
            props = command[command.index("-P") + 1]
            for prop in ("stream.capture.sink", "node.dont-fallback", "node.dont-reconnect", "node.dont-move"):
                self.assertIn(prop + "=true", props)
            self.assertEqual(len(self.hear(audio_input, 1)[0]), 96000)

    def test_the_tv_not_being_connected_is_not_a_problem(self):
        self.assertEqual(bluetooth.Bluetooth("AA:BB:CC:DD:EE:02").explain("arecord: main:831: audio open error: No such device"), "")


class LineTests(Folder):
    def test_configured_card_reports_one_channel(self):
        program(self.folder, "arecord", "print('**** List of CAPTURE Hardware Devices ****')\n"
                "print('card 1: C920 [HD Pro Webcam C920], device 0: USB Audio [USB Audio]')\n"
                "print('card 2: Device [USB PnP Sound Device], device 0: USB Audio [USB Audio]')")
        (self.folder / "Device").mkdir()
        (self.folder / "Device" / "stream0").write_text(
            "Playback:\n  Interface 1\n    Channels: 2\nCapture:\n  Interface 2\n    Channels: 1\n")
        with patch.object(line, "CARDS", self.folder):
            audio_input = line.Line("Device")
            self.assertEqual(line.cards(), [("Device", "USB PnP Sound Device — USB Audio [USB Audio] (Device:0)")])
            self.assertIn("plughw:CARD=Device", audio_input.command())
            self.assertFalse(audio_input.stereo)
            self.assertIn("one channel", line.Line("Device").hint)

    def test_multiple_endpoints_include_the_digital_input_and_require_a_choice(self):
        program(self.folder, "arecord", "import os\nassert os.environ['LC_ALL'] == 'C'\n"
                "print('card 2: USB [USB Adapter], device 0: Analog [Line In]')\n"
                "print('card 2: USB [USB Adapter], device 1: Digital [IEC958]')")
        self.assertEqual([setting for setting, _ in line.cards()], ["USB", "USB:1"])
        with self.assertRaisesRegex(ValueError, "Set card"):
            line.Line().command()
        selected = line.Line.setup(Mock(choose=Mock(return_value=1)), {})
        self.assertEqual(selected, {"card": "USB:1"})
        self.assertIn("plughw:CARD=USB,DEV=1", line.Line(**selected).command())
        for card in ("../bad", "USB,DEV=2", "USB:abc"):
            with self.assertRaisesRegex(ValueError, "recording input"):
                line.Line(card)

    def test_wired_input_requires_a_choice_and_checks_the_port_each_time(self):
        program(self.folder, "arecord", "print('card 1: USB [USB Adapter], device 0: Microphone [Mic]')\n"
                "print('card 1: USB [USB Adapter], device 1: Digital [IEC958]')")
        self.assertEqual([key for key, _ in line.cards()], ["USB:1"])
        with self.assertRaisesRegex(ValueError, "Set card"):
            line.Line()
        with self.assertRaisesRegex(OSError, "wired input"):
            line.Line("USB").command()
        cable = line.Line("USB:1")
        self.assertIn("plughw:CARD=USB,DEV=1", cable.command())
        with patch.object(line, "cards", return_value=[("Other", "Stereo")]):
            with self.assertRaises(OSError):
                cable.command()

    def hiss(self, level, seconds):
        """The hiss of a cheap sound card at `level` dB, with the constant that such cards add to each sample."""
        random = np.random.default_rng(1)
        for _ in range(seconds):
            yield random.normal(60, 32768 * 10 ** (level / 20), SECOND // 2).astype(np.int16)

    @staticmethod
    def level(samples):
        return 10 * np.log10(np.mean((samples.astype(float) / 32768) ** 2) + 1e-12)

    def test_hiss_becomes_silence_and_sound_stays(self):
        hush = line.Hush()
        for samples in self.hiss(-70, 3):
            quiet = hush.clean(samples)
        self.assertLess(self.level(quiet), -85)
        loud = np.random.default_rng(2).normal(60, 2000, SECOND // 2).astype(np.int16)
        self.assertAlmostEqual(self.level(hush.clean(loud)), self.level(loud - 60), delta=0.2)

    def test_a_gap_between_ads_is_silent_the_first_time(self):
        random = np.random.default_rng(3)
        samples = random.normal(0, 2000, SECOND // 2)
        samples[24000:48000] = random.normal(0, 8, 24000)  # a quarter of a second of hiss at -72 dB
        cleaned = line.Hush().clean(samples.astype(np.int16))
        self.assertLess(self.level(cleaned[26400:45600]), -85)

    def test_an_optical_cable_has_no_hiss_to_take_out(self):
        audio_input, random = line.Line("Device"), np.random.default_rng(5)
        show = [(random.normal(0, 2000, SECOND // 2) + 300 * np.sin(np.arange(SECOND // 2) / 9000 + i)).astype(np.int16)
                for i in range(6)]
        show[4][24000:48000] = 0  # a quarter of a second of digital silence, after sound whose average wanders
        cleaned = [audio_input.clean(samples) for samples in show[:4]]
        self.assertTrue(audio_input.hiss)
        cleaned += [audio_input.clean(samples) for samples in show[4:]]
        self.assertFalse(audio_input.hiss)
        for before, after in zip(show, cleaned):
            np.testing.assert_array_equal(before, after)
        audio_input.stopped()
        self.assertFalse(audio_input.hiss)

    def test_nothing_from_a_card_thats_starting_doesnt_make_it_optical(self):
        hush = line.Hush()
        hush.clean(np.zeros(SECOND // 2, np.int16))
        for samples in self.hiss(-80, 3):
            quiet = hush.clean(samples)
        self.assertTrue(hush.hiss)
        self.assertLess(self.level(quiet), -85)

    def test_the_constant_is_learned_from_silence_not_from_the_show(self):
        hush, random = line.Hush(), np.random.default_rng(6)
        for i in range(20):  # a rumble that shifts each second's average
            show = random.normal(60, 2000, SECOND // 2) + 3000 * np.sin(np.arange(SECOND // 2) / 30000 + i)
            hush.clean(show.astype(np.int16))
        gap = show.astype(np.int16)
        gap[24000:48000] = random.normal(60, 3, 24000)  # hiss at -81 dB
        self.assertLess(self.level(hush.clean(gap)[24000:48000]), -80)

    def test_quiet_sound_above_the_hiss_is_left_alone(self):
        hush, random = line.Hush(), np.random.default_rng(4)
        for samples in self.hiss(-75, 2):
            hush.clean(samples)
        murmur = random.normal(60, 32768 * 10 ** (-66 / 20), SECOND // 2).astype(np.int16)
        self.assertAlmostEqual(self.level(hush.clean(murmur)), self.level(murmur - 60), delta=0.5)


class BluetoothTests(Folder):
    address = "AA:BB:CC:DD:EE:02"

    def test_pairing_pins_the_tv_for_listening_or_turning_on_and_never_uses_the_last_sender(self):
        config = settings.Settings(data_dir=self.folder, audio_input={"kind": "bluetooth"})
        with self.assertRaisesRegex(ValueError, "pair"):
            config.make_audio_input().command()
        with patch.object(bluetooth_pairing, "pair", return_value=self.address), patch("builtins.print"):
            asyncio.run(config.make_audio_input().pair(AsyncMock()))
        self.assertEqual((self.folder / "bluetooth.address").stat().st_mode & 0o777, 0o600)
        self.assertIn(f"DEV={self.address},", config.make_audio_input().command()[3])
        other = settings.Settings(data_dir=self.folder, audio_input={"kind": "line", "card": "USB"}, controls=[config.audio_input])
        self.assertIn(f"DEV={self.address},", other.make_controls(other.make_audio_input())[0].audio_input.command()[3])
        with patch.object(bluetooth_pairing, "pair", side_effect=OSError("timeout")) as pair:
            self.assertEqual(asyncio.run(config.make_audio_input().pair(AsyncMock(return_value=""))), self.address)
            pair.assert_not_awaited()
            with self.assertRaises(OSError):
                asyncio.run(config.make_audio_input().pair(AsyncMock(return_value="y")))
        self.assertEqual(config.make_audio_input().source(), self.address)
        config.make_audio_input().saved.write_text("bad")
        with self.assertRaisesRegex(ValueError, "address"):
            config.make_audio_input().command()
        config.audio_input["address"] = self.address.lower()
        self.assertEqual(config.make_audio_input().source(), self.address)
        for invalid in ("00:00:00:00:00:00", "a TV", self.address + ",PROFILE=sco"):
            with self.assertRaisesRegex(ValueError, "address"):
                bluetooth.Bluetooth(invalid)

    def setUp(self):
        super().setUp()
        # Stand in for the system bus and the optional pairing library.
        self.bus = Mock()
        self.adapter, self.tv, self.phone, self.manager = AsyncMock(), AsyncMock(), AsyncMock(), AsyncMock()
        self.adapter.get_alias.return_value = "Muter Den"
        self.tv.get_address.return_value = self.address
        self.tv.get_alias.return_value = "Living room"
        self.phone.get_address.return_value = "AA:BB:CC:DD:EE:01"
        self.phone.get_alias.return_value = "Phone"
        root = AsyncMock()
        root.call_get_managed_objects.return_value = {"/pi": {"org.bluez.Adapter1": {}}}
        objects = {"/": root, "/org/bluez": self.manager, "/pi": self.adapter, "/tv": self.tv, "/phone": self.phone}
        self.bus.introspect = AsyncMock()
        self.bus.get_proxy_object.side_effect = lambda _, path, info: Mock(get_interface=lambda name: objects[path])
        service = Mock(dbus_method=lambda: (lambda function: function))
        service.ServiceInterface = type("Service", (), {"__init__": lambda self, name: None})
        fake = {"dbus_fast": Mock(DBusError=PermissionError, DBusFastError=PermissionError), "dbus_fast.service": service,
                "dbus_fast.aio": Mock(MessageBus=lambda **kwargs: Mock(connect=AsyncMock(return_value=self.bus)))}
        self.enterContext(patch.dict(sys.modules, fake))
        self.enterContext(patch("builtins.print"))

    def test_only_the_confirmed_device_can_pair_and_trust_waits_for_the_bond(self):
        ask = AsyncMock(side_effect=["n", "yes"])

        async def connect(on):
            if not on:
                return
            agent = self.bus.export.call_args.args[1]
            with self.assertRaises(PermissionError):
                await agent.RequestAuthorization("/phone")
            await agent.RequestConfirmation("/tv", 1234)
            await agent.AuthorizeService("/tv", "audio")
            with self.assertRaises(PermissionError):
                await agent.AuthorizeService("/phone", "audio")
            self.tv.set_trusted.assert_not_awaited()

        self.tv.get_paired.side_effect = [False, True]
        self.adapter.set_discoverable.side_effect = connect
        self.assertEqual(asyncio.run(bluetooth_pairing.pair("", ask)), self.address)
        self.assertEqual(ask.await_count, 2)
        self.assertIn("Living room", ask.await_args.args[0])
        self.assertIn("001234", ask.await_args.args[0])
        self.tv.set_trusted.assert_awaited_once_with(True)
        self.phone.set_trusted.assert_not_awaited()
        self.manager.call_request_default_agent.assert_awaited_once_with(bluetooth_pairing.AGENT)
        self.assert_hidden()

    def assert_hidden(self):
        self.adapter.set_pairable.assert_awaited_with(False)
        self.adapter.set_discoverable.assert_awaited_with(False)
        self.bus.disconnect.assert_called_once()

    def test_other_addresses_are_denied_and_timeout_hides_the_adapter(self):
        ask = AsyncMock(return_value="yes")

        async def connect(on):
            if on:
                with self.assertRaises(PermissionError):
                    await self.bus.export.call_args.args[1].RequestAuthorization("/phone")

        self.adapter.set_discoverable.side_effect = connect
        with patch.object(bluetooth_pairing, "PAIR_FOR", 0.05), self.assertRaisesRegex(OSError, "no TV paired"):
            asyncio.run(bluetooth_pairing.pair(self.address, ask))
        ask.assert_not_awaited()
        self.phone.set_trusted.assert_not_awaited()
        self.assert_hidden()

    def test_a_failed_trust_never_saves_a_device(self):
        async def connect(on):
            if on:
                await self.bus.export.call_args.args[1].RequestAuthorization("/tv")
        self.adapter.set_discoverable.side_effect = connect
        self.tv.set_trusted.side_effect = PermissionError("cannot trust")
        speaker = settings.Settings(data_dir=self.folder, audio_input={"kind": "bluetooth"}).make_audio_input()
        with self.assertRaisesRegex(OSError, "cannot trust"):
            asyncio.run(speaker.pair(AsyncMock(return_value="yes")))
        self.assertFalse(speaker.saved.exists())
        self.assert_hidden()

    def test_cancelled_request_cannot_take_the_next_terminal_answer(self):
        async def exchange(write):
            confirmed = asyncio.get_running_loop().create_future()
            agent = bluetooth_pairing.agent(self.bus, "", tryout.ask, confirmed)
            first = asyncio.create_task(agent.RequestAuthorization("/phone"))
            await asyncio.sleep(0)
            self.assertFalse(first.done())
            agent.Cancel()
            with self.assertRaises(PermissionError):
                await first
            self.assertFalse(confirmed.done())
            os.write(write, b"yes\n")
            await asyncio.wait_for(agent.RequestAuthorization("/tv"), 1)
            self.assertEqual(confirmed.result(), (self.tv, self.address))

        read, write = os.pipe()
        self.addCleanup(os.close, write)
        with os.fdopen(read) as terminal, patch.object(sys, "stdin", terminal):
            with patch.object(terminal, "isatty", return_value=True):
                asyncio.run(exchange(write))
