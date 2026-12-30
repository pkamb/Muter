"""Network connections for tables, against a pretend receiver."""
import asyncio
import unittest

from parts import Uncertain


class NetworkLinkTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_replay_when_receiver_closes_after_a_volume_step(self):
        from drivers.links import NetworkLink
        heard = []

        async def serve(reader, writer):
            while line := await reader.readline():
                heard.append(line)
                if line == b"UP\n":
                    break
                writer.write(b"OK\n")
                await writer.drain()
            writer.close()

        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            link = NetworkLink("127.0.0.1", server.sockets[0].getsockname()[1])
            self.addAsyncCleanup(link.close)
            await link.ask(b"VOL?\n", end=b"\n")
            with self.assertRaises(Uncertain):
                await link.ask(b"UP\n", end=b"\n")
            self.assertEqual(heard, [b"VOL?\n", b"UP\n"])

    async def test_reconnects_when_the_tv_closed_an_idle_connection(self):
        connections = []

        async def serve(reader, writer):
            connections.append(writer)
            await reader.readuntil(b"\r")
            writer.write(b"OK\r")
            await writer.drain()
            if len(connections) == 1:
                writer.close()  # as a TV does with an idle connection

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        from drivers.links import NetworkLink
        link = NetworkLink("127.0.0.1", port, timeout=1)
        self.assertEqual(await link.ask(b"MUTE1   \r", end=b"\r"), b"OK\r")
        await asyncio.sleep(0.05)
        self.assertEqual(await link.ask(b"MUTE2   \r", end=b"\r"), b"OK\r")
        self.assertEqual(len(connections), 2)
        await link.close()
        for writer in connections:
            writer.close()
        server.close()
        await asyncio.wait_for(server.wait_closed(), 2)
