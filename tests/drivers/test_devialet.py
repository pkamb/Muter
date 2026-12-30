"""Tests for Devialet speakers."""
import json

from tests.pretend import BarTests, make


class DevialetTests(BarTests):
    async def test_devialet(self):
        state = {"volume": 20, "muted": False}
        base = "/ipcontrol/v1"

        def set_volume(body):
            state["volume"] = json.loads(body)["volume"]
            return 200, "{}"

        def mute(on):
            def answer(_):
                state["muted"] = on
                return 200, "{}"
            return answer
        def night(body):
            state["night"] = json.loads(body)["nightMode"]
            return 200, "{}"
        settings = f"{base}/systems/current/settings/audio/nightMode"
        web = self.web({
            ("GET", settings): lambda _: (200, json.dumps({"nightMode": state["night"]})), ("POST", settings): night,
            ("GET", f"{base}/groups/current/sources/current"):
                lambda _: (200, json.dumps({"muteState": "muted" if state["muted"] else "unmuted"})),
            ("GET", f"{base}/systems/current/sources/current/soundControl/volume"):
                lambda _: (200, json.dumps({"volume": state["volume"]})),
            ("POST", f"{base}/systems/current/sources/current/soundControl/volume"): set_volume,
            ("POST", f"{base}/groups/current/sources/current/playback/mute"): mute(True),
            ("POST", f"{base}/groups/current/sources/current/playback/unmute"): mute(False)})
        bar = make("devialet", {"host": f"127.0.0.1:{web.port}"})
        await self.check(bar, state)
        for on in (True, False):
            await bar.set_soften("night", on)
            self.assertIs(await bar.get_soften("night"), on)
