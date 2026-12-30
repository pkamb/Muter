"""Tests for Philips TVs."""
import json
import sys
import unittest
from unittest.mock import patch

from tests.pretend import PretendWeb, library, make


class PhilipsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.audio = {"muted": True, "current": 20, "min": 0, "max": 60}

        def volume(body):
            self.audio.update(json.loads(body))
            return 200, ""
        self.web = PretendWeb({("GET", "/1/audio/volume"): lambda _: (200, json.dumps(self.audio)),
                               ("POST", "/1/audio/volume"): volume, ("POST", "/1/sources/current"): (200, "")})
        self.tv = make("philips", {"host": "127.0.0.1", "port": self.web.port})

    async def asyncTearDown(self):
        self.web.close()

    async def test_changing_the_volume_keeps_it_muted(self):
        await self.tv.set_volume(10)
        self.assertEqual(json.loads(self.web.heard[-1][2]), {"muted": True, "current": 10})

    async def test_mutes_alone(self):
        await self.tv.set_mute(False)
        self.assertEqual(json.loads(self.web.heard[-1][2]), {"muted": False})
        self.assertFalse(await self.tv.get_mute())

    async def test_learns_its_range(self):
        self.audio["max"] = 100
        self.assertEqual((await self.tv.probe()).sound.levels, range(0, 101))

    async def test_switches_source(self):
        await self.tv.set_input("hdmi2")
        self.assertEqual(json.loads(self.web.heard[-1][2]), {"id": "hdmi2"})

    async def test_an_android_tv_reports_its_screen_but_not_its_input(self):
        class PhilipsTV:
            screenstate = None

            def __init__(self, host, api_version, secured_transport, username, password):
                pass

            async def setScreenState(self, state):
                self.wanted = state
                return True

            async def getScreenState(self):
                self.screenstate = self.wanted
                return {"screenstate": self.wanted}

        with patch.dict(sys.modules, {"haphilipsjs": library("haphilipsjs", PhilipsTV=PhilipsTV)}), \
                patch("plugins.missing", return_value=[]):
            tv = make("philips", {"host": "10.0.0.9", "api": 6, "key": {"username": "muter", "password": "secret"}})
            for on in (True, False):
                await tv.set_blank(on)
                self.assertEqual(await tv.get_blank(), on)
            with self.assertRaises(NotImplementedError):
                await tv.get_input()
