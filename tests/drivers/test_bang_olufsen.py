"""Tests for Bang & Olufsen speakers."""
import json

from tests.pretend import BarTests, make


class BangOlufsenTests(BarTests):
    async def test_bang_olufsen(self):
        state = {"volume": 20, "muted": False}

        def volume(_):
            return 200, json.dumps({"level": {"level": state["volume"]}, "muted": {"muted": state["muted"]}})

        def level(body):
            state["volume"] = json.loads(body)["level"]
            return 201, ""  # as Bang & Olufsen's mozart-api.yaml says

        def mute(body):
            state["muted"] = json.loads(body)["muted"]
            return 201, ""
        web = self.web({("GET", "/api/v1/sound/volume"): volume, ("PUT", "/api/v1/sound/volume/level"): level,
                        ("PUT", "/api/v1/sound/volume/mute"): mute})
        await self.check(make("bang-olufsen", {"host": f"127.0.0.1:{web.port}"}), state)
