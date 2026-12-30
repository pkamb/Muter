"""Tests for Bose SoundTouch."""
import re
from unittest.mock import AsyncMock

from tests.pretend import BarTests, make
from parts import MUTE, SOFTEN
from tv import TV
from sound import Wanted


class BoseTests(BarTests):
    async def test_bose_soundtouch(self):
        state = {"volume": 20, "muted": False, "mode": ""}

        def volume(body):
            if body:
                state["volume"] = int(re.search(r"<volume>(\d+)</volume>", body).group(1))
                return 200, "<status>/volume</status>"
            return 200, (f'<volume deviceID="X"><targetvolume>{state["volume"]}</targetvolume><actualvolume>'
                         f'{state["volume"]}</actualvolume><muteenabled>{str(state["muted"]).lower()}'
                         '</muteenabled></volume>')

        def key(body):
            if 'state="release"' in body and ">MUTE<" in body:
                state["muted"] = not state["muted"]
            return 200, "<status>/key</status>"

        def dsp(body):
            if body:
                state["mode"] = re.search(r'audiomode="(\w+)"', body).group(1)
            return 200, f'<audiodspcontrols audiomode="{state["mode"]}" />'
        web = self.web({("GET", "/volume"): volume, ("POST", "/volume"): volume, ("POST", "/key"): key,
                        ("GET", "/audiodspcontrols"): dsp, ("POST", "/audiodspcontrols"): dsp})
        bar = make("bose-soundtouch", {"host": "127.0.0.1", "port": web.port})
        self.assertEqual(TV(bar, Wanted(sound=MUTE)).sound[1], "toggle")
        await bar.toggle_mute()
        self.assertTrue(await bar.get_mute())
        await bar.toggle_mute()
        await bar.set_volume(30)
        self.assertEqual(await bar.step_volume(-4), -4)
        await bar.set_soften("night", True)
        self.assertEqual(state["mode"], "AUDIO_MODE_NIGHT")
        await bar.set_soften("night", False)
        self.assertEqual(state["mode"], "AUDIO_MODE_NORMAL")
        state["mode"] = "AUDIO_MODE_DIALOG"
        unit = TV(bar, Wanted(sound=SOFTEN))
        await unit.hide(True)
        self.assertEqual(state["mode"], "AUDIO_MODE_NIGHT")
        await unit.hide(False)
        self.assertEqual(state["mode"], "AUDIO_MODE_DIALOG")

    async def test_an_unknown_state_is_an_error(self):
        bar = make("bose-soundtouch", {"host": "localhost"})
        bar.get = AsyncMock(return_value=b"<actualvolume>20</actualvolume>")
        with self.assertRaises(OSError):
            await bar.get_mute()
