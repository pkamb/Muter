"""Tests for LinkPlay speakers."""
import json

from tests.pretend import BarTests, make


class LinkPlayTests(BarTests):
    async def test_linkplay(self):
        state = {"volume": 20, "muted": False}

        def answer(query):
            command = query.removeprefix("command=")
            if command == "getPlayerStatusEx":
                return 200, json.dumps({"vol": str(state["volume"]), "mute": str(int(state["muted"]))})
            if command.startswith("setPlayerCmd:mute:"):
                state["muted"] = command.endswith("1")
            elif command.startswith("setPlayerCmd:vol:"):
                state["volume"] = int(command.rsplit(":", 1)[1])
            return 200, "OK"
        web = self.web({("GET", "/httpapi.asp"): answer})
        await self.check(make("linkplay", {"host": f"127.0.0.1:{web.port}", "scheme": "http"}), state)
