"""Tests for KEF speakers."""
import json
import urllib.parse
from unittest.mock import AsyncMock

from tests.pretend import BarTests, make


class KefTests(BarTests):
    async def test_kef_wireless_ii(self):
        state = {"volume": 20, "muted": False}

        paths = {"settings:/mediaPlayer/mute": ("muted", "bool_"), "player:volume": ("volume", "i32_")}

        def get(query):
            args = dict(urllib.parse.parse_qsl(query))
            self.assertEqual(args["roles"], "value")
            key, kind = paths[args["path"]]
            return 200, json.dumps([{"type": kind, kind: state[key]}])

        def put(body):
            change = json.loads(body)
            key, kind = paths[change["path"]]
            self.assertEqual((change["role"], change["value"]["type"]), ("value", kind))
            self.assertIs(type(change["value"][kind]), type(state[key]))
            state[key] = change["value"][kind]
            return 200, "true"

        web = self.web({("GET", "/api/getData"): get, ("POST", "/api/setData"): put})
        speaker = make("kef", {"host": f"127.0.0.1:{web.port}"})
        await self.check(speaker, state)
        speaker.get = AsyncMock(side_effect=[b'[]', b'[{"error":1}]'])
        for _ in range(2):
            with self.assertRaises(OSError):
                await speaker.get_mute()
        speaker.put = AsyncMock(return_value=b"false")
        with self.assertRaises(OSError):
            await speaker.set_mute(True)
