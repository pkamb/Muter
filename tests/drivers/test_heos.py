"""Tests for HEOS speakers."""
import json
import urllib.parse
from unittest.mock import AsyncMock

from tests.pretend import PretendSocket, BarTests, make


class HeosTests(BarTests):
    async def test_heos(self):
        state = {"volume": 20, "muted": False}

        def answer(line):
            text = line.decode().strip()
            command, _, query = text.removeprefix("heos://").partition("?")
            values = dict(urllib.parse.parse_qsl(query))
            reply = {"heos": {"command": command, "result": "success", "message": query}}
            if command == "player/get_players":
                reply["payload"] = [{"name": "Kitchen", "pid": 7, "ip": "10.0.0.9"},
                                    {"name": "Bar", "pid": 42, "ip": "127.0.0.1"}]
            elif command == "player/set_mute":
                state["muted"] = values["state"] == "on"
            elif command == "player/get_mute":
                reply["heos"]["message"] = f"pid={values['pid']}&state={'on' if state['muted'] else 'off'}"
            elif command == "player/set_volume":
                state["volume"] = int(values["level"])
            elif command == "player/get_volume":
                reply["heos"]["message"] = f"pid={values['pid']}&level={state['volume']}"
            under_way = {"heos": {"command": command, "result": "success", "message": "command under process"}}
            return [json.dumps(under_way).encode() + b"\r\n", json.dumps(reply).encode() + b"\r\n"]
        server = PretendSocket(answer)
        await server.start()
        self.addAsyncCleanup(server.close)
        bar = make("heos", {"host": "127.0.0.1", "port": server.port})
        self.addAsyncCleanup(bar.close)
        await self.check(bar, state)
        self.assertEqual(bar.pid, 42)  # the player at its own address
        self.assertIn(b"heos://player/set_mute?pid=42&state=on\r\n", server.heard)

    async def test_heos_never_picks_another_room(self):
        bar = make("heos", {"host": "living-room.local"})
        bar.command = AsyncMock(return_value=({"payload": [{"ip": "192.0.2.2", "pid": 7}]}, {}))
        with self.assertRaisesRegex(OSError, "pid"):
            await bar.set_mute(True)
        bar.command.assert_awaited_once_with("player/get_players")
