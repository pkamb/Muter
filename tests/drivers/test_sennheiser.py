"""Tests for Sennheiser's soundbars."""
import json
import urllib.parse

from tests.pretend import BarTests, make


class AmbeoTests(BarTests):
    async def test_ambeo(self):
        state = {"volume": 20, "muted": False}

        def get(query):
            path = dict(urllib.parse.parse_qsl(query))["path"]
            if path == "player:volume":
                return 200, json.dumps([{"type": "i32_", "i32_": state["volume"]}])
            return 200, json.dumps([{"type": "bool_", "bool_": state["muted"]}])

        def put(query):
            values = dict(urllib.parse.parse_qsl(query))
            value = json.loads(values["value"])
            if values["path"] == "player:volume":
                state["volume"] = value["i32_"]
            else:
                state["muted"] = value["bool_"]
            return 200, "true"
        web = self.web({("GET", "/api/getData"): get, ("GET", "/api/setData"): put})
        await self.check(make("ambeo", {"host": f"127.0.0.1:{web.port}"}), state)
