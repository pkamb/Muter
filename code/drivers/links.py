"""Connections to devices: serial, network, and HDMI-CEC.

A link sends one command and returns the reply. It stays open between commands, since opening can take far longer than a
reply. After a failure it opens again, in case a cable was unplugged or the TV restarted. OSError means that nothing was
sent. Uncertain means that a command was sent and then something failed, so the device may have acted on it.
"""
import asyncio
import re
import shutil
import threading
from contextlib import suppress

from parts import Uncertain


class Link:
    async def ask(self, data, end=b"", size=0, reply=True, timeout=None, length=None):
        """Sends `data`, and returns the reply: up to and including `end`, or `size` bytes, or whatever arrives before
        the timeout. `length` is (at, plus), for a reply that gives its own length: the byte at `at`, plus `plus`.
        With reply=False, it returns b"" at once."""
        raise NotImplementedError

    async def more(self, end=b"", size=0, timeout=None, length=None):
        """Returns another reply without sending anything, for devices that also send lines of their own, or b"" if
        none comes before the timeout."""
        return b""

    async def close(self):
        pass


class SerialLink(Link):
    """A serial port, such as /dev/ttyUSB0, or a pyserial URL for one on the network, such as
    socket://192.168.1.50:4999."""

    def __init__(self, port, baud=9600, bits=8, parity="N", stop=1, timeout=1.0, write_timeout=1.0, flow="none"):
        self.port, self.baud, self.bits, self.parity, self.stop = port, baud, bits, parity, stop
        self.flow = flow  # "none", "rtscts" (hardware), or "xonxoff" (software)
        self.timeout, self.write_timeout = timeout, write_timeout
        self.serial = None
        # Commands run in a thread, so a cancelled one may still be finishing when the next one starts.
        self.lock = threading.Lock()

    def __str__(self):
        return self.port

    def open(self):
        import serial
        options = dict(baudrate=self.baud, bytesize=self.bits, parity=self.parity, stopbits=self.stop,
                       timeout=self.timeout, write_timeout=self.write_timeout, rtscts=self.flow == "rtscts",
                       xonxoff=self.flow == "xonxoff")
        if "://" in self.port:
            return serial.serial_for_url(self.port, **options)
        return serial.Serial(self.port, **options)

    def exchange(self, data, end, size, reply, timeout, length):
        with self.lock:
            try:
                if not self.serial:
                    self.serial = self.open()
                port = self.serial
                port.reset_input_buffer()  # drop a late reply to the last command
                try:
                    if timeout is not None:
                        port.timeout = timeout
                    port.write(data)
                    if not reply:
                        return b""
                    if length:
                        at, plus = length
                        head = port.read(at + 1)
                        return head + port.read(head[at] + plus - len(head)) if len(head) > at else head
                    if size:
                        return port.read(size)
                    if end:
                        return port.read_until(end)
                    return port.read(4096)
                except OSError as error:
                    raise Uncertain(str(error)) from error
                finally:
                    if timeout is not None:
                        port.timeout = self.timeout
            except OSError:
                self.drop()  # it opens again next time
                raise

    def drop(self):
        if self.serial:
            try:
                self.serial.close()
            except OSError:
                pass
            self.serial = None

    async def ask(self, data, end=b"", size=0, reply=True, timeout=None, length=None):
        return await asyncio.to_thread(self.exchange, data, end, size, reply, timeout, length)

    def read_more(self, end, size, timeout):
        with self.lock:
            if not self.serial:
                return b""
            port = self.serial
            try:
                port.timeout = timeout
                return port.read(size) if size else port.read_until(end) if end else port.read(4096)
            except OSError:
                return b""
            finally:
                port.timeout = self.timeout

    async def more(self, end=b"", size=0, timeout=None, length=None):
        return await asyncio.to_thread(self.read_more, end, size, self.timeout if timeout is None else timeout)

    async def close(self):
        await asyncio.to_thread(self.drop)


class NetworkLink(Link):
    """A TCP connection to the device. With `greeting`, the device sends something first. Then the `login` lines are
    sent one at a time, each after the answer to the last."""

    def __init__(self, host, port, timeout=2.0, greeting=False, login=(), end=b"\r"):
        self.host, self.port, self.timeout = host, port, timeout
        self.greeting, self.login, self.end = greeting, list(login), end
        self.reader = self.writer = None
        self.lock = asyncio.Lock()

    def __str__(self):
        return f"{self.host}:{self.port}"

    async def connect(self):
        try:
            self.reader, self.writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), self.timeout)
            if self.greeting:
                await self.read(self.end, 0, self.timeout)
            for line in self.login:
                self.writer.write(line)
                await self.writer.drain()
                await self.read(self.end, 0, self.timeout)
        except (OSError, asyncio.TimeoutError) as error:
            await self.drop()
            raise OSError(f"can't connect to {self}: {str(error) or 'no answer'}") from error

    async def read(self, end, size, timeout, length=None):
        if length:
            at, plus = length
            head = await asyncio.wait_for(self.reader.readexactly(at + 1), timeout)
            return head + await asyncio.wait_for(self.reader.readexactly(head[at] + plus - len(head)), timeout)
        if size:
            return await asyncio.wait_for(self.reader.readexactly(size), timeout)
        if end:
            return await asyncio.wait_for(self.reader.readuntil(end), timeout)
        return await asyncio.wait_for(self.reader.read(4096), timeout)

    async def drain_stale(self):
        """Drops anything the device has sent since the last reply."""
        while True:
            try:
                stale = await asyncio.wait_for(self.reader.read(4096), 0.01)
            except asyncio.TimeoutError:
                return
            if not stale:
                raise ConnectionResetError("the device closed the connection")

    async def ask(self, data, end=b"", size=0, reply=True, timeout=None, length=None):
        timeout = self.timeout if timeout is None else timeout
        async with self.lock:
            for attempt in (1, 2):
                fresh = self.writer is None
                if fresh:
                    await self.connect()
                try:
                    await self.drain_stale()
                except OSError:
                    # The TV had closed an idle connection, so it hasn't seen this command, and it's safe to connect
                    # again.
                    await self.drop()
                    if fresh or attempt == 2:
                        raise
                    continue
                try:
                    self.writer.write(data)
                    await self.writer.drain()
                    if not reply:
                        return b""
                    return await self.read(end, size, timeout, length)
                except asyncio.IncompleteReadError as error:
                    await self.drop()
                    # The device may have acted before the connection closed. Never repeat a flip or a step.
                    raise Uncertain(f"{self} closed the connection") from error
                except (OSError, asyncio.TimeoutError, asyncio.LimitOverrunError) as error:
                    await self.drop()
                    raise Uncertain(f"no reply from {self}" if isinstance(error, asyncio.TimeoutError)
                                    else str(error)) from error

    async def more(self, end=b"", size=0, timeout=None, length=None):
        async with self.lock:
            if self.reader is None:
                return b""
            try:
                return await self.read(end, size, self.timeout if timeout is None else timeout, length)
            except asyncio.TimeoutError:
                return b""
            except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                await self.drop()
                return b""

    async def drop(self):
        if self.writer:
            writer, self.writer, self.reader = self.writer, None, None
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 1)
            except (OSError, asyncio.TimeoutError):
                pass

    async def close(self):
        await self.drop()


async def cec_ctl(device, *arguments, timeout=5):
    """Runs cec-ctl, and returns what it printed."""
    if shutil.which("cec-ctl") is None:
        raise OSError("HDMI-CEC needs cec-ctl: sudo apt install v4l-utils")
    process = await asyncio.create_subprocess_exec("cec-ctl", "-d", device, *arguments,
                                                   stdout=asyncio.subprocess.PIPE,
                                                   stderr=asyncio.subprocess.STDOUT)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as error:
        with suppress(ProcessLookupError):
            process.kill()
        await process.communicate()  # an input check can be cancelled before its own timeout
        if isinstance(error, asyncio.CancelledError):
            raise
        raise Uncertain(f"cec-ctl didn't finish: {' '.join(arguments)}") from error
    text = output.decode(errors="replace")
    if process.returncode:
        raise OSError(f"cec-ctl failed ({process.returncode}): {text.strip()[-200:]}")
    return text


async def cec_address(run_ctl):
    """The HDMI address of one of this computer's CEC ports, which is set up first if it isn't yet."""
    # --playback clears the port's CEC addresses, so use a port that's already set up as it is.
    text = await run_ctl()
    if re.search(r"^\s*Logical Addresses\s*:\s*0\b", text, re.M):
        text = await run_ctl("--playback", "--osd-name", "Muter")
    found = re.search(r"physical address\s*:\s*((?:[0-9a-f]\.){3}[0-9a-f])", text.lower())
    if not found or found[1] in ("f.f.f.f", "0.0.0.0"):
        raise OSError("no TV answers over HDMI-CEC: is the HDMI cable in, and the TV's CEC setting on?")
    return found[1]
