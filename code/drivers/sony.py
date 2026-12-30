"""Sony TVs and soundbars, over the network. Set host to the device's address.

  sony         BRAVIA TVs from 2013 on. In the TV's network settings, turn on Remote device settings > Control remotely,
               and IP control > Simple IP control.
  sony-audio   HT soundbars and STR receivers that have network control.

A BRAVIA shows its volume bar when Muter changes the volume this way. To avoid that, and to dim the screen, set IP
control > Authentication to Normal and Pre-Shared Key, choose a key on the TV, and give it as psk.

When the picture is turned off, the TV's own notice says 0, the opposite of the command, so Muter asks the TV instead.
"""
import asyncio
import json

from parts import PUSH, Abilities, Event, Sound, Uncertain
from drivers.net import NetworkTV, http, mute_state, raise_unless
from drivers.soundbar import Bar

INPUTS = {"hdmi1": "0000000100000001", "hdmi2": "0000000100000002", "hdmi3": "0000000100000003",
          "hdmi4": "0000000100000004", "composite": "0000000300000001", "component": "0000000400000001"}
ASK = "#" * 16
REFUSED = "F" * 16


class Sony(NetworkTV):
    kind = "sony"
    about = "Sony BRAVIA over the network, 2013 on (IP control on, or a pre-shared key)"
    role = "tv"
    brands = ("sony",)
    match = (r"^(xr|kd|k|fw|fwd)-?\d\d", r"^xbr-?\d{2,3}[axz]\d", r"^kdl-?\d\d[rsw]\d{3}[a-z]")
    label = "the Sony TV"
    port = 20060

    def __init__(self, psk="", timeout=3, **options):
        super().__init__(**options)
        self.psk, self.timeout = str(psk), timeout
        self.reader = self.writer = self.listening = None
        self.waiting = {}  # command -> the future that gets its answer
        self.lock = asyncio.Lock()
        self.abilities = self.make_abilities(dims=bool(self.psk))

    def make_abilities(self, dims):
        return Abilities(
            sound=Sound(mute="set", levels=range(0, 101), steps=True, reads_mute=PUSH, reads_volume=PUSH,
                        quiet="flag" if self.psk else ""),
            screen=dict(blank="video", dim=("low", "high") if dims else (), inputs=frozenset(INPUTS), reads=PUSH))

    # One connection, for both answers and the TV's own notices.

    async def connect(self):
        if self.writer:
            return
        try:
            self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port),
                                                              self.timeout)
        except (OSError, asyncio.TimeoutError) as error:
            raise OSError(f"can't reach {self.name} on port {self.port}: is Simple IP control on? "
                          f"({str(error) or 'no answer'})") from error
        self.listening = asyncio.ensure_future(self.listen(self.reader))

    async def listen(self, reader):
        try:
            while True:
                line = (await reader.readuntil(b"\n")).decode("ascii", "replace").rstrip("\n")[-23:]
                if len(line) < 23 or not line.startswith("*S"):
                    continue
                kind, command, value = line[2], line[3:7], line[7:23]
                if kind == "A" and command in self.waiting and not self.waiting[command].done():
                    self.waiting[command].set_result(value)
                elif kind == "N":
                    self.notice(command, value)
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            if self.reader is reader:
                self.reader = None
                if self.writer:
                    self.writer.close()
                self.writer = None
            for future in self.waiting.values():
                if not future.done():
                    future.set_exception(ConnectionResetError("the TV closed the connection"))

    def notice(self, command, value):
        if command == "AMUT":
            self.tell(Event("mute", value.endswith("1")))
        elif command == "VOLU" and value.isdigit():
            self.tell(Event("volume", int(value)))
        elif command == "INPT":
            self.tell(Event("input", next((k for k, v in INPUTS.items() if v == value), value)))
        elif command == "POWR":
            self.tell(Event("power", value.endswith("1")))

    async def request(self, kind, command, value=ASK):
        """Sends a message, and returns the value in the answer. `kind` is C (change) or E (ask)."""
        async with self.lock:
            await self.connect()
            future = asyncio.get_running_loop().create_future()
            self.waiting[command] = future
            try:
                self.writer.write(f"*S{kind}{command}{value}\n".encode())
                await self.writer.drain()
                answer = await asyncio.wait_for(future, self.timeout)
            except (OSError, asyncio.TimeoutError) as error:
                await self.close()
                if kind == "C":
                    raise Uncertain(f"{self.name} didn't answer {command}") from error
                raise OSError(f"{self.name} didn't answer {command}") from error
            finally:
                self.waiting.pop(command, None)
        if answer == REFUSED or answer.startswith("N"):
            raise OSError(f"{self.name} refused {command} {value}")
        return answer

    async def change(self, command, value):
        await self.request("C", command, str(value).rjust(16, "0") if str(value).isdigit() else value)

    async def ask(self, command):
        return await self.request("E", command)

    async def rest(self, service, method, params=None, version="1.0"):
        status, body = await http("POST", f"http://{self.host}/sony/{service}",
                                  {"method": method, "params": [params] if params else [], "id": 1, "version": version},
                                  {"X-Auth-PSK": self.psk})
        try:
            answer = json.loads(body)
        except ValueError:
            answer = {}
        if status != 200 or "error" in answer:
            raise OSError(f"{self.name} refused {method}: {answer.get('error', status)}")
        return answer.get("result")

    # Starting, probing, and stopping

    async def probe(self):
        await self.ask("POWR")
        dims = bool(self.psk)
        if dims:
            try:
                await self.get_dim()
            except OSError:  # not on this model
                dims = False
        self.abilities = self.make_abilities(dims)
        return self.abilities

    async def run(self):
        while True:
            try:
                await self.connect()
                await asyncio.wait({self.listening})  # until the TV closes it, ignoring its errors
            except OSError:
                pass
            await asyncio.sleep(5)

    async def close(self):
        if self.listening and self.listening is not asyncio.current_task():
            self.listening.cancel()
        if self.writer:
            self.writer.close()
        self.reader = self.writer = None

    # The driver's commands

    async def set_mute(self, on):
        await self.change("AMUT", 1 if on else 0)

    async def get_mute(self):
        return (await self.ask("AMUT")).endswith("1")

    async def set_volume(self, level, quiet=False):
        if quiet and self.psk:
            await self.rest("audio", "setAudioVolume", {"target": "speaker", "volume": str(level), "ui": "off"},
                            "1.2")
        else:
            await self.change("VOLU", level)

    async def get_volume(self):
        return int(await self.ask("VOLU"))

    async def step_volume(self, steps, quiet=False):
        if quiet and self.psk:
            await self.rest("audio", "setAudioVolume", {"target": "speaker", "volume": f"{steps:+d}", "ui": "off"},
                            "1.2")
            return steps
        now = await self.get_volume()
        target = max(0, min(100, now + steps))
        await self.change("VOLU", target)
        return target - now

    async def set_blank(self, on):
        await self.change("PMUT", 1 if on else 0)

    async def get_blank(self):
        return (await self.ask("PMUT")).endswith("1")

    async def set_dim(self, level):
        await self.rest("system", "setPowerSavingMode", {"mode": level or "off"})

    async def get_dim(self):
        try:
            mode = (await self.rest("system", "getPowerSavingMode"))[0]["mode"]
        except (TypeError, LookupError) as error:
            raise OSError(f"{self.name} didn't say its power saving") from error
        return {"off": None, "pictureOff": "blank"}.get(mode, mode)

    async def set_input(self, source):
        await self.change("INPT", INPUTS[source])

    async def get_input(self):
        if self.only_input and not (await self.ask("POWR")).endswith("1"):
            return ""
        value = await self.ask("INPT")
        return next((k for k, v in INPUTS.items() if v == value), value)


class SonyAudio(Bar):
    """Sony's Audio Control API, in the HT and STR models with network control."""
    kind = "sony-audio"
    label = "the Sony soundbar"
    about = "Sony soundbars and receivers with Sony's Audio Control API"
    role = "audio"
    brands = ("sony",)
    match = (r"^ht-?(a[579]|st|nt|mt|ct800|z9f|zf9|xt3)", r"^str-?(dn1|da5800|za)",)
    port = 10000
    soften = ("night",)

    def __init__(self, **options):
        super().__init__(**options)
        self.url = f"http://{self.host}:{self.port}/sony/audio"

    async def call(self, method, version="1.1", **params):
        status, body = await http("POST", self.url, {"method": method, "id": 1, "params": [params],
                                                      "version": version})
        raise_unless(status, f"{method} on {self.name}")
        answer = self.json(body)
        if "error" in answer:
            raise OSError(f"{self.name} refused {method}: {answer['error']}")
        return answer.get("result", [])

    async def information(self):
        result = await self.call("getVolumeInformation")
        found = result[0] if result and isinstance(result[0], list) else result
        if not found:
            raise OSError(f"{self.name} didn't say its volume")
        return found[0]

    async def probe(self):
        self.top = int((await self.information()).get("maxVolume", self.top))
        self.abilities = self.make_abilities()
        return self.abilities

    async def set_mute(self, on):
        await self.call("setAudioMute", mute="on" if on else "off", output="")

    async def get_mute(self):
        return mute_state((await self.information()).get("mute"))

    async def set_volume(self, level, quiet=False):
        await self.call("setAudioVolume", volume=str(int(level)), output="")

    async def get_volume(self):
        return int((await self.information())["volume"])

    async def set_soften(self, mode, on):
        await self.call("setSoundSettings", settings=[{"target": "nightMode", "value": "on" if on else "off"}])

    async def get_soften(self, mode):
        result = await self.call("getSoundSettings", target="nightMode")
        found = result[0] if result and isinstance(result[0], list) else result
        return {"on": True, "off": False}.get(found[0].get("currentValue")) if found else None
