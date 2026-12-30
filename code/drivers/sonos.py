"""Sonos speakers and soundbars, over the network. Run .venv/bin/pip install soco, and set host to the speaker's
address.

Soundbars also have a night mode and speech enhancement, for sound = "soften".
"""
import asyncio

from parts import POLL, Abilities, Sound, Uncertain
from drivers.net import NetworkTV, mute_state


class Sonos(NetworkTV):
    kind = "sonos"
    about = "Sonos speakers and soundbars"
    role = "audio"
    brands = ("sonos",)
    match = (r"^(arc|beam|playbar|playbase)\b",)
    label = "Sonos"
    requires = ("soco",)

    def __init__(self, **options):
        super().__init__(**options)
        self.speaker = None
        self.soundbar = False  # until it says it is one
        self.abilities = self.make_abilities()

    def make_abilities(self):
        return Abilities(sound=Sound(mute="set", levels=range(0, 101), steps=True, reads_mute=POLL, reads_volume=POLL,
                                     soften=("night", "speech") if self.soundbar else ()))

    async def call(self, work):
        if self.speaker is None:
            import soco
            self.speaker = soco.SoCo(self.host)
        try:
            return await asyncio.to_thread(work, self.speaker)
        except Exception as error:
            if "Timeout" in type(error).__name__ or isinstance(error, TimeoutError):
                raise Uncertain(f"{self.name} didn't answer") from error
            raise OSError(f"{self.name}: {str(error) or type(error).__name__}") from error

    async def probe(self):
        self.soundbar = await self.call(lambda s: bool(s.is_soundbar))
        self.abilities = self.make_abilities()
        return self.abilities

    async def set_mute(self, on):
        await self.call(lambda s: setattr(s, "mute", on))

    async def get_mute(self):
        return await self.call(lambda s: mute_state(s.mute))

    async def set_volume(self, level, quiet=False):
        await self.call(lambda s: setattr(s, "volume", level))

    async def get_volume(self):
        return await self.call(lambda s: int(s.volume))

    async def step_volume(self, steps, quiet=False):
        def step(speaker):
            before = speaker.volume
            return speaker.set_relative_volume(steps) - before
        return await self.call(step)

    async def set_soften(self, mode, on):
        await self.call(lambda s: setattr(s, "night_mode" if mode == "night" else "dialog_mode", on))

    async def get_soften(self, mode):
        return await self.call(lambda s: getattr(s, "night_mode" if mode == "night" else "dialog_mode"))
