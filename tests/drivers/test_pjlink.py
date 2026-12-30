"""Tests for projectors."""
import asyncio
import hashlib
import unittest

from tests.pretend import make
from parts import KEEP
from screen import ScreenEffect
from tv import TV
from sound import Wanted


class PJLinkTests(unittest.IsolatedAsyncioTestCase):
    async def projector(self, password=""):
        state = {"AVMT": "30", "POWR": "1", "INPT": "31", "random": "498e4a67"}
        heard = []

        async def serve(reader, writer):
            writer.write(f"PJLINK {'1 ' + state['random'] if password else '0'}\r".encode())
            line = (await reader.readuntil(b"\r")).decode().strip()
            heard.append(line)
            if password:
                digest = hashlib.md5((state["random"] + password).encode()).hexdigest()
                if not line.startswith(digest):
                    writer.write(b"PJLINK ERRA\r")
                    writer.close()
                    return
                line = line[32:]
            command, value = line[2:6], line[7:]
            if value == "?":
                answer = state[command]
            else:
                if command == "AVMT":
                    audio = state["AVMT"] in ("21", "31") if value[0] == "1" else value[1] == "1"
                    video = state["AVMT"] in ("11", "31") if value[0] == "2" else value[1] == "1"
                    state["AVMT"] = {(False, False): "30", (True, False): "21", (False, True): "11",
                                     (True, True): "31"}[(audio, video)]
                else:
                    state[command] = value
                answer = "OK"
            writer.write(f"{line[:6]}={answer}\r".encode())
            writer.close()
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        port = server.sockets[0].getsockname()[1]
        return make("pjlink", {"host": "127.0.0.1", "port": port, "password": password}), state, heard

    async def test_mutes_the_sound_and_blacks_out_the_picture(self):
        projector, state, heard = await self.projector()
        await projector.probe()
        await projector.set_blank(True)
        await projector.set_mute(True)
        self.assertEqual(state["AVMT"], "31")
        self.assertTrue(await projector.get_mute())
        await projector.set_mute(False)
        self.assertTrue(await projector.get_blank())
        self.assertFalse(await projector.get_mute())
        self.assertEqual(await projector.get_input(), "hdmi1")
        self.assertIn("%1AVMT 11", heard)
        self.assertEqual(TV(projector, Wanted(sound=KEEP), ScreenEffect("blank")).screen.how, "blank")

    async def test_signs_in_with_the_password(self):
        projector, state, heard = await self.projector("secret")
        await projector.set_blank(True)
        self.assertEqual(state["AVMT"], "11")
        wrong = make("pjlink", {"host": "127.0.0.1", "port": projector.port, "password": "wrong"})
        with self.assertRaises(OSError):
            await wrong.set_blank(False)
