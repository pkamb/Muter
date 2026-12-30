"""Tests for Onkyo receivers."""
import asyncio
import unittest

from tests.pretend import PretendSocket, make
from parts import Event


class OnkyoTests(unittest.IsolatedAsyncioTestCase):
    async def test_mutes_and_hears_the_viewer(self):
        from drivers.onkyo import ISCP, iscp
        self.assertEqual(iscp("AMT01"), b"ISCP\x00\x00\x00\x10\x00\x00\x00\x09\x01\x00\x00\x00!1AMT01\r\n")
        state = {"AMT": "00", "MVL": "28"}

        def answer(packet):
            text = packet[ISCP.size:].decode().strip()
            command, value = text[2:5], text[5:]
            if value != "QSTN":
                state[command] = value
            return [ISCP.pack(b"ISCP", 16, 8, 1, b"\0\0\0") + f"!1{command}{state[command]}\x1a".encode()[:8]]
        receiver = PretendSocket(answer, split=None)
        await receiver.start()
        tv = make("onkyo", {"host": "127.0.0.1", "port": receiver.port})
        heard = []
        tv.tell = heard.append
        try:
            self.assertEqual(await tv.get_volume(), 40)
            await tv.set_mute(True)
            self.assertTrue(await tv.get_mute())
            await receiver.say(ISCP.pack(b"ISCP", 16, 8, 1, b"\0\0\0") + b"!1MVL1E\x1a")
            for _ in range(50):
                if Event("volume", 30) in heard:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(heard, [Event("volume", 30)])  # the receiver's answers to Muter aren't changes by the viewer
        finally:
            await tv.close()
            await receiver.close()

    async def test_says_whether_its_playing_the_tv(self):
        from drivers.onkyo import ISCP
        state = {"PWR": "01", "SLI": "12"}

        def answer(packet):
            text = packet[ISCP.size:].decode().strip()
            return [ISCP.pack(b"ISCP", 16, 8, 1, b"\0\0\0") + f"!1{text[2:5]}{state[text[2:5]]}\x1a".encode()[:8]]
        server = PretendSocket(answer, split=None)
        await server.start()
        self.addAsyncCleanup(server.close)
        receiver = make("onkyo", {"host": "127.0.0.1", "port": server.port, "program_inputs": ["12"]})
        self.addAsyncCleanup(receiver.close)
        self.assertTrue(await receiver.plays_sound())
        self.assertEqual(await receiver.get_input(), "12")
        state["PWR"] = "00"
        self.assertEqual(await receiver.get_input(), "")
        self.assertFalse(await receiver.plays_sound())
