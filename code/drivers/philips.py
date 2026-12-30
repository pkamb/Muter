"""Philips TVs, over the network (JointSpace). Set host to the TV's address.

  Older JointSpace TVs   Use api = 1 (default). Check the model's instructions for enabling JointSpace.
  Android TVs            Set api = 6 and run .venv/bin/pip install ha-philipsjs. Run ./muter pair and
                         enter the PIN shown by the TV. This driver can't read the selected input on API 5 or later.

JointSpace sets the volume and mute together, so Muter always sends both.
"""
import asyncio
import json

from parts import POLL, Abilities, Sound, Uncertain
from drivers.net import NetworkTV, mute_state, http, raise_unless

SOURCES = {"antenna": "tv", "tv": "tv", "hdmi1": "hdmi1", "hdmi2": "hdmi2", "hdmi3": "hdmi3", "hdmi4": "hdmiside",
           "component": "ypbpr", "scart": "ext1", "vga": "vga"}


class Philips(NetworkTV):
    kind = "philips"
    about = "Philips TVs over the network (JointSpace), 2009 on"
    role = "tv"
    brands = ("philips",)
    match = (r"^\d\d(p[fu][klst]|oled)\d{3,4}",)
    label = "the Philips TV"
    port = 1925

    @classmethod
    def setup(cls, asker, settings):
        if "api" not in settings and asker.yes("Is it an Android or Google TV?"):
            settings["api"] = 6
        return super().setup(asker, settings)

    def __init__(self, api=1, **options):
        super().__init__(**options)
        self.api = int(api)
        self.audio = {"min": 0, "max": 60}
        self.tv = None  # ha-philipsjs, for Android TVs
        self.abilities = self.make_abilities()

    def make_abilities(self):
        android = self.api >= 5
        return Abilities(
            sound=Sound(mute="set", levels=range(self.audio["min"], self.audio["max"] + 1), steps=True,
                        reads_mute=POLL, reads_volume=POLL),
            screen=dict(blank="panel" if android else "",
                        inputs=frozenset() if android else frozenset(SOURCES), reads="" if android else POLL))

    # JointSpace 1, without a library

    async def call(self, method, path, body=None):
        status, answer = await http(method, f"http://{self.host}:{self.port}/1/{path}", body)
        raise_unless(status, f"{path} on {self.name}")
        try:
            return json.loads(answer) if answer else {}
        except ValueError:
            return {}

    # Android TVs, through ha-philipsjs

    async def android(self):
        if self.tv is not None:
            return self.tv
        try:
            from haphilipsjs import PhilipsTV
        except ImportError as error:
            raise OSError("Android Philips sets need ha-philipsjs: .venv/bin/pip install ha-philipsjs") from error
        key = self.key or {}
        if not key and not getattr(self, "pairing", False):
            raise OSError(f"{self.name} needs pairing: ./muter pair")
        self.tv = PhilipsTV(self.host, api_version=self.api, secured_transport=True,
                            username=key.get("username"), password=key.get("password"))
        return self.tv

    async def android_call(self, name, *arguments):
        tv = await self.android()
        try:
            result = await getattr(tv, name)(*arguments)
        except Exception as error:
            if isinstance(error, asyncio.CancelledError):
                raise
            if "Timeout" in type(error).__name__:
                raise Uncertain(f"{self.name} didn't answer {name}") from error
            raise OSError(f"{self.name}: {name} failed: {str(error) or type(error).__name__}") from error
        if result is False:
            raise OSError(f"{self.name} refused {name}")
        return result

    async def pair(self, ask):
        self.pairing = True
        tv = await self.android()
        state = await tv.pairRequest("muter", "Muter", "Muter", "Linux", "native")
        pin = (await ask(f"The PIN on {self.name}'s screen: ")).strip()
        username, password = await tv.pairGrant(state, pin)
        self.save_key({"username": username, "password": password})
        self.tv = None
        self.pairing = False
        print("Paired.")

    # The driver's commands

    async def read_audio(self):
        if self.api >= 5:
            await self.android_call("getAudiodata")
            self.audio = dict(self.tv.audio_volume)
        else:
            self.audio = await self.call("GET", "audio/volume")
        if "current" not in self.audio or "muted" not in self.audio:
            raise OSError(f"{self.name} didn't say its volume")
        return self.audio

    async def write_audio(self, level, muted):
        if self.api >= 5:
            await self.android_call("setVolume", None if level is None else level / max(1, self.audio["max"]), muted)
        else:
            body = {"muted": muted}
            if level is not None:
                body["current"] = level
            await self.call("POST", "audio/volume", body)

    async def probe(self):
        await self.read_audio()
        self.abilities = self.make_abilities()
        return self.abilities

    async def close(self):
        if self.tv is not None:
            try:
                await self.tv.aclose()
            except Exception:
                pass
            self.tv = None

    async def set_mute(self, on):
        await self.write_audio(None, on)

    async def get_mute(self):
        return mute_state((await self.read_audio()).get("muted"))

    async def set_volume(self, level, quiet=False):
        muted = (await self.read_audio())["muted"]
        await self.write_audio(level, muted)

    async def get_volume(self):
        return int((await self.read_audio())["current"])

    async def step_volume(self, steps, quiet=False):
        audio = await self.read_audio()
        target = max(audio["min"], min(audio["max"], audio["current"] + steps))
        await self.write_audio(target, audio["muted"])
        return target - audio["current"]

    async def set_blank(self, on):
        await self.android_call("setScreenState", "Off" if on else "On")

    async def get_blank(self):
        await self.android_call("getScreenState")
        return None if self.tv.screenstate is None else self.tv.screenstate == "Off"

    async def set_input(self, source):
        await self.call("POST", "sources/current", {"id": SOURCES[source]})

    @property
    def reports_input(self):
        return self.api < 5

    async def get_input(self):
        if self.api >= 5:
            raise NotImplementedError
        current = (await self.call("GET", "sources/current")).get("id")
        return next((k for k, v in SOURCES.items() if v == current and k != "tv"), current)
