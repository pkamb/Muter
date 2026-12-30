"""Use a Home Assistant media_player or remote entity. Check which controls its integration supports.

  1. Find the device's entity in Home Assistant, and add it to settings.toml:
       [[device]]
       kind = "home-assistant"
       host = "http://homeassistant.local:8123"
       entity = "media_player.living_room_receiver"
       program_inputs = ["TV", "CBL/SAT"]     # optional: the inputs that carry the TV's sound
  2. In your Home Assistant profile, under Security, make a long-lived access token. Run ./muter pair, and paste it
     there. Muter keeps it in keys.json.
  3. Test it with ./muter try, since the delay depends on the device.

Give the exact address that Home Assistant answers at. Muter doesn't follow redirects, which could send the token
elsewhere.

For a remote with learned codes, replace the media_player settings below host with the following.
A remote has no state feedback. Use it for a mute toggle only if you accept that limitation.

  entity = "remote.living_room"
  device = "TV"                               # the name the codes were learned under
  commands = { mute = "mute", volume_up = "volume up", volume_down = "volume down" }

To use a media_player only to report the program, add jobs = ["program"]. Only a media_player can report an input.
"""
import json

from parts import POLL, Abilities, Program, Sound, Uncertain
from drivers import net
from drivers.net import NetworkTV, mute_state, http

# Home Assistant's numbers for what a media player can do (MediaPlayerEntityFeature)
VOLUME_SET, VOLUME_MUTE, VOLUME_STEP, SELECT_SOURCE = 4, 8, 1024, 2048
OFF = {"off", "standby", "unavailable", "unknown"}


class HomeAssistant(NetworkTV):
    kind = "home-assistant"
    label, any_device = "Home Assistant", True
    setup_fields = {"host": "Home Assistant's address, such as homeassistant.local",
                    "entity": "The device's entity in Home Assistant, such as media_player.living_room"}
    about = "TV, receiver, soundbar, or smart speaker in Home Assistant, or IR blaster it has codes for"

    def __init__(self, entity="", host="", device="", program_inputs=(), commands=(), name="", key=""):
        host = str(host).rstrip("/")
        if host and "://" not in host:
            host = f"http://{host}" + ("" if host.count(":") else ":8123")
        super().__init__(host, name=name or f"{entity} through Home Assistant", key=key)
        self.entity, self.device = entity, device
        self.domain, _, entity_name = self.entity.partition(".")
        if self.domain not in ("media_player", "remote") or not entity_name:
            raise ValueError("Use a Home Assistant media_player or remote entity, such as media_player.living_room_tv")
        self.program_inputs = net.program_inputs(program_inputs)
        self.commands = dict(commands)
        self.features = VOLUME_SET | VOLUME_MUTE | VOLUME_STEP  # until Home Assistant says, which may be none
        self.sources = []
        self.abilities = self.make_abilities()

    def make_abilities(self):
        if self.domain == "remote":
            return Abilities(sound=Sound(mute="toggle" if "mute" in self.commands else "",
                                         steps={"volume_up", "volume_down"} <= set(self.commands), step_time=0.3),
                             screen=dict(inputs=frozenset(k for k in self.commands
                                                              if k not in ("mute", "volume_up", "volume_down"))))
        features = self.features
        return Abilities(
            sound=Sound(mute="set" if features & VOLUME_MUTE else "",
                        levels=range(0, 101) if features & VOLUME_SET else None,
                        steps=bool(features & (VOLUME_STEP | VOLUME_SET)),
                        reads_mute=POLL if features & VOLUME_MUTE else "",
                        reads_volume=POLL if features & VOLUME_SET else ""),
            screen=dict(inputs=frozenset(s.lower() for s in self.sources) if features & SELECT_SOURCE
                            else frozenset(), reads=POLL),
            knows_playing=True, knows_program=POLL)

    def headers(self, token=None):
        if token is None:
            token = self.key
        if not token:
            raise OSError(f"{self.label} needs a long-lived access token: ./muter pair")
        return {"Authorization": f"Bearer {token}"}

    async def call(self, service, **data):
        domain = "remote" if self.domain == "remote" else "media_player"
        status, body = await http("POST", f"{self.host}/api/services/{domain}/{service}",
                                  {"entity_id": self.entity, **data}, self.headers())
        if status == 401:
            raise OSError(f"{self.label} refused the token: make a new one and pair again")
        if status != 200:
            said = body[:200].decode(errors="replace")
            raise OSError(f"{self.label} refused {domain}.{service}: HTTP {status} {said}")

    async def state(self, token=None):
        status, body = await http("GET", f"{self.host}/api/states/{self.entity}", headers=self.headers(token))
        if status == 401:
            raise OSError(f"{self.label} refused the token: make a new one and pair again")
        if status == 404:
            raise OSError(f"{self.label} has no {self.entity}")
        if status != 200:
            raise OSError(f"{self.label} didn't give {self.entity}'s state (HTTP {status})")
        try:
            state = json.loads(body)
            if not isinstance(state, dict) or "state" not in state:
                raise ValueError
            return state
        except ValueError:
            raise OSError(f"{self.label} gave a state Muter can't read")

    async def pair(self, ask):
        if self.given_key:
            await self.state()
            print("Using the Home Assistant token in settings.")
            return
        token = (await ask(f"A long-lived access token from {self.host} (your profile, Security): ")).strip()
        await self.state(token)
        self.save_key(token)
        print("Saved.")

    async def probe(self):
        state = await self.state()
        attributes = state.get("attributes", {})
        if state.get("state") in OFF and not attributes.get("supported_features"):
            return self.abilities  # a device that's off can lose its details until it wakes up
        self.features = int(attributes.get("supported_features", 0))
        self.sources = list(attributes.get("source_list") or [])
        self.abilities = self.make_abilities()
        return self.abilities

    async def attribute(self, name):
        state = await self.state()
        if state.get("state") in OFF:
            raise OSError(f"{self.entity} is {state.get('state')}")
        value = state.get("attributes", {}).get(name)
        if value is None:
            raise OSError(f"{self.entity} doesn't say its {name}")
        return value

    async def send_command(self, name):
        await self.call("send_command", command=self.commands[name],
                        **({"device": self.device} if self.device else {}))

    async def set_mute(self, on):
        await self.call("volume_mute", is_volume_muted=on)

    async def toggle_mute(self):
        await self.send_command("mute")

    async def get_mute(self):
        return mute_state(await self.attribute("is_volume_muted"))

    async def set_volume(self, level, quiet=False):
        await self.call("volume_set", volume_level=round(level / 100, 3))

    async def get_volume(self):
        return round(float(await self.attribute("volume_level")) * 100)

    async def step_volume(self, steps, quiet=False):
        if self.domain == "remote" or not self.features & VOLUME_SET:
            for done in range(abs(steps)):
                try:
                    if self.domain == "remote":
                        await self.send_command("volume_up" if steps > 0 else "volume_down")
                    else:
                        await self.call("volume_up" if steps > 0 else "volume_down")
                except Uncertain as error:
                    raise Uncertain(str(error), steps=(done + 1) * (1 if steps > 0 else -1)) from error
            return steps
        now = await self.get_volume()
        target = max(0, min(100, now + steps))
        await self.set_volume(target)
        return target - now

    async def set_input(self, source):
        if self.domain == "remote":
            await self.send_command(source)
            return
        await self.call("select_source", source=next((s for s in self.sources if s.lower() == source), source))

    @property
    def reports_input(self):
        return self.domain == "media_player"

    async def get_input(self):
        return str(await self.attribute("source")).lower()

    async def plays_sound(self):
        if self.domain == "remote":
            return None
        return self.on_program(await self.state())

    def on_program(self, state):
        """Whether it's playing the program: not off, and not on another input, such as its radio."""
        if state.get("state") in OFF:
            return False
        source = str(state.get("attributes", {}).get("source", "")).lower()
        return not self.program_inputs or source in self.program_inputs  # if given, it must be on one of them

    async def get_program(self):
        state = await self.state()
        said = {name: str(value) for name, value in state.get("attributes", {}).items() if value}
        if not self.on_program(state):
            return Program()
        title = said.get("media_series_title") or said.get("media_title", "")
        return Program(title="" if title == said.get("source") else title,  # some give the input as the title
                       channel=said.get("media_channel") or said.get("media_artist", ""),
                       app=said.get("app_name", ""),
                       more={"type": said["media_content_type"]} if "media_content_type" in said else {})
