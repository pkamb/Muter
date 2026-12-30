"""Tests for Roku TVs."""
import unittest
from unittest.mock import patch

from tests.pretend import PretendWeb, make
from parts import Program, Sound, Uncertain
from tv import TV


class RokuTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.web = PretendWeb({
            ("POST", "/keypress/VolumeMute"): (200, ""), ("POST", "/keypress/VolumeDown"): (200, ""),
            ("GET", "/query/device-info"): (200, "<device-info><is-tv>true</is-tv>"
                                                 "<power-mode>PowerOn</power-mode></device-info>")})
        self.tv = make("roku", {"host": "127.0.0.1", "port": self.web.port})

    async def asyncTearDown(self):
        self.web.close()

    async def test_presses_keys(self):
        await self.tv.toggle_mute()
        self.assertEqual(await self.tv.step_volume(-2), -2)
        self.assertEqual([h[1] for h in self.web.heard], ["/keypress/VolumeMute"] + ["/keypress/VolumeDown"] * 2)

    async def test_reads_the_volume_on_newer_rokus(self):
        with self.assertRaises(OSError):
            await self.tv.probe()
        self.web.answers[("GET", "/query/audio-device")] = (
            200, "<audio-device><global><muted>true</muted><volume>31</volume></global></audio-device>")
        self.assertEqual((await self.tv.probe()).sound.reads_mute, "poll")
        self.assertTrue(await self.tv.get_mute())
        self.assertEqual(await self.tv.get_volume(), 31)

    async def test_a_missing_reply_never_enables_a_blind_toggle(self):
        unit = TV(self.tv)
        self.web.answers[("GET", "/query/audio-device")] = 200, "<muted>false</muted><volume>10</volume>"
        await unit.probe()
        self.web.answers[("GET", "/query/audio-device")] = 500, ""
        await unit.probe()
        self.assertEqual(unit.sound[1], "toggle")
        with self.assertRaises(OSError):
            await unit.hide(True)
        self.assertFalse(any(h[0] == "POST" for h in self.web.heard))
        blind = make("roku", {"host": "127.0.0.1", "port": self.web.port, "blind": True})
        self.assertEqual(TV(blind).sound[1], "blind")

    async def test_a_player_cant_mute(self):
        self.web.answers[("GET", "/query/device-info")] = 200, "<device-info><is-tv>false</is-tv></device-info>"
        self.assertEqual((await self.tv.probe()).sound, Sound())
        self.assertEqual(self.tv.abilities.knows_program, "poll")

    async def test_says_whats_on(self):
        def answer(what, xml):
            self.web.answers[("GET", f"/query/{what}")] = 200, xml
        answer("active-app", '<active-app><app id="12" type="appl" version="4.1">Netflix</app></active-app>')
        self.assertEqual(await self.tv.get_program(), Program(app="Netflix"))
        self.assertEqual(await self.tv.get_input(), "")
        answer("active-app", '<active-app><app id="tvinput.hdmi1" type="tvin">Cable box</app></active-app>')
        self.assertEqual(await self.tv.get_program(), Program())
        self.assertEqual(await self.tv.get_input(), "hdmi1")
        answer("active-app", '<active-app><app id="tvinput.dtv" type="tvin">Antenna TV</app></active-app>')
        answer("tv-active-channel", "<tv-channel><channel><number>14.3</number><name>getTV</name>"
                                    "<program-title>Airwolf</program-title></channel></tv-channel>")
        self.assertEqual(await self.tv.get_program(), Program(title="Airwolf", channel="getTV", app="Antenna TV"))
        self.assertEqual(await self.tv.get_input(), "antenna")
        answer("device-info", "<device-info><power-mode>Ready</power-mode></device-info>")
        self.assertEqual(await self.tv.get_input(), "")
        self.tv.tv = False
        with self.assertRaises(NotImplementedError):
            await self.tv.get_input()

    async def test_says_how_to_allow_it(self):
        self.web.answers[("POST", "/keypress/VolumeMute")] = (403, "")
        with self.assertRaisesRegex(OSError, "Control by mobile apps"):
            await self.tv.toggle_mute()

    async def test_no_answer_is_uncertain(self):
        tv = make("roku", {"host": "192.0.2.1"})  # an address for examples, which never answers
        with patch("drivers.net._request", side_effect=Uncertain("no answer")):
            with self.assertRaises(Uncertain) as caught:
                await tv.step_volume(-3)
        self.assertEqual(caught.exception.steps, -1)
