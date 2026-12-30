"""Cambridge Audio streamers and amplifiers with StreamMagic, such as Evo and CXN, over the network.

  1. Run .venv/bin/pip install aiostreammagic
  2. Set host to the device's address. A streamer such as CXN also needs Pre-Amp mode on, in the StreamMagic app.
     Otherwise it leaves the volume to the amplifier, so mute the amplifier instead.
"""
import asyncio

from parts import Uncertain
from drivers.soundbar import Bar


class Cambridge(Bar):
    kind = "cambridge"
    about = "Cambridge Audio streamers and amplifiers with StreamMagic, such as Evo and CXN"
    role = "audio"
    brands = ("cambridge",)
    match = (r"^(cx[nr]|axn|mxn)",)
    label = "the Cambridge Audio device"
    requires = ("aiostreammagic",)

    def __init__(self, **options):
        super().__init__(**options)
        self.client = None

    async def call(self, name, *arguments):
        if self.client is None:
            from aiostreammagic import StreamMagicClient
            client = StreamMagicClient(self.host)
            try:
                await asyncio.wait_for(client.connect(), 5)
            except Exception as error:  # the library's own errors
                await client.disconnect()
                raise OSError(f"can't connect to {self.name}: {str(error) or type(error).__name__}") from error
            self.client = client  # it connects again by itself
        if not self.client.is_connected():
            raise OSError(f"{self.name} isn't connected")
        try:
            return await asyncio.wait_for(getattr(self.client, name)(*arguments), 5)
        except Exception as error:
            raise Uncertain(f"{self.name} didn't answer {name}: {str(error) or type(error).__name__}") from error

    async def state(self):
        state = await self.call("get_state")
        if state.volume_percent is None:
            raise OSError(f"{self.name} isn't controlling the volume. Turn on Pre-Amp mode, or mute the amplifier")
        return state

    async def close(self):
        if self.client is not None:
            await self.client.disconnect()
            self.client = None

    async def set_mute(self, on):
        await self.call("set_mute", on)

    async def get_mute(self):
        return (await self.state()).mute

    async def set_volume(self, level, quiet=False):
        await self.call("set_volume", int(level))

    async def get_volume(self):
        return (await self.state()).volume_percent
