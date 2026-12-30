"""Tests for Vizio TVs and soundbars."""
import sys
from enum import StrEnum
from types import SimpleNamespace
from unittest.mock import patch

from tests.pretend import Keyed, library, make
from parts import Program


class DeviceType(StrEnum):
    TV = "tv"
    SOUNDBAR = "soundbar"


def pretend_vizaio(calls, answers):
    """The parts of the library that Muter uses. Like the real one, it takes only a DeviceType, and gets a list of apps
    from the internet unless it's given one."""
    class Vizio:
        def __init__(self, host, *, device_type=None, auth_token=None, apps=None, availability=None):
            self.device_type = DeviceType(device_type.value)
            self.lists = apps, availability
            calls.append(("made", host, device_type, auth_token))

        def __getattr__(self, name):
            async def call(*arguments):
                if name == "get_current_app" and None in self.lists:
                    raise AssertionError("asked Vizio's website for its apps")
                calls.append((name, *arguments))
                return answers.get(name)
            return call

    return {"vizaio": library("vizaio", Vizio=Vizio, DeviceType=DeviceType),
            "vizaio.apps": library("vizaio.apps", BUNDLED_APPS=["apps"], BUNDLED_AVAILABILITY=["where"])}


def port(cname, name, current=False):
    return SimpleNamespace(cname=cname, name=name, meta_name="Game Box", is_current=current)


class VizioTests(Keyed):
    async def test_vizio_blanks_and_wakes_with_its_key(self):
        calls = []
        modules = pretend_vizaio(calls, {"get_power_state": True, "get_max_volume": 60, "get_inputs": []})
        with patch.dict(sys.modules, modules), patch("plugins.missing", return_value=[]):
            tv = make("vizio", {"host": "10.0.0.9:7345", "key": "token"})
            self.assertEqual((await tv.probe()).sound.levels, range(0, 61))
            await tv.set_mute(True)
            await tv.set_blank(True)
            await tv.set_blank(False)
        self.assertEqual(calls[0], ("made", "10.0.0.9:7345", "tv", "token"))
        self.assertEqual(calls[-3:], [("mute",), ("blank_screen",), ("send_key", "BACK")])

    async def test_knows_its_inputs_by_id_and_which_app_is_open(self):
        answers = {"get_max_volume": 100, "get_current_input": "HDMI-1", "get_current_app": "Netflix",
                   "get_inputs": [port("cast", "CAST"), port("hdmi1", "HDMI-1", True), port("tuner", "TV")]}
        calls = []
        with patch.dict(sys.modules, pretend_vizaio(calls, answers)), patch("plugins.missing", return_value=[]):
            tv = make("vizio", {"host": "10.0.0.9:7345", "key": "token"})
            self.assertEqual((await tv.probe()).screen["inputs"], {"hdmi1", "antenna"})
            self.assertEqual(await tv.get_input(), "hdmi1")
            self.assertEqual(await tv.get_program(), Program())
            await tv.set_input("antenna")
            self.assertEqual(calls[-1], ("set_input", "tuner"))
            answers |= {"get_current_input": "SMARTCAST", "get_inputs": [port("cast", "CAST", True)]}
            self.assertEqual(await tv.get_input(), "")
            self.assertEqual(await tv.get_program(), Program(app="Netflix"))
            answers["get_current_app"] = "_UNKNOWN_APP"
            self.assertEqual(await tv.get_program(), Program())

    async def test_a_soundbar(self):
        calls = []
        modules = pretend_vizaio(calls, {"get_max_volume": 31, "get_volume": 12, "get_inputs": [], "is_muted": True})
        with patch.dict(sys.modules, modules), patch("plugins.missing", return_value=[]):
            bar = make("vizio", {"host": "10.0.0.9:9000", "device": "soundbar"})
            self.assertEqual((await bar.probe()).sound.levels, range(0, 32))
            self.assertTrue(await bar.get_mute())
        self.assertEqual(calls[0], ("made", "10.0.0.9:9000", "soundbar", None))

    async def test_vizio_needs_pairing(self):
        with patch("plugins.missing", return_value=[]):
            with self.assertRaisesRegex(OSError, "pair"):
                await make("vizio", {"host": "10.0.0.9"}).probe()
