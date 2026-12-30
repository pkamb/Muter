"""LinkPlay soundbars and speakers, such as WiiM and Audio Pro, over the network. Set host to the speaker's address.

The commands are from www.wiimhome.com/pdf/HTTP%20API%20for%20WiiM%20Mini.pdf
"""
from parts import Uncertain
from drivers.net import mute_state
from drivers.soundbar import Bar


class LinkPlay(Bar):
    kind = "linkplay"
    label = "the LinkPlay speaker"
    about = "LinkPlay-based bars and speakers: WiiM, Audio Pro, and many more"
    role = "audio"
    brands = ("wiim", "audio pro", "arylic")

    def __init__(self, scheme="", **options):
        super().__init__(**options)
        self.scheme = scheme  # "" until http or https answers

    async def command(self, command):
        last = None
        for scheme in (self.scheme,) if self.scheme else ("https", "http"):
            try:
                body = await self.get(f"{scheme}://{self.host}/httpapi.asp?command={command}", command, insecure=True)
                self.scheme = scheme
                return body
            except Uncertain:
                raise
            except OSError as error:
                last = error
        raise last

    async def state(self):
        return self.json(await self.command("getPlayerStatusEx"))

    async def set_mute(self, on):
        await self.command(f"setPlayerCmd:mute:{1 if on else 0}")

    async def get_mute(self):
        return mute_state((await self.state()).get("mute"))

    async def set_volume(self, level, quiet=False):
        await self.command(f"setPlayerCmd:vol:{int(level)}")

    async def get_volume(self):
        return int((await self.state())["vol"])
