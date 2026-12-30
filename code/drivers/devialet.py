"""Devialet Dione and Phantom, over the network. Set host to the speaker's address.

The commands are from help.devialet.com/hc/en-us/article_attachments/4415236063506
"""
from drivers.net import http, mute_state, raise_unless
from drivers.soundbar import Bar


class Devialet(Bar):
    kind = "devialet"
    label = "the Devialet"
    about = "Devialet Dione and Phantom, over the network"
    role = "audio"
    brands = ("devialet",)
    soften = ("night",)
    BASE = "/ipcontrol/v1"

    async def send(self, path, body=None):
        status, answer = await http("POST", f"http://{self.host}{self.BASE}{path}", body or {})
        raise_unless(status, f"{path} on {self.name}")
        return answer

    async def set_mute(self, on):
        await self.send(f"/groups/current/sources/current/playback/{'mute' if on else 'unmute'}")

    async def get_mute(self):
        answer = self.json(await self.get(f"http://{self.host}{self.BASE}/groups/current/sources/current",
                                          "the mute state"))
        return mute_state(answer.get("muteState"))

    async def set_volume(self, level, quiet=False):
        await self.send("/systems/current/sources/current/soundControl/volume", {"volume": int(level)})

    async def get_volume(self):
        answer = self.json(await self.get(f"http://{self.host}{self.BASE}/systems/current/sources/current/"
                                          "soundControl/volume", "the volume"))
        return int(answer["volume"])

    async def set_soften(self, mode, on):
        await self.send("/systems/current/settings/audio/nightMode", {"nightMode": "on" if on else "off"})

    async def get_soften(self, mode):
        answer = self.json(await self.get(f"http://{self.host}{self.BASE}/systems/current/settings/audio/nightMode",
                                          "night mode"))
        return {"on": True, "off": False}.get(answer.get("nightMode"))
