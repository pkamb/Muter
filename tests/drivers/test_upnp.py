"""Tests for UPnP volume services."""
import unittest

from tests.pretend import PretendWeb, make, renderer


class UpnpTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_upnp_driver(self):
        state = {"volume": 30, "muted": False}
        web = PretendWeb({("POST", "/ctl"): renderer(state)})
        self.addCleanup(web.close)
        device = make("upnp", {"host": "127.0.0.1", "url": f"http://127.0.0.1:{web.port}/ctl", "top": 60})
        await device.probe()
        await device.set_mute(True)
        self.assertTrue(await device.get_mute())
        state["volume"] = 58
        self.assertEqual(await device.step_volume(5), 2)
        self.assertEqual(device.abilities.sound.levels, range(0, 61))

    async def test_finds_the_volume_service_in_a_description(self):
        from drivers.net import control_url
        web = PretendWeb({("GET", "/dmr.xml"): (200, (
            '<root xmlns="urn:schemas-upnp-org:device-1-0"><device><serviceList><service>'
            '<serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType>'
            '<controlURL>/upnp/control/RenderingControl1</controlURL></service></serviceList></device></root>'))})
        self.addCleanup(web.close)
        url = await control_url(f"http://127.0.0.1:{web.port}/dmr.xml",
                                "urn:schemas-upnp-org:service:RenderingControl:1")
        self.assertEqual(url, f"http://127.0.0.1:{web.port}/upnp/control/RenderingControl1")
