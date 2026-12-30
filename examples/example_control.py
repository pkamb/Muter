"""A local web control that shows Muter's status without program details.
It has no password. Keep the default host to listen only on this computer.

  [[control]]
  kind = "example-web"
"""
import asyncio
from html import escape
from urllib.parse import unquote_plus

from parts import Control, Status

COMMANDS = {"toggle": "Turn on or off", "show": "Show this", "hide": "Hide this", "set screen=dim": "Dim ads",
            "set screen=keep": "Leave the screen"}


class ExampleWeb(Control):
    kind = "example-web"
    name = "the web page"
    about = "a web page"
    how = "press the button on its web page"

    def __init__(self, host="127.0.0.1", port=8010):
        self.host, self.port, self.now = host, port, Status()

    async def run(self, send):
        async def answer(reader, writer):
            try:
                asked = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)).decode(errors="replace")
                method, path, _ = asked.split(" ", 2)
                said = ""
                if method == "POST" and (command := unquote_plus(path[1:])) in COMMANDS:
                    try:
                        send(command)  # The reply can include what's playing.
                        said = f"Sent {command}."
                    except ValueError as error:
                        said = str(error)
                page = self.page(said or str(self.now)).encode()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\n"
                             b"Content-Length: %d\r\n\r\n%s" % (len(page), page))
                await writer.drain()
            except (OSError, ValueError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                pass
            finally:
                writer.close()

        async with await asyncio.start_server(answer, self.host, self.port) as server:
            await server.serve_forever()

    def changed(self, status):
        self.now = Status(on=status.on, hiding=status.hiding, here=status.here)

    def page(self, said):
        buttons = "".join(f'<form method="post" action="/{escape(command)}"><button>{label}</button></form>'
                          for command, label in COMMANDS.items())
        return f"<!doctype html><title>Muter</title><p>{escape(said)}</p>{buttons}"
