"""Any TV, receiver, or speaker with a UPnP (DLNA) volume service, over the network. Use this if Muter has no other
driver for the device. ./muter find suggests it for devices that have the service.

  [[device]]
  kind = "upnp"
  host = "192.168.1.40"
  url = "http://192.168.1.40:8080/RenderingControl/ctrl"     # only if Muter can't find it from host

Some devices turn the service off in standby, or while they aren't playing music from the network. So run ./muter check
while you watch TV.
"""
from parts import POLL, Abilities, Sound
from drivers.net import NetworkTV, Renderer, find_renderer


class UPnP(NetworkTV):
    kind = "upnp"
    label = "the UPnP device"
    about = "Anything with a UPnP volume service: many TVs, receivers, and speakers"
    abilities = Abilities(sound=Sound(mute="set", levels=range(0, 101), steps=True, reads_mute=POLL,
                                      reads_volume=POLL))

    def __init__(self, top=100, url="", **options):
        super().__init__(**options)
        self.top = int(top)
        self.abilities = Abilities(sound=Sound(mute="set", levels=range(0, self.top + 1), steps=True,
                                               reads_mute=POLL, reads_volume=POLL))
        self.renderer = Renderer(url) if url else None

    async def service(self):
        if self.renderer is None:
            url = await find_renderer(self.host)
            if not url:
                raise OSError(f"{self.name} didn't answer a search for its UPnP volume service: is it on, and on "
                              "this network? Give its url if you know it.")
            self.renderer = Renderer(url)
        return self.renderer

    async def probe(self):
        await (await self.service()).get_volume()
        return self.abilities

    async def set_mute(self, on):
        await (await self.service()).set_mute(on)

    async def get_mute(self):
        return await (await self.service()).get_mute()

    async def set_volume(self, level, quiet=False):
        await (await self.service()).set_volume(level)

    async def get_volume(self):
        return await (await self.service()).get_volume()

    async def step_volume(self, steps, quiet=False):
        renderer = await self.service()
        now = await renderer.get_volume()
        target = max(0, min(self.top, now + steps))
        await renderer.set_volume(target)
        return target - now
