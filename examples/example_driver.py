"""A TV with in-memory mute state. Replace get_mute and set_mute with the documented device calls."""
from parts import POLL, Abilities, Driver, Sound


class ExampleTV(Driver):
    kind = "example-tv"
    about = "In-memory TV for testing a break"
    abilities = Abilities(sound=Sound(mute="set", reads_mute=POLL))

    def __init__(self):
        self.muted = False

    async def get_mute(self):
        return self.muted

    async def set_mute(self, on):
        changed = self.muted != on
        self.muted = on
        return changed
