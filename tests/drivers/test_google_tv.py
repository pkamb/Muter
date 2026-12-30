"""Tests for Google TVs."""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import patch

from tests.pretend import Keyed, library, make
from parts import MUTE, Event, Program, Unsupported
from tv import TV
from sound import Wanted


class GoogleTVTests(Keyed):
    async def test_google_tv_reads_volume_it_was_told(self):
        pressed = []

        class Remote:
            def __init__(self, name, cert, key, host):
                self.volume_info, self.callbacks = {"level": 10, "max": 50, "muted": False}, []

            async def async_generate_cert_if_missing(self):
                return False

            async def async_connect(self):
                pass

            def add_volume_info_updated_callback(self, callback):
                self.callbacks.append(callback)

            def add_is_on_updated_callback(self, callback):
                pass

            def add_is_available_updated_callback(self, callback):
                self.available_callback = callback

            current_app = "com.google.android.tvlauncher"

            def add_current_app_updated_callback(self, callback):
                self.app_callback = callback

            def keep_reconnecting(self):
                pass

            def send_key_command(self, key):
                pressed.append(key)

            def disconnect(self):
                pass

        with patch.dict(sys.modules, {"androidtvremote2": library("androidtvremote2", AndroidTVRemote=Remote)}), \
                patch("plugins.missing", return_value=[]):
            tv = make("google-tv", {"host": "10.0.0.10"})
            self.assertEqual(TV(tv, Wanted(sound=MUTE)).sound[1], "toggle")
            with self.assertRaises(Unsupported):
                TV(tv, Wanted(sound="lower"))
            heard = []
            tv.tell = heard.append
            self.assertEqual(await tv.get_volume(), 20)  # 10 of 50
            await tv.toggle_mute()
            tv.remote.callbacks[0]({"level": 10, "max": 50, "muted": True})
            self.assertTrue(await tv.get_mute())
            tv.remote.app_callback("com.example.sports")
            tv.remote.available_callback(False)
            with self.assertRaises(OSError):  # it may have changed since the TV went away
                await tv.get_mute()
            await tv.close()
        self.assertEqual(pressed, ["KEYCODE_VOLUME_MUTE"])
        self.assertEqual(heard, [Event("program", Program(app="nothing")), Event("mute", True),
                                 Event("program", Program(app="com.example.sports")), Event("lost")])


class PretendCast:
    """A Cast device, as pychromecast shows it. The library calls its listeners from a thread of its own."""

    def __init__(self, control="attenuation"):
        self.status = SimpleNamespace(volume_muted=False, volume_level=0.2, volume_control_type=control)
        self.listeners, self.connections = [], []

    def wait(self, timeout=None):
        pass

    def disconnect(self, timeout=None):
        self.gone = True

    def register_status_listener(self, listener):
        self.listeners.append(listener)

    def register_connection_listener(self, listener):
        self.connections.append(listener)

    def change(self, **values):
        self.status = SimpleNamespace(**{**vars(self.status), **values})
        for listener in self.listeners:
            listener.new_cast_status(self.status)

    def set_volume_muted(self, muted, timeout=10):
        self.change(volume_muted=muted)

    def set_volume(self, volume, timeout=10):
        self.change(volume_level=volume)


class CastTests(Keyed):
    def cast(self, device, kind="cast", **settings):
        """Muter's driver for a pretend Cast device. This library has no way to search, so a search would fail."""
        self.asked = []

        def get_chromecast_from_host(host, tries=None, retry_wait=None, timeout=None):
            self.asked.append(host[:2])
            return device
        self.enterContext(patch.dict(sys.modules, {
            "pychromecast": library("pychromecast", get_chromecast_from_host=get_chromecast_from_host)}))
        self.enterContext(patch("plugins.missing", return_value=[]))
        return make(kind, {"host": "10.0.0.11", **settings})

    async def test_mutes_a_speaker_and_hears_the_viewer(self):
        device = PretendCast()
        speaker = self.cast(device)
        heard = []
        speaker.tell = heard.append
        await speaker.probe()
        await speaker.set_mute(True)
        await asyncio.sleep(0)
        self.assertTrue(await speaker.get_mute())
        await asyncio.to_thread(device.change, volume_muted=False)
        await asyncio.sleep(0)
        self.assertEqual(await speaker.step_volume(-5), -5)
        await asyncio.sleep(0)
        self.assertEqual(await speaker.get_volume(), 15)
        self.assertEqual(heard, [Event("mute", True), Event("mute", False), Event("volume", 15)])
        self.assertEqual(self.asked, [("10.0.0.11", 8009)])
        await speaker.close()
        self.assertTrue(device.gone)

    async def test_what_it_said_doesnt_count_once_the_connection_drops(self):
        device = PretendCast()
        speaker = self.cast(device, port=32187)  # a group's
        await speaker.probe()
        device.connections[0].new_connection_status(SimpleNamespace(status="LOST"))
        await asyncio.sleep(0)
        with self.assertRaises(OSError):
            await speaker.get_mute()
        self.assertEqual(self.asked, [("10.0.0.11", 32187)])

    async def test_a_fixed_volume_cant_be_changed(self):
        self.assertFalse((await self.cast(PretendCast("fixed")).probe()).sound.mute)

    async def test_google_tv_mutes_through_cast_at_its_own_address(self):
        device = PretendCast()
        tv = self.cast(device, "google-tv", cast=True)
        self.assertIn("PyChromecast", tv.requires)
        self.assertEqual(TV(tv, Wanted(sound="lower")).sound[1], "to")
        await tv.set_mute(True)
        self.assertTrue(device.status.volume_muted)
        self.assertEqual(self.asked, [("10.0.0.11", 8009)])
