"""Tests for Apple TV."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from tests.pretend import Keyed, library, make
from drivers.apple_tv import AppleTV
from drivers.discover import found_by, rules
from changes import Mute
from parts import Event, Program

HOST = "192.0.2.30"


class PretendAudio:
    """Apple TV's audio outputs, as pyatv shows them. `levels` are the speakers' real volumes, from 0 to 100. One that's
    missing doesn't answer. `own` is how Apple TV identifies its own output."""

    def __init__(self, *names, own="", levels=None):
        self.output_devices = [SimpleNamespace(name=n, identifier=str(i), volume=0.0) for i, n in enumerate(names)]
        self.levels, self.own = levels or {}, own
        self.remove_output_devices, self.add_output_devices = AsyncMock(), AsyncMock()
        self.set_volume = AsyncMock(side_effect=self.changed)

    async def changed(self, level, output_device):
        self.levels[output_device.identifier] = level

    def get(self, protocol):
        about = SimpleNamespace(uniqueIdentifier=self.own, deviceUID="")
        return SimpleNamespace(protocol=SimpleNamespace(device_info=SimpleNamespace(inner=about),
                                                        send_and_receive=self.answer))

    async def answer(self, question, timeout):
        level = self.levels.get(question.inner.outputDeviceUID)
        return SimpleNamespace(type="answer", inner=SimpleNamespace(volume=(level or 0) / 100,
                                                                    HasField=lambda _: level is not None))


def pretend_pyatv(**more):
    """The parts of pyatv that Muter uses."""
    messages = SimpleNamespace(create=lambda kind: SimpleNamespace(type=kind, inner=SimpleNamespace()))
    protobuf = SimpleNamespace(GET_VOLUME_MESSAGE="question", GET_VOLUME_RESULT_MESSAGE="answer",
                               extract_inner=lambda message: message.inner)
    return {"pyatv": library("pyatv", **more),
            "pyatv.const": library("pyatv.const", OperatingSystem=SimpleNamespace(TvOS="tvOS"),
                                   Protocol=SimpleNamespace(AirPlay="airplay", MRP="mrp")),
            "pyatv.interface": library("pyatv.interface", OutputDevice=lambda identifier, volume:
                                       SimpleNamespace(identifier=identifier, volume=volume)),
            "pyatv.protocols": library("pyatv.protocols"),
            "pyatv.protocols.mrp": library("pyatv.protocols.mrp", messages=messages, protobuf=protobuf)}


def apple_tv(speaker):
    """The driver, as it is when the settings give Muter's own speaker this name."""
    box = AppleTV(HOST)
    box.muter_name = speaker
    return box


class AppleTVTests(Keyed):
    def test_discovery_keeps_the_address_and_names_are_only_labels(self):
        rule = next(rule for rule in rules() if rule["kind"] == "apple-tv")
        found = found_by(rule, "Den", "mDNS", HOST)
        self.assertEqual(found.device(), {"kind": "apple-tv", "host": HOST})
        self.assertEqual(AppleTV(HOST).key_name, AppleTV(HOST, name="Den").key_name)
        for host in ("", "Den", "0.0.0.0", "224.0.0.251", "255.255.255.255", "::1"):
            with self.subTest(host=host), self.assertRaisesRegex(ValueError, "IPv4"):
                AppleTV(host)

    async def test_the_apple_tv_says_whats_on(self):
        box, heard = AppleTV(HOST), []
        box.tell = lambda event: heard.append(event.value)
        box.say_program()  # not connected yet
        box.atv = Mock()
        box.atv.metadata.app = Mock(identifier="com.example.sports")
        box.atv.metadata.app.name = "Sports"
        show = dict(title="Episode 3", artist="ESPN", series_name="The Show", genre=None)
        box.playstatus_update(None, Mock(**show))
        box.say_program()
        box.atv.metadata.app = None  # its home screen
        box.say_program()
        self.assertEqual(heard, [Program(title="The Show", channel="ESPN", app="Sports"), Program(app="nothing")])
        box.atv.metadata.app = SimpleNamespace(name="News")
        box.say_program()
        self.assertEqual(heard[-1], Program(app="News"))
        box.playstatus_update(None, Mock(**show))
        box.playstatus_error(None, OSError())
        self.assertEqual(heard[-1], Program(app="News"))

    async def test_sound_only_does_not_subscribe_to_program_updates(self):
        box = AppleTV(HOST)
        box.jobs = {"sound"}
        box.tell = Mock()
        atv = Mock()
        atv.close.return_value = []
        box.connect = AsyncMock(return_value=atv)
        running = asyncio.create_task(box.run())
        await asyncio.sleep(0)
        self.assertIs(box.atv, atv)
        running.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await running
        atv.push_updater.start.assert_not_called()
        box.tell.assert_not_called()
        atv.close.assert_called_once()

    async def test_the_apple_tv_pairs_and_mutes(self):
        asked = []
        outputs = {"Den": "tv-id", "Muter": "pi-id"}

        class Pairing:
            has_paired, begin, finish, close = True, AsyncMock(), AsyncMock(), AsyncMock()
            pin = staticmethod(asked.append)

        class FileStorage:
            def __init__(self, path, loop):
                self.path = Path(path)

            async def load(self):
                pass

            async def save(self):
                self.path.write_text("{}")

        def box(name, host=HOST, model="AppleTV4K"):
            return SimpleNamespace(name=name, identifier=f"{name}-id", address=host,
                                   all_identifiers=[f"{name}-id"], device_info=SimpleNamespace(
                operating_system="tvOS", model=SimpleNamespace(name=model)))
        atv = Mock()
        atv.audio.get.return_value = None
        atv.audio.output_devices = [SimpleNamespace(name=n, identifier=i) for n, i in outputs.items()]
        target = atv.audio.output_devices[0]
        atv.audio.remove_output_devices = AsyncMock(side_effect=lambda _: atv.audio.output_devices.remove(target))
        atv.audio.add_output_devices = AsyncMock(side_effect=lambda _: atv.audio.output_devices.append(target))
        den = box("Den")
        scan = AsyncMock(return_value=[den, box("Bedroom", "192.0.2.40"), box("Kitchen", model="HomePodMini")])
        pyatv = {**pretend_pyatv(scan=scan, pair=AsyncMock(return_value=Pairing()),
                                 connect=AsyncMock(return_value=atv)),
                 "pyatv.storage": library("pyatv.storage"),
                 "pyatv.storage.file_storage": library("pyatv.storage.file_storage", FileStorage=FileStorage)}
        with patch.dict(sys.modules, pyatv), patch("plugins.missing", return_value=[]), patch("builtins.print"):
            tv = make("apple-tv", {"host": HOST, "name": "Den"})
            with self.assertRaisesRegex(OSError, "Den needs pairing"):
                await tv.connect()
            scan.assert_not_awaited()
            await tv.pair(AsyncMock(return_value=" 1234 "))
            self.assertEqual(scan.await_args.kwargs["hosts"], [HOST])
            self.assertIs(pyatv["pyatv"].pair.await_args.args[0], den)
            self.assertEqual(asked, ["1234"])
            self.assertEqual((Path(self.folder.name) / "apple-tv.json").stat().st_mode & 0o777, 0o600)
            for reply in ([], [box("Bedroom")], [box("Den", "192.0.2.90")], [box("Den", model="HomePod")]):
                scan.return_value = reply
                with self.assertRaisesRegex(OSError, "find"):
                    await tv.connect()
            pyatv["pyatv"].connect.assert_not_awaited()
            scan.return_value = [den]
            tv.atv = await tv.connect()
            self.assertEqual(scan.await_count, 6)
            for call in scan.await_args_list[1:]:
                self.assertEqual(call.kwargs["hosts"], [HOST])
                self.assertEqual(call.kwargs["identifier"], "Den-id")
            await tv.set_mute(True)
            atv.audio.remove_output_devices.assert_awaited_once_with("tv-id")
            await tv.set_mute(False)
            atv.audio.add_output_devices.assert_awaited_once_with("tv-id")
            self.assertNotIn("tv_output", tv.key)
            self.assertFalse(await tv.set_mute(False))
            atv.audio.add_output_devices.assert_awaited_once()

    def outputs(self, *names, **more):
        for patcher in (patch.dict(sys.modules, pretend_pyatv()), patch("drivers.apple_tv.asyncio.sleep", AsyncMock())):
            patcher.start()
            self.addCleanup(patcher.stop)
        box = apple_tv("Muter Den")
        box.save_key({"identifier": "paired-id", "name": "Den"})
        box.atv = Mock(audio=PretendAudio(*names, **more))
        return box

    async def test_turns_homepods_down_and_back_and_leaves_out_a_tv_that_was_already_out(self):
        box = self.outputs("Muter Den", "Kitchen", "Porch", levels={"0": 80, "1": 35, "2": 0})
        audio = box.atv.audio
        mute = Mute(box)
        await mute.look()
        await mute.make()
        self.assertEqual(audio.levels, {"0": 80, "1": 0, "2": 0})
        self.assertEqual(box.key["speakers"], {"1": 35})
        await mute.put_back()
        self.assertEqual(audio.levels, {"0": 80, "1": 35, "2": 0})
        self.assertNotIn("speakers", box.key)
        audio.remove_output_devices.assert_not_awaited()
        audio.add_output_devices.assert_not_awaited()

    async def test_a_homepod_with_the_same_name_isnt_taken_for_the_tv(self):
        box = self.outputs("Den", "Den", "Muter Den", own="1", levels={"0": 20})
        audio = box.atv.audio
        audio.remove_output_devices.side_effect = lambda _: audio.output_devices.pop(1)
        self.assertTrue(await box.set_mute(True))
        audio.remove_output_devices.assert_awaited_once_with("1")
        self.assertEqual(audio.levels, {"0": 0})

    async def test_turning_a_homepod_up_in_a_break_unmutes_and_keeps_the_viewers_level(self):
        box = self.outputs("Muter Den", "Kitchen", "Porch", levels={"1": 35, "2": 50})
        heard, audio = [], box.atv.audio
        box.tell = heard.append
        kitchen = audio.output_devices[1]
        await box.set_mute(True)
        box.volume_device_update(kitchen, 35, 0)  # Muter's own change
        self.assertEqual(heard, [])
        audio.levels["1"] = 6
        box.volume_device_update(kitchen, 0, 6)
        self.assertEqual(heard, [Event("mute", False)])
        self.assertTrue(await box.set_mute(False))
        box.volume_device_update(audio.output_devices[2], 0, 50)
        self.assertEqual(audio.levels, {"1": 6, "2": 50})
        self.assertEqual(len(heard), 1)
        self.assertFalse(await box.set_mute(False))

    async def test_a_restarted_muter_turns_homepods_back_up_to_the_first_level(self):
        box = self.outputs("Muter Den", "Kitchen", levels={"1": 35})
        audio = box.atv.audio
        audio.set_volume.side_effect = None  # it takes the command, and does nothing
        with self.assertRaisesRegex(OSError, "confirmed"):
            await box.set_mute(True)
        audio.levels["1"] = 3  # partway down
        audio.set_volume.side_effect = audio.changed
        await box.set_mute(True)
        self.assertEqual(audio.levels["1"], 0)
        restarted = apple_tv("Muter Den")
        restarted.atv = box.atv
        await restarted.set_mute(False)
        self.assertEqual(audio.levels["1"], 35)

    async def test_leaves_alone_a_speaker_whose_volume_it_couldnt_put_back(self):
        box = self.outputs("Den", "Muter Den", "Kitchen")
        audio = box.atv.audio
        audio.remove_output_devices.side_effect = lambda _: audio.output_devices.pop(0)
        with self.assertLogs("muter", "WARNING"):
            self.assertTrue(await box.set_mute(True))
        audio.set_volume.assert_not_awaited()
        only = self.outputs("Muter Den", "Kitchen")
        with self.assertLogs("muter", "WARNING"), self.assertRaisesRegex(OSError, "don't say their volume"):
            await only.set_mute(True)
        only.atv.audio.output_devices[1].volume = 40.0  # it reported a change since, so pyatv knows
        await only.set_mute(True)
        self.assertEqual(only.key["speakers"], {"1": 40.0})

    async def test_a_speaker_the_viewer_stopped_using_doesnt_hold_up_the_rest(self):
        box = self.outputs("Muter Den", "Kitchen", levels={"1": 35})
        await box.set_mute(True)
        box.atv.audio.output_devices.pop()
        with self.assertLogs("muter", "WARNING"):
            await box.set_mute(False)
        self.assertEqual(box.atv.audio.set_volume.await_args.args, (35,))
        self.assertNotIn("speakers", box.key)

    async def test_wrong_room_or_ambiguous_names_cannot_remove_the_tv(self):
        for others in (("Muter Den upstairs",), ("Muter Den", "Muter Den"), ("Den", "Muter Den"), (None,)):
            box = self.outputs("Den", *others)
            with self.assertRaises(OSError):
                await box.set_mute(True)
            box.atv.audio.remove_output_devices.assert_not_awaited()
            self.assertFalse(await box.set_mute(False))
            box.atv.audio.add_output_devices.assert_not_awaited()

    async def test_a_lost_reply_does_not_forget_what_to_restore(self):
        box = self.outputs("Den", "Muter Den")
        audio = box.atv.audio
        with self.assertRaisesRegex(OSError, "confirmed removal"):
            await box.set_mute(True)
        target = audio.output_devices.pop(0)  # the command did arrive, only late
        restarted = apple_tv("Muter Den")
        restarted.atv = box.atv
        with self.assertRaisesRegex(OSError, "confirmed.*back"):
            await restarted.set_mute(False)
        self.assertEqual(restarted.key["tv_output"], target.identifier)
        audio.output_devices.append(target)
        await restarted.set_mute(False)
        audio.add_output_devices.assert_awaited_once_with(target.identifier)
        self.assertNotIn("tv_output", restarted.key)
