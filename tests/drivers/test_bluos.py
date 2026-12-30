"""Tests for BluOS players."""
import urllib.parse
from unittest.mock import AsyncMock

from tests.pretend import BarTests, make


class BluOSTests(BarTests):
    async def test_bluos(self):
        state = {"volume": 20, "muted": False}

        def volume(query):
            values = dict(urllib.parse.parse_qsl(query))
            if "mute" in values:
                state["muted"] = values["mute"] == "1"
            if "level" in values:
                state["volume"] = int(values["level"])
            return 200, f'<volume db="-30" mute="{int(state["muted"])}" etag="1">{state["volume"]}</volume>'
        web = self.web({("GET", "/Volume"): volume})
        await self.check(make("bluos", {"host": "127.0.0.1", "port": web.port}), state)

    async def test_an_unknown_state_is_an_error(self):
        bar = make("bluos", {"host": "localhost"})
        bar.get = AsyncMock(return_value=b"<volume>20</volume>")
        with self.assertRaises(OSError):
            await bar.get_mute()
