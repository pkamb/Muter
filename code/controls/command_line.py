"""Sends a command from the Raspberry Pi or over SSH, such as ./muter on, to the Muter that's running. It goes through
a socket file that only this user can open, not over the network."""
import asyncio
import logging
import os
import socket

from parts import Control
from paths import settings_path

log = logging.getLogger("muter")


class CommandLine(Control):
    name = "a command"
    how = ""  # shown only if there's no other way to enable detection

    async def run(self, send):
        """Answers commands until it's cancelled."""
        path = settings_path().with_name("muter.sock")

        async def talk(reader, writer):
            try:
                command = (await asyncio.wait_for(reader.readline(), 5)).decode(errors="replace").strip()
                try:
                    said = send(command)
                except ValueError as error:
                    said = f"Error: {error}"
                writer.write(f"{said}\n".encode())
                await writer.drain()
            except (OSError, asyncio.TimeoutError):
                pass
            finally:
                writer.close()

        mask = os.umask(0o177)  # only this user can open it
        try:
            # serve_forever starts the server once the cleanup below is in place, even if startup is cancelled.
            server = await asyncio.start_unix_server(talk, path, start_serving=False)
        except OSError as error:
            log.warning("Can't take commands (./muter on): %s", error)
            return
        finally:
            os.umask(mask)
        try:
            await server.serve_forever()
        finally:
            server.close()
            path.unlink(missing_ok=True)


def ask(command):
    """Sends a command to the Muter that's running, and returns its answer. Raises OSError if none is."""
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(10)
        connection.connect(str(settings_path().with_name("muter.sock")))
        connection.sendall(f"{command}\n".encode())
        with connection.makefile() as said:
            answer = said.readline().strip()
            if answer.startswith("Error: "):
                raise ValueError(answer.removeprefix("Error: "))
            if not answer:
                raise OSError("Muter closed the connection")
            return answer


__all__ = ["CommandLine", "ask"]
