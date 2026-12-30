"""Tests for Yamaha MusicCast receivers."""
import json
import unittest

from tests.pretend import PretendWeb, make


class YamahaTests(unittest.IsolatedAsyncioTestCase):
    async def test_mutes_and_reads_it_back(self):
        web = PretendWeb({
            ("GET", "/YamahaExtendedControl/v1/main/setMute?enable=true"): (200, '{"response_code": 0}'),
            ("GET", "/YamahaExtendedControl/v1/main/getStatus"): (200, '{"response_code": 0, "volume": 60, '
                                                                       '"mute": true}'),
            ("GET", "/YamahaExtendedControl/v1/main/setVolume?volume=99"): (200, '{"response_code": 3}'),
            ("GET", "/YamahaExtendedControl/v1/system/getFeatures"): (200, json.dumps({"zone": [
                {"id": "main", "range_step": [{"id": "volume", "min": 0, "max": 97, "step": 1}]}]}))})
        try:
            tv = make("yamaha", {"host": f"127.0.0.1:{web.port}"})
            self.assertEqual((await tv.probe()).sound.levels, range(0, 98))
            await tv.set_mute(True)
            self.assertTrue(await tv.get_mute())
            with self.assertRaisesRegex(OSError, "code 3"):
                await tv.set_volume(99)
        finally:
            web.close()

    async def test_says_whether_its_playing_the_tv(self):
        web = PretendWeb({("GET", "/YamahaExtendedControl/v1/main/getStatus"): (
            200, '{"response_code": 0, "power": "on", "input": "hdmi2"}')})
        self.addCleanup(web.close)
        receiver = make("yamaha", {"host": f"127.0.0.1:{web.port}"})
        self.assertEqual(await receiver.get_input(), "hdmi2")
        self.assertIsNone(await receiver.plays_sound())
        self.assertTrue(await make("yamaha", {"host": f"127.0.0.1:{web.port}",
                                                  "program_inputs": "HDMI2"}).plays_sound())
        self.assertFalse(await make("yamaha", {"host": f"127.0.0.1:{web.port}",
                                                   "program_inputs": ["tv"]}).plays_sound())
        web.answers["GET", "/YamahaExtendedControl/v1/main/getStatus"] = 200, '{"power": "standby", "input": "hdmi2"}'
        self.assertEqual(await receiver.get_input(), "")
