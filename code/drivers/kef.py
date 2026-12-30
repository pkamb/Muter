"""KEF LS50 Wireless II, LS60, LSX II, and XIO speakers, over the network. Set host to the speaker's address.

The commands are from github.com/N0ciple/pykefcontrol
"""
from drivers.net import http, raise_unless
from drivers.soundbar import PlayerData


class Kef(PlayerData):
    kind = "kef"
    label = "the KEF speaker"
    about = "KEF LS50 Wireless II, LS60, LSX II, and XIO speakers"
    role = "audio"
    brands = ("kef",)
    match = (r"^(ls50|ls60|lsx|xio)\b",)
    roles = "value"

    async def put(self, change):
        status, reply = await http("POST", f"http://{self.host}/api/setData", change)
        raise_unless(status, f"setting {change['path']} on {self.name}")
        return reply
