"""Bose SoundTouch soundbars and speakers, such as the SoundTouch 300, over the network. Set host to the speaker's
address.

Bose's newer Smart Soundbars need a Bose account, even at home. For those, use home-assistant, cec with to = 5, or ir.
"""
import re

from drivers.net import http, mute_state, raise_unless
from drivers.soundbar import Bar

MODES = {"night": "AUDIO_MODE_NIGHT", "speech": "AUDIO_MODE_DIALOG"}


class BoseSoundTouch(Bar):
    """Mute is one key that flips, so Muter reads the state to know which way it went. Soundbars also have night and
    dialog modes."""
    kind = "bose-soundtouch"
    label = "the Bose SoundTouch"
    about = "Bose SoundTouch bars and speakers, over the network"
    role = "audio"
    brands = ("soundtouch", "bose soundtouch")
    port = 8090
    mute = "toggle"
    soften = ("night", "speech")

    def __init__(self, **options):
        super().__init__(**options)
        self.base = f"http://{self.host}:{self.port}"
        self.other_mode = "AUDIO_MODE_NORMAL"

    async def post(self, path, body):
        status, _ = await http("POST", f"{self.base}/{path}", body, {"Content-Type": "application/xml"})
        raise_unless(status, f"{path} on {self.name}")

    async def volume(self):
        body = await self.get(f"{self.base}/volume", "asking the volume")
        actual = re.search(rb"<actualvolume>(\d+)</actualvolume>", body)
        muted = re.search(rb"<muteenabled>(\w+)</muteenabled>", body)
        if not actual:
            raise OSError(f"{self.name} didn't say its volume")
        return int(actual.group(1)), mute_state(muted.group(1).decode() if muted else None)

    async def toggle_mute(self):
        for state in ("press", "release"):
            await self.post("key", f'<key state="{state}" sender="Gabbo">MUTE</key>')

    async def get_mute(self):
        return (await self.volume())[1]

    async def set_volume(self, level, quiet=False):
        await self.post("volume", f"<volume>{int(level)}</volume>")

    async def get_volume(self):
        return (await self.volume())[0]

    async def set_soften(self, mode, on):
        audio = MODES[mode] if on else self.other_mode
        await self.post("audiodspcontrols", f'<audiodspcontrols audiomode="{audio}" />')

    async def get_soften(self, mode):
        body = await self.get(f"{self.base}/audiodspcontrols", "asking the sound mode")
        now = re.search(rb'audiomode="(\w+)"', body)
        if not now:
            return None
        now = now.group(1).decode()
        if now != MODES[mode]:
            self.other_mode = now  # only one mode is on at a time, so go back to this one, such as dialog
        return now == MODES[mode]
