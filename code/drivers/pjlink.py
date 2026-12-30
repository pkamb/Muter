"""Most projectors, and some displays, over the network (PJLink). In the projector's network menu, turn on PJLink, which
may be called Network Control or Standby Mode: Network.

  [[device]]
  kind = "pjlink"
  host = "192.168.1.60"
  password = "..."                              # if the projector has one
  inputs = { hdmi1 = "31", hdmi2 = "32" }       # only if the projector's own numbers differ

It can black out the picture, with the lamp on, and mute the sound. Most home projectors play no sound, so use
screen = "blank" for the picture, and another device, such as a receiver, for the sound. Class 2 projectors can also
step their volume.
"""
import asyncio
import hashlib
import re

from parts import POLL, Abilities, Sound, Uncertain
from drivers.net import NetworkTV

ERRORS = {"ERR1": "doesn't know that command", "ERR2": "can't take that value", "ERR3": "is busy (warming up or "
          "cooling down)", "ERR4": "reports a fault", "ERRA": "refused the password"}
INPUTS = {"rgb1": "11", "rgb2": "12", "video1": "21", "video2": "22", "hdmi1": "31", "hdmi2": "32", "hdmi3": "33",
          "network": "51"}


class PJLink(NetworkTV):
    kind = "pjlink"
    label = "the projector"
    port = 4352
    about = "Projectors over PJLink: picture black-out and sound mute, most makers"
    role = "projector"
    many_brands = True
    brands = ("epson", "optoma", "benq", "viewsonic", "infocus", "christie", "barco", "vivitek", "casio", "acer",
              "maxell", "eiki", "nec", "panasonic", "sony", "hitachi", "sanyo", "mitsubishi")
    match = (r"^(vpl|pt)-",)  # Sony's and Panasonic's projectors

    def __init__(self, password="", inputs=(), class2=False, **options):
        super().__init__(**options)
        self.password = str(password)
        self.inputs = {**INPUTS, **dict(inputs)}
        self.lock = asyncio.Lock()
        self.abilities = Abilities(
            sound=Sound(mute="set", steps=class2, step_time=0.2, reads_mute=POLL),
            screen=dict(blank="video", inputs=frozenset(self.inputs), reads=POLL))

    async def command(self, body, version=1):
        """Sends %{version}{body}, and returns what follows the = in the answer. Each command has its own connection,
        since projectors close an idle one after half a minute."""
        async with self.lock:
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 3)
            except (OSError, asyncio.TimeoutError) as error:
                raise OSError(f"can't reach {self.name}: {str(error) or 'no answer'}") from error
            try:
                greeting = (await asyncio.wait_for(reader.readuntil(b"\r"), 3)).decode(errors="replace").strip()
                found = re.match(r"PJLINK (0|1)(?: (\S+))?$", greeting)
                if not found:
                    raise OSError(f"{self.name} didn't greet as a PJLink projector ({greeting!r})")
                digest = ""
                if found.group(1) == "1":
                    if not self.password:
                        raise OSError(f"{self.name} asks for a password: give it as password in the settings")
                    digest = hashlib.md5((found.group(2) + self.password).encode()).hexdigest()
                sent = f"%{version}{body}"
                writer.write(f"{digest}{sent}\r".encode())
                await writer.drain()
                answer = (await asyncio.wait_for(reader.readuntil(b"\r"), 3)).decode(errors="replace").strip()
            except (asyncio.TimeoutError, asyncio.IncompleteReadError) as error:
                raise Uncertain(f"{self.name} didn't answer {body}") from error
            finally:
                writer.close()
        if "=" not in answer:
            raise OSError(f"{self.name} gave an answer Muter can't read ({answer!r})")
        name, value = answer.split("=", 1)
        if value in ERRORS:
            raise OSError(f"{self.name} {ERRORS[value]} ({body})")
        if name[2:6] != body[:4]:
            raise OSError(f"{self.name} answered {name} to {body}")
        return value

    async def mutes(self):
        state = await self.command("AVMT ?")
        if state not in ("11", "21", "31", "30"):  # picture, sound, both, neither
            raise OSError(f"{self.name} gave an unknown AVMT state")
        return state

    async def probe(self):
        await self.command("POWR ?")
        return self.abilities

    async def set_mute(self, on):
        await self.command(f"AVMT 2{int(bool(on))}")

    async def get_mute(self):
        return await self.mutes() in ("21", "31")

    async def step_volume(self, steps, quiet=False):
        for done in range(abs(steps)):
            try:
                await self.command(f"SVOL {1 if steps > 0 else 0}", version=2)
            except Uncertain as error:
                raise Uncertain(str(error), steps=(done + 1) * (1 if steps > 0 else -1)) from error
        return steps

    async def set_blank(self, on):
        await self.command(f"AVMT 1{int(bool(on))}")

    async def get_blank(self):
        return await self.mutes() in ("11", "31")

    async def set_input(self, source):
        await self.command(f"INPT {self.inputs[source]}")

    async def get_input(self):
        value = await self.command("INPT ?")
        return next((name for name, code in self.inputs.items() if code == value), value)
