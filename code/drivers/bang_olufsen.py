"""Bang & Olufsen speakers and the Beosound Theatre (Mozart platform), over the network. Set host to the speaker's
address.

The commands are from github.com/bang-olufsen/mozart-open-api
"""
from drivers.net import http, mute_state, raise_unless
from drivers.soundbar import Bar


class BangOlufsen(Bar):
    kind = "bang-olufsen"
    label = "the Bang & Olufsen speaker"
    about = "Bang & Olufsen speakers and Beosound Theatre (Mozart)"
    role = "audio"
    brands = ("bang", "b&o", "beosound")
    match = (r"^beosound",)

    async def put(self, path, body):
        status, _ = await http("PUT", f"http://{self.host}/api/v1/sound/volume/{path}", body)
        raise_unless(status, f"{path} on {self.name}")

    async def volume(self):
        return self.json(await self.get(f"http://{self.host}/api/v1/sound/volume", "the volume"))

    async def set_mute(self, on):
        await self.put("mute", {"muted": bool(on)})

    async def get_mute(self):
        return mute_state((await self.volume()).get("muted", {}).get("muted"))

    async def set_volume(self, level, quiet=False):
        await self.put("level", {"level": int(level)})

    async def get_volume(self):
        return int((await self.volume())["level"]["level"])
