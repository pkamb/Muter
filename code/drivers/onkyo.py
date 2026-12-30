"""Onkyo, Integra, and Pioneer receivers, over the network. Set host to the receiver's address, and turn on Network
Standby in its settings, so that it answers in standby.

program_inputs takes the receiver's input codes: ["01", "12"] is CBL/SAT and TV.
"""
import asyncio
import struct

from parts import PUSH, Abilities, Event, Sound, Uncertain
from drivers import net
from drivers.net import NetworkTV, playing


ISCP = struct.Struct("!4sIIB3s")


def iscp(message):
    """An eISCP packet: the header, then !1 (the receiver), the command, and its value."""
    data = f"!1{message}\r\n".encode()
    return ISCP.pack(b"ISCP", ISCP.size, len(data), 1, b"\x00\x00\x00") + data


class Onkyo(NetworkTV):
    """The volume is in the receiver's own steps: 0 to 80 on most, or up to 100 or 200 (half steps)."""
    kind = "onkyo"
    about = "Onkyo, Integra, and Pioneer receivers (eISCP)"
    role = "audio"
    brands = ("onkyo", "integra", "pioneer")
    match = (r"^(tx-(nr|rz|l)|dtr-|drx-|dhc-|ht-r)\d", r"^vsx-?(lx)?\d{3,4}$", r"^sc-?lx\d{3}")
    label = "the receiver"
    port = 60128

    def __init__(self, top=80, program_inputs=(), **options):
        super().__init__(**options)
        self.top = int(top)
        self.reader = self.writer = self.listening = None
        self.waiting = {}  # command -> the future that gets its answer
        self.state = {}
        self.lock = asyncio.Lock()
        self.abilities = Abilities(
            sound=Sound(mute="set", levels=range(0, self.top + 1), steps=True, reads_mute=PUSH, reads_volume=PUSH))
        self.program_inputs = net.program_inputs(program_inputs)  # input codes, such as "01" for CBL/SAT and "12" for TV
        if self.program_inputs:
            self.abilities = playing(self.abilities)

    async def plays_sound(self):
        if not self.program_inputs:
            return None
        return await self.get_input() in self.program_inputs

    async def get_input(self):
        if await self.request("PWR", "QSTN") != "01":
            return ""
        return (await self.request("SLI", "QSTN")).lower()

    async def connect(self):
        if self.writer:
            return
        try:
            self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 3)
        except (OSError, asyncio.TimeoutError) as error:
            raise OSError(f"can't reach {self.name} on port {self.port}: is network standby on? "
                          f"({str(error) or 'no answer'})") from error
        self.listening = asyncio.ensure_future(self.listen(self.reader))

    async def listen(self, reader):
        try:
            while True:
                header = ISCP.unpack(await reader.readexactly(ISCP.size))
                await reader.readexactly(header[1] - ISCP.size)
                text = (await reader.readexactly(header[2])).decode("ascii", "replace")
                text = text.rstrip("\x1a\r\n")
                if text.startswith("!1") and len(text) >= 5:
                    self.heard(text[2:5], text[5:])
        except (OSError, asyncio.IncompleteReadError, struct.error):
            pass
        finally:
            if self.reader is reader:
                if self.writer:
                    self.writer.close()
                self.reader = self.writer = None
            for future in self.waiting.values():
                if not future.done():
                    future.set_exception(ConnectionResetError("the receiver closed the connection"))

    def heard(self, command, value):
        future = self.waiting.get(command)
        if future and not future.done():
            future.set_result(value)
        before = self.state.get(command)
        self.state[command] = value
        if before is None or before == value or value == "N/A":
            return
        if command == "AMT":
            self.tell(Event("mute", value == "01"))
        elif command == "MVL":
            self.tell(Event("volume", int(value, 16)))

    async def request(self, command, value):
        """Sends a command, and returns the receiver's answer to it."""
        async with self.lock:
            await self.connect()
            future = asyncio.get_running_loop().create_future()
            self.waiting[command] = future
            try:
                self.writer.write(iscp(command + value))
                await self.writer.drain()
                answer = await asyncio.wait_for(future, 3)
            except (OSError, asyncio.TimeoutError) as error:
                await self.close()
                if value == "QSTN":
                    raise OSError(f"{self.name} didn't answer {command}") from error
                raise Uncertain(f"{self.name} didn't answer {command}{value}") from error
            finally:
                self.waiting.pop(command, None)
        if answer == "N/A":
            raise OSError(f"{self.name} can't do {command} now: is it on?")
        return answer

    async def probe(self):
        await self.request("MVL", "QSTN")
        return self.abilities

    async def run(self):
        while True:
            try:
                await self.connect()
                await self.request("AMT", "QSTN")
                await self.request("MVL", "QSTN")
                await asyncio.wait({self.listening})
            except OSError:
                pass
            await asyncio.sleep(5)

    async def close(self):
        if self.listening and self.listening is not asyncio.current_task():
            self.listening.cancel()
        if self.writer:
            self.writer.close()
        self.reader = self.writer = None

    async def set_mute(self, on):
        await self.request("AMT", "01" if on else "00")

    async def get_mute(self):
        return await self.request("AMT", "QSTN") == "01"

    async def set_volume(self, level, quiet=False):
        await self.request("MVL", f"{max(0, min(self.top, int(level))):02X}")

    async def get_volume(self):
        return int(await self.request("MVL", "QSTN"), 16)

    async def step_volume(self, steps, quiet=False):
        now = await self.get_volume()
        target = max(0, min(self.top, now + steps))
        await self.set_volume(target)
        return target - now
