"""Tests for Sonos speakers."""
import sys
import unittest
from unittest.mock import patch

from tests.pretend import library, make


class SonosTests(unittest.IsolatedAsyncioTestCase):
    async def test_sonos(self):
        class SoCo:
            def __init__(self, host):
                self.volume, self.mute, self.is_soundbar, self.night_mode = 30, False, True, False

            def set_relative_volume(self, steps):
                self.volume = max(0, min(100, self.volume + steps))
                return self.volume

        with patch.dict(sys.modules, {"soco": library("soco", SoCo=SoCo)}), patch("plugins.missing", return_value=[]):
            tv = make("sonos", {"host": "10.0.0.11"})
            self.assertEqual((await tv.probe()).sound.soften, ("night", "speech"))
            await tv.set_mute(True)
            self.assertTrue(await tv.get_mute())
            self.assertEqual(await tv.step_volume(-40), -30)
            await tv.set_soften("night", True)
            self.assertTrue(tv.speaker.night_mode)
            self.assertTrue(await tv.get_soften("night"))
