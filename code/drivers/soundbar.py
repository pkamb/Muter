"""What soundbars and speakers on the network share: mute, and a volume that can be read and set."""
import json
import urllib.parse

from parts import POLL, Abilities, Sound
from drivers.net import NetworkTV, http, mute_state, raise_unless


class Bar(NetworkTV):
    """A device with separate mute and unmute, and a volume it can set. A step reads the volume and sets it."""
    label = "the soundbar"
    mute = "set"
    top = 100
    soften = ()

    def __init__(self, top=None, **options):
        super().__init__(**options)
        self.top = int(top or self.top)
        self.abilities = self.make_abilities()

    def make_abilities(self):
        return Abilities(sound=Sound(mute=self.mute, levels=range(0, self.top + 1), steps=True, reads_mute=POLL,
                                     reads_volume=POLL, soften=self.soften))

    async def probe(self):
        await self.get_volume()
        return self.abilities

    async def step_volume(self, steps, quiet=False):
        now = await self.get_volume()
        target = max(0, min(self.top, now + steps))
        await self.set_volume(target)
        return target - now

    async def get(self, url, what, **options):
        status, body = await http("GET", url, **options)
        raise_unless(status, f"{what} on {self.name}")
        return body

    def json(self, body):
        try:
            return json.loads(body)
        except ValueError:
            raise OSError(f"{self.name} gave an answer Muter can't read")


class PlayerData(Bar):
    """The getData and setData requests that AMBEO and KEF share."""
    roles = "@all"
    MUTE = "settings:/mediaPlayer/mute"
    VOLUME = "player:volume"

    async def read(self, path, kind):
        query = urllib.parse.urlencode({"path": path, "roles": self.roles})
        answer = self.json(await self.get(f"http://{self.host}/api/getData?{query}", f"reading {path}"))
        if isinstance(answer, list):
            answer = answer[0] if answer else None
        if isinstance(answer, dict):
            value = answer.get("value", answer)
            if isinstance(value, dict):
                value = value.get(kind)
            if value is not None:
                return value
        raise OSError(f"{self.name} did not return {kind} for {path}")

    async def write(self, path, kind, value):
        reply = await self.put({"path": path, "role": "value", "value": {"type": kind, kind: value}})
        if reply.strip() == b"false":
            raise OSError(f"{self.name} refused {path}")

    async def set_mute(self, on):
        await self.write(self.MUTE, "bool_", bool(on))

    async def get_mute(self):
        return mute_state(await self.read(self.MUTE, "bool_"))

    async def set_volume(self, level, quiet=False):
        await self.write(self.VOLUME, "i32_", int(level))

    async def get_volume(self):
        return int(await self.read(self.VOLUME, "i32_"))
