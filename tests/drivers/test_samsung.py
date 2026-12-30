"""Tests for Samsung's TVs and soundbars."""
import asyncio
import json
import sys
import unittest
from unittest.mock import AsyncMock, patch

from tests.pretend import PretendWeb, PretendSocket, Keyed, BarTests, library, make, renderer
from drivers.samsung import frame
from pairing_keys import Keys
from parts import KEEP, MUTE, Uncertain, Unsupported
from screen import SWITCH, ScreenEffect
from tv import TV
from sound import Wanted


class SamsungTests(Keyed):
    async def test_samsung_presses_keys_and_keeps_its_token(self):
        sent, made = [], []

        class Remote:
            def __init__(self, host, port, token, name, timeout, key_press_delay):
                self.token, self.alive = token or "tv-token", True
                made.append(self)

            def is_alive(self):
                return self.alive

            async def start_listening(self):
                pass

            async def send_command(self, command):
                if not self.alive:
                    raise ConnectionError("closed")
                sent.append(command)

            async def close(self):
                pass

        class SendRemoteKey:
            @staticmethod
            def click(key):
                return key

        modules = {"samsungtvws": library("samsungtvws"),
                   "samsungtvws.async_remote": library("samsungtvws.async_remote", SamsungTVWSAsyncRemote=Remote),
                   "samsungtvws.remote": library("samsungtvws.remote", SendRemoteKey=SendRemoteKey)}
        with patch.dict(sys.modules, modules), patch("plugins.missing", return_value=[]):
            tv = make("samsung", {"host": "10.0.0.8"})
            await tv.toggle_mute()
            made[0].alive = False  # the TV was turned off, and on again
            await tv.set_input("hdmi3")
        self.assertEqual(sent, ["KEY_MUTE", "KEY_HDMI3"])
        self.assertEqual(len(made), 2)
        self.assertEqual(Keys.get("samsung 10.0.0.8"), "tv-token")


class FrameTests(Keyed):
    """Art Mode, as an input to switch to."""

    def setUp(self):
        super().setUp()
        self.mode, self.listens, self.did, self.token = "off", True, [], None
        test = self

        class SamsungTVArt:
            def __init__(self, host, token, port, timeout, name):
                test.token = token

            def get_artmode(self):
                return test.mode

            def set_artmode(self, mode):
                test.did.append(f"art {mode}")
                if test.listens:
                    test.mode = mode

            def close(self):
                pass

        self.enterContext(patch.dict(sys.modules, {
            "samsungtvws": library("samsungtvws"),
            "samsungtvws.art": library("samsungtvws.art", SamsungTVArt=SamsungTVArt)}))
        self.enterContext(patch("plugins.missing", return_value=[]))
        self.enterContext(patch("drivers.samsung.time.sleep"))
        self.tv = make("samsung", {"host": "10.0.0.8", "key": "token"})
        self.tv.jobs = {"screen"}
        self.tv.press = AsyncMock(side_effect=self.did.append)
        self.unit = TV(self.tv, Wanted(sound=KEEP), ScreenEffect(SWITCH, show="art", usual_input="hdmi1"))

    async def test_only_a_frame_has_it(self):
        for support, art in (("true", True), ("false", False), (None, False)):
            body = json.dumps({"device": {"FrameTVSupport": support} if support else {}})
            with patch("drivers.samsung.http", AsyncMock(return_value=(200, body))), \
                    patch("drivers.samsung.find_renderer", AsyncMock(return_value=None)):
                self.assertEqual("art" in (await self.tv.probe()).screen["inputs"], art)
        with self.assertRaises(Unsupported):
            self.unit.want(self.unit.wanted, self.unit.screen)

    async def test_shows_art_then_the_input_to_watch(self):
        for _ in range(2):
            await self.unit.hide(True)
            await self.unit.hide(False)
        self.assertEqual(self.did, ["art on", "art off", "KEY_HDMI1"] * 2)
        self.assertEqual(self.token, "token")

    async def test_leaving_art_with_the_remote_brings_the_program_back(self):
        await self.unit.hide(True)
        with patch("drivers.samsung.ASK_ART", 0):
            running = asyncio.create_task(self.tv.run())
            await asyncio.sleep(0.05)
            self.assertFalse(await self.unit.viewer_took_over())
            self.mode = "off"
            for _ in range(100):
                if took_over := await self.unit.viewer_took_over():
                    break
                await asyncio.sleep(0.01)
            running.cancel()
        self.assertTrue(took_over)
        await self.unit.hide(False)
        self.assertEqual(self.did, ["art on"])  # and it stays on what they chose

    async def test_leaves_art_that_an_earlier_muter_left_on(self):
        self.mode = "on"
        body = json.dumps({"device": {"FrameTVSupport": "true"}})
        with patch("drivers.samsung.http", AsyncMock(return_value=(200, body))), \
                patch("drivers.samsung.find_renderer", AsyncMock(return_value=None)):
            await self.tv.probe()
        await self.tv.set_input("hdmi1")
        await self.tv.set_input("hdmi2")
        self.assertEqual(self.did, ["art off", "KEY_HDMI1", "KEY_HDMI2"])

    async def test_a_change_it_misses_is_asked_for_again(self):
        self.listens = False
        with self.assertRaisesRegex(Uncertain, "Art Mode on"):
            await self.unit.hide(True)
        self.listens = True
        await self.unit.hide(True)
        self.listens = False
        with self.assertRaisesRegex(Uncertain, "Art Mode off"):
            await self.unit.hide(False)
        self.mode = "off"  # late
        await self.unit.hide(False)
        self.assertEqual(self.did, ["art on", "art on", "art off", "KEY_HDMI1"])


class SamsungLegacyTests(unittest.IsolatedAsyncioTestCase):
    def reply(self, payload):
        return b"\x02" + (4).to_bytes(2, "little") + b"Tv01" + len(payload).to_bytes(2, "little") + payload

    async def asyncSetUp(self):
        self.answers = [[self.reply(b"\x0a\x00\x02\x00"), self.reply(b"\x64\x00\x01\x00")]]

        def answer(_):
            return self.answers.pop(0) if self.answers else [self.reply(b"\x00\x00\x00\x00")]
        self.samsung = PretendSocket(answer, split=None)
        await self.samsung.start()
        self.tv = make("samsung-legacy", {"host": "127.0.0.1", "port": self.samsung.port})

    async def asyncTearDown(self):
        await self.tv.close()
        await self.samsung.close()

    def test_frames(self):
        self.assertEqual(frame(b"\x00\x00\x00" + b"\x0c\x00" + b"S0VZX01VVEU="),
                         b"\x00\x00\x00\x11\x00\x00\x00\x00\x0c\x00S0VZX01VVEU=")

    async def test_waits_to_be_allowed_then_presses_keys(self):
        await self.tv.toggle_mute()
        self.assertIn(b"TXV0ZXI=", self.samsung.heard[0])  # "Muter", the name the TV remembers
        self.assertTrue(self.samsung.heard[-1].endswith(b"S0VZX01VVEU="))  # KEY_MUTE

    async def test_says_when_refused(self):
        self.answers = [[self.reply(b"\x64\x00\x00\x00")]]
        with self.assertRaisesRegex(OSError, "refused Muter"):
            await self.tv.toggle_mute()


class VolumeServiceTests(unittest.IsolatedAsyncioTestCase):
    """The UPnP volume service that many of these TVs also have."""
    async def asyncSetUp(self):
        self.state = {"volume": 30, "muted": False}
        self.web = PretendWeb({("POST", "/dmr/control_0"): renderer(self.state)})

    async def asyncTearDown(self):
        self.web.close()

    async def test_samsung_uses_the_volume_service_when_it_has_one(self):
        tv = make("samsung-legacy", {"host": "127.0.0.1", "upnp": f"http://127.0.0.1:{self.web.port}"
                                                                         "/dmr/control_0"})
        self.assertEqual(tv.abilities.sound.mute, "set")
        await tv.set_volume(12)
        self.assertEqual(await tv.get_volume(), 12)

    async def test_a_missing_volume_service_never_triggers_a_remote_key(self):
        tv = make("samsung-legacy", {"host": "127.0.0.1"})
        tv.press = AsyncMock()
        unit = TV(tv)
        with patch("drivers.samsung.find_renderer", return_value=None):
            self.assertFalse(await unit.probe())
            self.assertEqual(unit.sound[1], "set")
            with self.assertRaisesRegex(OSError, "UPnP"):
                await unit.hide(True)
            await unit.hide(False)
        tv.press.assert_not_awaited()

    async def test_samsung_without_one_can_opt_in_to_a_blind_toggle(self):
        tv = make("samsung-legacy", {"host": "127.0.0.1", "blind": True})
        with patch("drivers.samsung.find_renderer", side_effect=AssertionError):
            await tv.probe()
        self.assertEqual((tv.abilities.sound.mute, tv.abilities.sound.reads_mute), ("toggle", ""))
        self.assertEqual(TV(tv, Wanted(sound=MUTE)).sound[1], "blind")


class SoundbarTests(BarTests):
    async def test_samsung_soundbar(self):
        state = {"volume": 20, "muted": False, "tokens": 0}

        def answer(body):
            request = json.loads(body)
            method, params = request["method"], request.get("params", {})
            if method == "createAccessToken":
                state["tokens"] += 1
                return 200, json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"AccessToken": f"t{state['tokens']}"}})
            if params.get("AccessToken") != f"t{state['tokens']}":
                return 200, json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "Invalid token"}})
            result = {}
            if method == "muteControl":
                state["muted"] = params["mute"]
            elif method == "getMute":
                result = {"mute": state["muted"]}
            elif method == "volumeControl":
                state["volume"] = params["volume"]
            elif method == "getVolume":
                result = {"volume": state["volume"]}
            return 200, json.dumps({"jsonrpc": "2.0", "id": 1, "result": result})
        web = self.web({("POST", "/"): answer})
        bar = make("samsung-soundbar", {"host": "127.0.0.1", "port": web.port, "scheme": "http"})
        await self.check(bar, state)
        state["tokens"] += 1  # another app asked for the key, so Muter's is no good
        self.assertEqual(await bar.get_volume(), 100)
        self.assertEqual(state["tokens"], 3)

    async def test_unknown_state_does_not_trigger_a_keypress(self):
        bar = make("samsung-soundbar", {"host": "localhost"})
        bar.call = AsyncMock(side_effect=[NotImplementedError(), {}, {"mute": "false"}])
        with self.assertRaises(OSError):
            await bar.set_mute(True)
        self.assertEqual(bar.call.await_count, 2)
        self.assertFalse(await bar.get_mute())
