"""Tests for Sony's TVs and soundbars."""
import asyncio
import json
import unittest
from unittest.mock import patch

from tests.pretend import PretendSocket, BarTests, make
from parts import Event


class SonyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = {"AMUT": "0" * 16, "VOLU": "0" * 14 + "25", "INPT": "0000000100000001"}

        def answer(line):
            line = line.decode().strip()
            kind, command, value = line[2], line[3:7], line[7:23]
            if kind == "C":
                if command == "INPT" and value == "0000000900000009":
                    return [f"*SA{command}{'F' * 16}\n".encode()]
                self.state[command] = value
                return [f"*SA{command}{'0' * 16}\n".encode()]
            return [f"*SA{command}{self.state.get(command, 'F' * 16)}\n".encode()]
        self.sony = PretendSocket(answer)
        await self.sony.start()
        self.tv = make("sony", {"host": "127.0.0.1", "port": self.sony.port})
        self.heard = []
        self.tv.tell = self.heard.append

    async def asyncTearDown(self):
        await self.tv.close()
        await self.sony.close()

    async def test_ignores_the_last_input_in_standby(self):
        self.tv.only_input = "hdmi1"
        self.state["POWR"] = "0" * 15 + "1"
        self.assertEqual(await self.tv.get_input(), "hdmi1")
        self.state["POWR"] = "0" * 16
        self.assertEqual(await self.tv.get_input(), "")

    async def test_sends_padded_commands(self):
        await self.tv.set_mute(True)
        await self.tv.set_volume(7)
        self.assertEqual(self.sony.heard, [b"*SCAMUT0000000000000001\n", b"*SCVOLU0000000000000007\n"])
        self.assertTrue(await self.tv.get_mute())
        self.assertEqual(self.sony.heard[-1], b"*SEAMUT################\n")

    async def test_steps_within_range(self):
        self.assertEqual(await self.tv.step_volume(-30), -25)
        self.assertEqual(await self.tv.get_volume(), 0)

    async def test_refusal_is_an_error(self):
        from drivers import sony
        with patch.dict(sony.INPUTS, {"odd": "0000000900000009"}):
            with self.assertRaisesRegex(OSError, "refused"):
                await self.tv.set_input("odd")

    async def test_hears_the_viewer_unmute(self):
        await self.tv.get_mute()
        await self.sony.say(b"*SNAMUT0000000000000000\n")
        await self.sony.say(b"*SNVOLU0000000000000031\n")
        for _ in range(50):
            if len(self.heard) == 2:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(self.heard, [Event("mute", False), Event("volume", 31)])

    async def test_quiet_volume_needs_a_key(self):
        self.assertEqual(self.tv.abilities.sound.quiet, "")
        self.assertEqual(make("sony", {"host": "127.0.0.1", "psk": "1234"}).abilities.sound.quiet, "flag")

    async def test_dims_with_power_saving_given_a_key(self):
        self.state["POWR"] = "0" * 15 + "1"
        self.assertEqual((await self.tv.probe()).screen["dim"], ())
        saving, sent = {"mode": "off"}, []

        async def http(method, url, body, headers):
            sent.append((url, body["method"], body["params"], headers))
            if body["method"] == "setPowerSavingMode":
                saving.update(body["params"][0])
                return 200, b'{"result": [], "id": 1}'
            return 200, json.dumps({"result": [saving], "id": 1} if saving else {"error": [12, "no such method"]})
        self.tv.psk = "1234"
        with patch("drivers.sony.http", http):
            self.assertEqual((await self.tv.probe()).screen["dim"], ("low", "high"))
            self.assertIsNone(await self.tv.get_dim())
            await self.tv.set_dim("high")
            self.assertEqual(sent[-1], ("http://127.0.0.1/sony/system", "setPowerSavingMode", [{"mode": "high"}],
                                        {"X-Auth-PSK": "1234"}))
            self.assertEqual(await self.tv.get_dim(), "high")
            await self.tv.set_dim(None)
            self.assertEqual(saving, {"mode": "off"})
            saving["mode"] = "pictureOff"
            self.assertEqual(await self.tv.get_dim(), "blank")
            saving.clear()  # a model without it
            self.assertEqual((await self.tv.probe()).screen["dim"], ())


class SoundbarTests(BarTests):
    async def test_sony_audio(self):
        state = {"volume": 20, "muted": False, "night": "off"}

        def answer(body):
            request = json.loads(body)
            params = request["params"][0]
            result = []
            if request["method"] == "getVolumeInformation":
                result = [[{"output": "", "volume": state["volume"], "mute": "on" if state["muted"] else "off",
                            "minVolume": 0, "maxVolume": 50, "step": 1}]]
            elif request["method"] == "setAudioMute":
                state["muted"] = params["mute"] == "on"
            elif request["method"] == "setAudioVolume":
                state["volume"] = int(params["volume"])
            elif request["method"] == "setSoundSettings":
                state["night"] = params["settings"][0]["value"]
            elif request["method"] == "getSoundSettings":
                result = [[{"target": params["target"], "currentValue": state["night"]}]]
            return 200, json.dumps({"result": result, "id": 1})
        web = self.web({("POST", "/sony/audio"): answer})
        bar = make("sony-audio", {"host": "127.0.0.1", "port": web.port})
        await self.check(bar, state, top=50)
        self.assertEqual(bar.abilities.sound.levels, range(0, 51))
        await bar.set_soften("night", True)
        self.assertEqual(state["night"], "on")
        self.assertTrue(await bar.get_soften("night"))
        await bar.set_soften("night", False)
        self.assertFalse(await bar.get_soften("night"))
