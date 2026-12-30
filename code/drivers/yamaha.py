"""Yamaha MusicCast receivers and soundbars, over the network. Set host to the device's address, and turn on Network
Standby in its settings, so that it answers in standby. The zone is "main" unless you set zone.
"""
import json

from parts import POLL, Abilities, Sound
from drivers import net
from drivers.net import NetworkTV, http, mute_state, playing, raise_unless


class Yamaha(NetworkTV):
    kind = "yamaha"
    about = "Yamaha MusicCast receivers and soundbars"
    role = "audio"
    brands = ("yamaha",)
    match = (r"^rx-?(v[46]a|v[4-7](79|8[1-5])|a\d{1,2}[5-8]0|a\da)", r"^cx-?a5[12]00", r"^r-?n\d", r"^wx[ac]?-?\d",
             r"^sr-?x\d\d", r"^yas-?(306|408|706)", r"^ysp-?(1600|2700|5600)", r"^musiccast",)
    label = "the Yamaha"

    def __init__(self, zone="main", program_inputs=(), **options):
        super().__init__(**options)
        self.zone = zone
        self.top = 161
        self.program_inputs = net.program_inputs(program_inputs)
        self.abilities = self.make_abilities()

    def make_abilities(self):
        abilities = Abilities(sound=Sound(mute="set", levels=range(0, self.top + 1), steps=True, reads_mute=POLL,
                                          reads_volume=POLL))
        return playing(abilities) if self.program_inputs else abilities

    async def plays_sound(self):
        if not self.program_inputs:
            return None
        return await self.get_input() in self.program_inputs

    async def get_input(self):
        status = await self.call("getStatus")
        if status.get("power") != "on":
            return ""
        return (status.get("input") or "").lower()

    async def call(self, what):
        status, body = await http("GET", f"http://{self.host}/YamahaExtendedControl/v1/{self.zone}/{what}")
        raise_unless(status, f"{what} on {self.name}")
        try:
            answer = json.loads(body)
        except ValueError:
            raise OSError(f"{self.name} gave an answer Muter can't read")
        if answer.get("response_code", 0) != 0:
            raise OSError(f"{self.name} refused {what} (code {answer['response_code']})")
        return answer

    async def probe(self):
        status, body = await http("GET", f"http://{self.host}/YamahaExtendedControl/v1/system/getFeatures")
        raise_unless(status, f"asking {self.name} what it can do")
        try:
            zones = json.loads(body).get("zone", [])
            ranges = next(z for z in zones if z.get("id") == self.zone).get("range_step", [])
            self.top = int(next(r for r in ranges if r.get("id") == "volume")["max"])
        except (ValueError, StopIteration, KeyError, TypeError):
            pass
        self.abilities = self.make_abilities()
        return self.abilities

    async def set_mute(self, on):
        await self.call(f"setMute?enable={'true' if on else 'false'}")

    async def get_mute(self):
        return mute_state((await self.call("getStatus")).get("mute"))

    async def set_volume(self, level, quiet=False):
        await self.call(f"setVolume?volume={int(level)}")

    async def get_volume(self):
        return int((await self.call("getStatus"))["volume"])

    async def step_volume(self, steps, quiet=False):
        now = await self.get_volume()
        target = max(0, min(self.top, now + steps))
        await self.set_volume(target)
        return target - now
