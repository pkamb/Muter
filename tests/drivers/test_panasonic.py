"""Tests for Panasonic TVs, through their UPnP volume service."""
import unittest

from tests.pretend import PretendWeb, make, renderer


class PanasonicTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = {"volume": 30, "muted": False}
        self.web = PretendWeb({("POST", "/dmr/control_0"): renderer(self.state)})
        self.tv = make("panasonic", {"host": "127.0.0.1", "port": self.web.port})

    async def asyncTearDown(self):
        self.web.close()

    async def test_mutes_and_reads_it_back(self):
        await self.tv.set_mute(True)
        self.assertTrue(await self.tv.get_mute())
        method, path, body, headers = self.web.heard[0]
        self.assertEqual(headers["SOAPAction"], '"urn:schemas-upnp-org:service:RenderingControl:1#SetMute"')
        self.assertIn("<InstanceID>0</InstanceID><Channel>Master</Channel><DesiredMute>1</DesiredMute>", body)

    async def test_steps_by_setting_the_level(self):
        self.assertEqual(await self.tv.step_volume(-5), -5)
        self.assertEqual(self.state["volume"], 25)
        self.state["volume"] = 98
        self.assertEqual(await self.tv.step_volume(5), 2)

    async def test_a_fault_is_an_error(self):
        with self.assertRaisesRegex(OSError, "Invalid Action"):
            await self.tv.renderer.call("Nonsense")
