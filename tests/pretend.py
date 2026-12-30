"""Pretend TVs, soundbars, and libraries for the tests. Nothing here contacts a real device or needs an optional
library."""
import asyncio
import os
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
import audio_input
import plugins
import drivers.table  # import it now, since a test that pretends a library is installed forgets whatever is first imported during it
from parts import Abilities, Driver, AudioInput, Sound, Verdict
from tv import TV


def make(kind, settings=None):
    """Makes the driver for a [[device]] of this kind."""
    return plugins.make("device", {"kind": kind, **(settings or {})})


class FakeTV(Driver):
    """Records its commands, and keeps the state that a TV would. `fail` lists actions that fail once each."""

    def __init__(self, abilities=Abilities(sound=Sound(mute="set")), fail=(), name="a fake TV", volume=20):
        self.abilities, self.fail, self.name, self.did = abilities, dict(fail), name, []
        self.muted, self.volume, self.input, self.messages = False, volume, "hdmi1", True

    def act(self, action):
        if action in self.fail:
            raise self.fail.pop(action)
        self.did.append(action)

    async def set_mute(self, on):
        self.act("mute" if on else "unmute")
        changed, self.muted = self.muted != on, on
        return changed

    async def toggle_mute(self):
        self.act("toggle")
        self.muted = not self.muted

    async def get_mute(self):
        return self.muted

    async def set_volume(self, level, quiet=False):
        self.act(f"volume {level}" + (" quietly" if quiet else ""))
        self.volume = level

    async def get_volume(self):
        return self.volume

    async def step_volume(self, steps, quiet=False):
        self.act(f"step {steps:+d}")
        self.volume += steps
        return steps

    async def set_soften(self, mode, on):
        self.act(f"{mode} {'on' if on else 'off'}")

    async def set_blank(self, on):
        self.act("blank" if on else "unblank")

    async def set_dim(self, level):
        self.act(f"dim {level}")

    async def get_dim(self):
        return None

    async def set_input(self, source):
        self.act(f"switch {source}")
        self.input = source

    async def get_input(self):
        return self.input

    async def set_layout(self, layout):
        self.act(" ".join(filter(None, (layout["kind"], layout["ad"]))) if layout["on"] else "one picture")

    async def set_messages(self, on):
        self.act("messages on" if on else "messages off")
        self.messages = on


class Link:
    """A pretend serial link that gives the replies in its script."""

    def __init__(self, replies=()):
        self.replies, self.sent = list(replies), []

    async def ask(self, data, end=b"", size=0, reply=True, timeout=None, length=None):
        self.sent.append(data)
        if self.replies:
            answer = self.replies.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return b""

    async def close(self):
        pass


class PretendWeb:
    """An HTTP server that answers from `answers`: (method, path) -> (status, body), or a function of the request's
    body, which returns None to hang up without an answer. A path with a query that isn't there is looked up without
    the query, and its function gets the query instead of the body. Each request is recorded as (method, path, body,
    headers)."""

    def __init__(self, answers):
        self.answers, self.heard = answers, []
        web = self

        class Handler(BaseHTTPRequestHandler):
            def handle_one(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(size).decode() if size else ""
                web.heard.append((self.command, self.path, body, self.headers))
                answer = web.answers.get((self.command, self.path))
                if answer is None and "?" in self.path:
                    path, _, query = self.path.partition("?")
                    answer = web.answers.get((self.command, path), (404, ""))
                    body = body or urllib.parse.unquote(query)
                answer = answer(body) if callable(answer) else answer or (404, "")
                if answer is None:
                    return
                status, reply = answer
                reply = reply.encode() if isinstance(reply, str) else reply
                self.send_response(status)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            do_GET = do_POST = do_PUT = handle_one

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class PretendSocket:
    """A TCP server that answers each line, or each message of a binary protocol, with `answer(data)`. It can also
    send messages of its own."""

    def __init__(self, answer, split=b"\n"):
        self.answer, self.split, self.heard, self.writers = answer, split, [], []

    async def start(self):
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def serve(self, reader, writer):
        self.writers.append(writer)
        try:
            while True:
                data = await (reader.readuntil(self.split) if self.split else reader.read(4096))
                if not data:
                    break
                self.heard.append(data)
                for reply in self.answer(data):
                    writer.write(reply)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    async def say(self, data):
        for writer in self.writers:
            writer.write(data)
            await writer.drain()

    async def close(self):
        for writer in self.writers:
            writer.close()
        self.server.close()
        await self.server.wait_closed()


def soap_answer(action, **values):
    inner = "".join(f"<{k}>{v}</{k}>" for k, v in values.items())
    return (200, '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
                 f'<u:{action}Response xmlns:u="urn:schemas-upnp-org:service:RenderingControl:1">{inner}'
                 f'</u:{action}Response></s:Body></s:Envelope>')


def renderer(state):
    """A pretend UPnP volume service that keeps its own volume and mute."""
    def answer(body):
        if "<u:GetVolume" in body:
            return soap_answer("GetVolume", CurrentVolume=state["volume"])
        if "<u:GetMute" in body:
            return soap_answer("GetMute", CurrentMute=int(state["muted"]))
        if "<u:SetVolume" in body:
            state["volume"] = int(body.split("<DesiredVolume>")[1].split("<")[0])
            return soap_answer("SetVolume")
        if "<u:SetMute" in body:
            state["muted"] = body.split("<DesiredMute>")[1].split("<")[0] == "1"
            return soap_answer("SetMute")
        return 500, "<errorDescription>Invalid Action</errorDescription>"
    return answer


def library(name, **contents):
    """A stand-in for an optional library, so that a driver can be tested without it."""
    import types
    module = types.ModuleType(name)
    module.__dict__.update(contents)
    return module


class Keyed(unittest.IsolatedAsyncioTestCase):
    """Keeps pairing keys in a temporary file."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        patcher = patch.dict(os.environ, {"MUTER_SETTINGS": str(Path(self.folder.name) / "settings.toml")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.folder.cleanup)


class BarTests(unittest.IsolatedAsyncioTestCase):
    """Tests a soundbar or speaker driver against a pretend one that keeps its own volume and mute."""

    def web(self, answers):
        web = PretendWeb(answers)
        self.addCleanup(web.close)
        return web

    async def check(self, device, state, top=100):
        """Mutes, unmutes, reads, and steps, and checks the pretend device each time."""
        await device.probe()
        await device.set_mute(True)
        self.assertTrue(state["muted"])
        self.assertTrue(await device.get_mute())
        await device.set_mute(False)
        self.assertFalse(await device.get_mute())
        state["volume"] = 30
        self.assertEqual(await device.get_volume(), 30)
        self.assertEqual(await device.step_volume(-4), -4)
        self.assertEqual(state["volume"], 26)
        state["volume"] = top - 1
        self.assertEqual(await device.step_volume(5), 1)


class PretendAudioInput(AudioInput):
    """An audio input that hears what it's given: a list, or a function that yields it."""
    name = "a pretend TV"

    def __init__(self, sound):
        self.seconds = sound if callable(sound) else lambda: iter(sound)


class PretendTV(Mock):
    """Stands in for TV. `change` is what the test has it do when it hides a break (True) or shows the program again
    (False)."""
    hidden, shown = False, True
    progress = ""
    restore = TV.restore

    async def hide(self, on):
        self.hidden = self.shown = False  # as when it fails partway
        await self.change(on)
        self.hidden, self.shown = on, not on


def says(hear, why=""):
    """A detector that takes a second for an ad if hear(its samples) is true."""
    return Mock(hear=lambda second: Verdict(second is not None and bool(hear(second.samples)), why))


class Folder(unittest.TestCase):
    """Gives each test a temporary folder, which is also first in the PATH."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.enterContext(patch.dict(os.environ, PATH=f"{self.folder}:{os.environ['PATH']}"))
        self.enterContext(patch.object(audio_input, "RETRY", 0.05))
