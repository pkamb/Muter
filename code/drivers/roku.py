"""Set host to the Roku's address. Under Settings > System > Advanced system settings >
Control by mobile apps, enable Network access.

For a Roku TV, run ./muter check to verify mute and volume feedback. If your model never reports
either, you can opt into a blind mute toggle with blind = true. Use ./muter show to skip a break.
The remote can leave the show muted with a blind toggle. Lowering requires feedback.

For a separate player, set tv = false and jobs = ["program"] to report the app. Give the
sound job to the TV, soundbar, or receiver. The player can't report the TV's selected input.
"""
import re
from xml.etree import ElementTree

from parts import POLL, Abilities, Program, Sound, Uncertain
from drivers.net import NetworkTV, mute_state, http, raise_unless

INPUTS = {"hdmi1": "InputHDMI1", "hdmi2": "InputHDMI2", "hdmi3": "InputHDMI3", "hdmi4": "InputHDMI4",
          "composite": "InputAV1", "antenna": "InputTuner", "tv": "InputTuner"}


def tag(xml, name):
    found = re.search(rf"<{name}>([^<]*)</{name}>".encode(), xml or b"")
    return found.group(1).decode().strip() if found else None


class Roku(NetworkTV):
    kind = "roku"
    about = "Roku TVs and players over the network (ECP)"
    role = "tv"
    many_brands = True
    brands = ("roku", "tcl", "hisense", "onn", "insignia", "philips", "sharp", "pioneer", "westinghouse", "element",
              "rca", "jvc", "sanyo", "magnavox", "hitachi", "haier", "polaroid")
    label = "Roku"
    port = 8060

    def __init__(self, tv=True, blind=False, **options):
        super().__init__(**options)
        self.base = f"http://{self.host}:{self.port}"
        self.tv = tv
        if type(blind) is not bool:
            raise ValueError("Use blind = true only for a TV without mute feedback")
        self.blind = blind
        self.abilities = self.make_abilities()

    def make_abilities(self):
        reads = "" if self.blind else POLL
        return Abilities(
            sound=Sound(mute="toggle", steps=True, step_time=0.1, reads_mute=reads,
                        reads_volume=reads) if self.tv else Sound(),
            screen=dict(inputs=frozenset(INPUTS) if self.tv else frozenset()), knows_program=POLL)

    async def press(self, key):
        status, _ = await http("POST", f"{self.base}/keypress/{key}", b"")
        if status == 403:
            raise OSError(f"{self.name} refused key presses: turn on Control by mobile apps > Network access")
        raise_unless(status, f"pressing {key} on {self.name}")

    async def query(self, what):
        status, body = await http("GET", f"{self.base}/query/{what}")
        if status == 403:
            raise OSError(f"{self.name} refused {what}: turn on Control by mobile apps > Network access")
        raise_unless(status, f"asking {self.name} for {what}")
        return body

    async def audio(self):
        body = await self.query("audio-device")
        muted, volume = tag(body, "muted"), tag(body, "volume")
        if muted is None or volume is None:
            raise OSError(f"{self.name} didn't say its volume")
        return int(volume), mute_state(muted)

    async def probe(self):
        info = await self.query("device-info")
        self.tv = tag(info, "is-tv") == "true" if tag(info, "is-tv") else self.tv
        self.abilities = self.make_abilities()
        if self.tv and not self.blind and "sound" in self.jobs:
            await self.audio()
        return self.abilities

    async def toggle_mute(self):
        await self.press("VolumeMute")

    async def get_mute(self):
        return (await self.audio())[1]

    async def get_volume(self):
        return (await self.audio())[0]

    async def step_volume(self, steps, quiet=False):
        for done in range(abs(steps)):
            try:
                await self.press("VolumeUp" if steps > 0 else "VolumeDown")
            except Uncertain as error:
                raise Uncertain(str(error), steps=(done + 1) * (1 if steps > 0 else -1)) from error
        return steps

    async def set_input(self, source):
        await self.press(INPUTS[source])

    @property
    def reports_input(self):
        return self.tv

    async def get_input(self):
        if not self.tv:
            raise NotImplementedError
        if tag(await self.query("device-info"), "power-mode") != "PowerOn":
            return ""
        app = (await self.ask_xml("active-app", "app")).get("id", "")
        if not app.startswith("tvinput."):
            return ""
        source = app.removeprefix("tvinput.")
        return {"dtv": "antenna", "cvbs": "composite"}.get(source, source)

    async def get_program(self):
        """The app and, with an antenna, the channel and its program. Nothing for an HDMI input."""
        app = await self.ask_xml("active-app", "app")
        kind, name = app.get("id", ""), (app.text or "").strip()
        if kind != "tvinput.dtv":
            return Program() if kind.startswith("tvinput.") else Program(app=name)
        channel = await self.ask_xml("tv-active-channel", "channel")
        return Program(app=name, channel=(channel.findtext("name") or "").strip(),
                       title=(channel.findtext("program-title") or "").strip())

    async def ask_xml(self, what, element):
        try:
            found = ElementTree.fromstring(await self.query(what)).find(element)
        except ElementTree.ParseError as error:
            raise OSError(f"{self.name} gave {what} that Muter can't read") from error
        return found if found is not None else ElementTree.Element(element)
