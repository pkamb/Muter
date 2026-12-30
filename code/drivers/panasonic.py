"""Panasonic VIERA TVs from 2011 on, including plasmas, over the network.

On the TV, turn on Menu > Network > TV Remote App Settings (or Network Link Settings) > TV Remote. Set host to its
address.

Mute and volume need no pairing. Switching inputs doesn't work on TVs from about 2019 on, which encrypt those commands.
"""
from parts import POLL, Abilities, Sound
from drivers.net import NetworkTV, Renderer, soap

NETWORK_CONTROL = "urn:panasonic-com:service:p00NetworkControl:1"
KEYS = {"hdmi1": "NRC_HDMI1-ONOFF", "hdmi2": "NRC_HDMI2-ONOFF", "hdmi3": "NRC_HDMI3-ONOFF",
        "hdmi4": "NRC_HDMI4-ONOFF", "antenna": "NRC_TV-ONOFF", "tv": "NRC_TV-ONOFF"}


class Panasonic(NetworkTV):
    kind = "panasonic"
    about = "Panasonic VIERA over the network, 2011 on"
    role = "tv"
    brands = ("panasonic",)
    match = (r"^t[cx]-?[lp]?r?\d\d[a-z]{1,3}[3-9]\d",)
    label = "the Panasonic TV"
    port = 55000
    abilities = Abilities(
        sound=Sound(mute="set", levels=range(0, 101), steps=True, reads_mute=POLL, reads_volume=POLL),
        screen=dict(inputs=frozenset(KEYS)))

    def __init__(self, **options):
        super().__init__(**options)
        base = f"http://{self.host}:{self.port}"
        self.renderer = Renderer(f"{base}/dmr/control_0")
        self.keys_url = f"{base}/nrc/control_0"

    async def press(self, key):
        try:
            await soap(self.keys_url, NETWORK_CONTROL, "X_SendKey", {"X_KeyEvent": key})
        except OSError as error:
            if "401" in str(error) or "Encryption" in str(error):
                raise OSError(f"{self.name} encrypts its remote keys, which needs pairing this driver doesn't do. "
                              "Mute and volume still work.") from error
            raise

    async def probe(self):
        await self.renderer.get_volume()
        return self.abilities

    async def set_mute(self, on):
        await self.renderer.set_mute(on)

    async def get_mute(self):
        return await self.renderer.get_mute()

    async def set_volume(self, level, quiet=False):
        await self.renderer.set_volume(level)

    async def get_volume(self):
        return await self.renderer.get_volume()

    async def step_volume(self, steps, quiet=False):
        now = await self.renderer.get_volume()
        target = max(0, min(100, now + steps))
        await self.renderer.set_volume(target)
        return target - now

    async def set_input(self, source):
        await self.press(KEYS[source])
