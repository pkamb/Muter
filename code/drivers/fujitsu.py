"""Fujitsu Plasmavision plasmas: the table, plus mute, which these TVs keep as part of the volume."""
import dataclasses

from parts import POLL
from drivers.table import TableTV

MUTED = 0x40  # added to the volume (0 to 0x28) while it's muted


class Fujitsu(TableTV):
    def work_out_abilities(self):
        abilities = super().work_out_abilities()
        sound = dataclasses.replace(abilities.sound, mute="set", reads_mute=POLL if "volume" in self.queries else "")
        return dataclasses.replace(abilities, sound=sound)

    async def raw_volume(self):
        value = await self.ask_number("volume")
        if (value & ~MUTED) not in self.abilities.sound.levels:
            raise OSError(f"{self.name} gave an invalid volume flag or level")
        return value

    async def get_mute(self):
        return await self.raw_volume() >= MUTED

    async def get_volume(self):
        value = await self.raw_volume()
        return value - MUTED if value >= MUTED else value

    async def set_mute(self, on):
        value = await self.raw_volume()
        muted = value >= MUTED
        if muted == on:
            return False
        level = value - MUTED if muted else value
        await self.send(self.commands["volume"], level=level + (MUTED if on else 0))
        return True
