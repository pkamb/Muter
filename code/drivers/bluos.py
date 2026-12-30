"""Bluesound and NAD BluOS players, such as the Pulse Soundbar, over the network. Set host to the player's address.

The commands are from content-bluesound-com.s3.amazonaws.com/uploads/BluOS-Custom-Integration-API_v1.7.pdf
"""
import re
import urllib.parse

from drivers.net import mute_state
from drivers.soundbar import Bar


class BluOS(Bar):
    kind = "bluos"
    label = "the BluOS player"
    about = "Bluesound and NAD BluOS players, the Pulse Soundbar among them"
    role = "audio"
    brands = ("bluesound", "nad")
    match = (r"^(pulse|node|powernode)\b",)
    port = 11000

    async def volume(self, **change):
        query = "?" + urllib.parse.urlencode({**change, "tell_slaves": 0}) if change else ""
        body = await self.get(f"http://{self.host}:{self.port}/Volume{query}", "the volume")
        found = re.search(rb"<volume([^>]*)>(\d+)</volume>", body)
        if not found:
            raise OSError(f"{self.name} didn't say its volume")
        muted = re.search(rb'\bmute="([01])"', found.group(1))
        return int(found.group(2)), mute_state(muted.group(1).decode() if muted else None)

    async def set_mute(self, on):
        await self.volume(mute=1 if on else 0)

    async def get_mute(self):
        return (await self.volume())[1]

    async def set_volume(self, level, quiet=False):
        await self.volume(level=int(level))

    async def get_volume(self):
        return (await self.volume())[0]
