"""Tests for Cambridge Audio."""
import sys
from types import SimpleNamespace
from unittest.mock import patch

from tests.pretend import BarTests, library, make


class CambridgeTests(BarTests):
    def device(self, state):
        class StreamMagicClient:
            def __init__(self, host):
                self.connected = False

            async def connect(self):
                self.connected = True

            async def disconnect(self):
                self.connected = False

            def is_connected(self):
                return self.connected

            async def get_state(self):
                return SimpleNamespace(volume_percent=state["volume"], mute=state["muted"])

            async def set_mute(self, mute):
                state["muted"] = mute

            async def set_volume(self, volume):
                state["volume"] = volume

        self.enterContext(patch.dict(sys.modules, {
            "aiostreammagic": library("aiostreammagic", StreamMagicClient=StreamMagicClient)}))
        self.enterContext(patch("plugins.missing", return_value=[]))
        return make("cambridge", {"host": "10.0.0.12"})

    async def test_cambridge(self):
        state = {"volume": 20, "muted": False}
        await self.check(self.device(state), state)

    async def test_a_streamer_that_leaves_the_volume_to_an_amplifier(self):
        with self.assertRaisesRegex(OSError, "Pre-Amp"):
            await self.device({"volume": None, "muted": False}).probe()
