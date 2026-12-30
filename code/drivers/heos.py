"""Denon and Marantz HEOS soundbars and speakers, over the network. Set host to the speaker's address.

The commands are from assets.denon.com/documentmaster/us/heos_cli_protocolspecification-version.pdf
"""
import asyncio
import urllib.parse

from parts import Uncertain
from drivers.net import mute_state
from drivers.soundbar import Bar


class Heos(Bar):
    """Each command is a line of text, and each answer a line of JSON, over a connection that stays open."""
    kind = "heos"
    label = "the HEOS speaker"
    about = "Denon and Marantz HEOS soundbars and speakers, over the network"
    role = "audio"
    brands = ("heos", "denon", "marantz")
    match = (r"^dht-s\d{3}h", r"^home (\d{3}|sound ?bar)")
    port = 1255

    def __init__(self, pid=None, **options):
        super().__init__(**options)
        self.pid = pid
        self.streams = None
        self.lock = asyncio.Lock()

    async def command(self, path, **arguments):
        async with self.lock:
            try:
                if self.streams is None:
                    self.streams = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 3)
            except (OSError, asyncio.TimeoutError) as error:
                raise OSError(f"can't reach {self.name}: {str(error) or 'no answer'}") from error
            try:
                reader, writer = self.streams
                query = urllib.parse.urlencode(arguments)
                writer.write(f"heos://{path}{'?' + query if query else ''}\r\n".encode())
                await writer.drain()
                while True:
                    line = await asyncio.wait_for(reader.readline(), 5)
                    if not line:
                        raise OSError("closed")
                    answer = self.json(line)
                    heos = answer.get("heos", {})
                    if heos.get("command") == path and "command under process" not in heos.get("message", ""):
                        break
            except (OSError, asyncio.TimeoutError) as error:
                await self.close()
                raise Uncertain(f"{self.name} didn't answer {path}") from error
        if heos.get("result") != "success":
            raise OSError(f"{self.name} refused {path}: {heos.get('message', '')}")
        return answer, dict(urllib.parse.parse_qsl(heos.get("message", "")))

    async def player(self):
        if self.pid is None:
            answer, _ = await self.command("player/get_players")
            players = answer.get("payload", [])
            mine = [p for p in players if p.get("ip") == self.host]
            if not mine and len(players) == 1 and not players[0].get("ip"):
                mine = players
            if len(mine) != 1:
                raise OSError(f"Can't identify {self.name}. Set pid to the HEOS player ID or use its IP address")
            self.pid = mine[0]["pid"]
        return self.pid

    async def set_mute(self, on):
        await self.command("player/set_mute", pid=await self.player(), state="on" if on else "off")

    async def get_mute(self):
        return mute_state((await self.command("player/get_mute", pid=await self.player()))[1].get("state"))

    async def set_volume(self, level, quiet=False):
        await self.command("player/set_volume", pid=await self.player(), level=int(level))

    async def get_volume(self):
        return int((await self.command("player/get_volume", pid=await self.player()))[1]["level"])

    async def close(self):
        if self.streams:
            self.streams[1].close()
            self.streams = None
