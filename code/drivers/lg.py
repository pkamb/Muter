"""LG TVs and soundbars, over the network. Set host to the device's address.

  lg-webos      TVs from 2014 on. Run .venv/bin/pip install aiowebostv. On the TV, turn on Settings > General > Mobile
                TV On (or LG Connect Apps). Run ./muter pair, and accept on the TV.
  lg-netcast    TVs from 2012 and 2013. Run ./muter pair, and type the code the TV shows. Mute flips, and the volume
                moves in steps of about half a second, but the TV reports both. TVs from 2011 don't work.
  lg-soundbar   Soundbars with Wi-Fi.

LG has no documented way for an app to dim a webOS TV. dim_by_alert = true does it as other projects do: Muter opens an
empty alert that carries the command, and closes it at once. The alert can flash on the screen, and some models ignore
it.
"""
import asyncio
import json
import re
import struct

from parts import POLL, PUSH, Abilities, Event, Program, Sound, Uncertain
from drivers.net import NetworkTV, http, mute_state, raise_unless
from drivers.soundbar import Bar


LIVE_TV = "com.webos.app.livetv"  # what webOS calls antenna and cable TV
DIMS = ("low", "medium", "high")
SAVING = {None: "off", "low": "min", "medium": "med", "high": "max", "blank": "screen_off"}  # webOS's energy saving


def input_name(input_id):
    """HDMI_1 -> hdmi1, the way the settings name inputs."""
    return re.sub(r"[^a-z0-9]", "", input_id.lower())


class WebOS(NetworkTV):
    kind = "lg-webos"
    about = "LG webOS TVs over the network, 2014 on"
    role = "tv"
    brands = ("lg",)
    match = (r"^oled\d\d",
             r"^\d\d(lb[5-9]|lf|lh|lj|lk|lm\d{3}|ub|uf|uh|uj|uk|um|un|up|uq|ur|ut|ua|sj|sk|sm|nano|qned|eg|ef|ec)\d")
    label = "the LG TV"
    requires = ("aiowebostv",)

    def __init__(self, dim_by_alert=False, **options):
        super().__init__(**options)
        self.client = None
        self.inputs = {}  # name -> the TV's ID for the input
        self.last = {}
        self.dim_by_alert = self.dims = bool(dim_by_alert)
        self.ignored = None  # the energy saving that Muter asked for and the TV ignored
        self.abilities = self.make_abilities()

    def make_abilities(self):
        return Abilities(
            sound=Sound(mute="set", levels=range(0, 101), steps=True, reads_mute=PUSH, reads_volume=PUSH),
            screen=dict(blank="panel", dim=DIMS if self.dims else (),
                        inputs=frozenset(self.inputs or ("hdmi1", "hdmi2", "hdmi3", "hdmi4")), reads=POLL),
            message=True, knows_program=PUSH)

    async def connect(self, pairing=False):
        from aiowebostv import WebOsClient
        if self.client is None:
            self.client = WebOsClient(self.host, self.key)
            await self.client.register_state_update_callback(self.changed)
        if not self.client.is_connected():
            try:
                await self.client.connect()
            except Exception as error:  # the library's own errors, from pairing and connecting
                kind = type(error).__name__
                if "Pair" in kind and not pairing:
                    raise OSError(f"{self.name} needs pairing: ./muter pair, then accept on "
                                  "the TV")
                raise OSError(f"can't connect to {self.name}: {str(error) or kind}") from error
            self.save_key(self.client.client_key)
        return self.client

    async def call(self, name, *arguments):
        client = await self.connect()
        try:
            return await getattr(client, name)(*arguments)
        except Exception as error:
            if isinstance(error, asyncio.CancelledError):
                raise
            if "Timeout" in type(error).__name__:
                raise Uncertain(f"{self.name} didn't answer {name}") from error
            raise OSError(f"{self.name}: {name} failed: {str(error) or type(error).__name__}") from error

    async def changed(self, state):
        for key, kind in (("muted", "mute"), ("volume", "volume")):
            value = getattr(state, key, None)
            if value is not None and value != self.last.get(key):
                if key in self.last:
                    self.tell(Event(kind, value))
                self.last[key] = value
        if getattr(state, "screen_state_reported", False):
            blank = not state.is_screen_on
            if self.last.get("blank") not in (None, blank):
                self.tell(Event("blank", blank))
            self.last["blank"] = blank
        if (program := self.program(state)) != self.last.get("program", Program()):
            self.last["program"] = program
            self.tell(Event("program", program))

    @staticmethod
    def program(state):
        """The app and, with an antenna, the channel. Nothing for an HDMI input, which webOS counts as an app."""
        app = getattr(state, "current_app_id", None) or ""
        if app in [i.get("appId") for i in (getattr(state, "inputs", None) or {}).values()]:
            return Program()
        known = (getattr(state, "apps", None) or {}).get(app, {})
        channel = getattr(state, "current_channel", None) or {}
        return Program(app=known.get("title") or app,
                       channel=(channel.get("channelName") or "") if app == LIVE_TV else "")

    async def pair(self, ask):
        print(f"Accept Muter on {self.name}'s screen, with the remote.")
        await self.connect(pairing=True)
        print("Paired.")

    async def probe(self):
        devices = await self.call("get_inputs") or []
        self.inputs = {input_name(d["id"]): d["id"] for d in devices if isinstance(d, dict) and "id" in d}
        if self.dim_by_alert:
            try:
                self.dims = bool(await self.saving())
            except OSError:  # Muter couldn't put back what it can't read
                self.dims = False
        self.abilities = self.make_abilities()
        return self.abilities

    async def run(self):
        while True:
            try:
                await self.connect()
            except OSError:
                pass
            await asyncio.sleep(10)

    async def close(self):
        if self.client:
            try:
                await self.client.disconnect()
            except Exception:
                pass

    async def set_mute(self, on):
        await self.call("set_mute", on)

    async def get_mute(self):
        muted = await self.call("get_muted")
        if muted is None:
            raise OSError(f"{self.name} didn't say whether it's muted")
        return mute_state(muted)

    async def set_volume(self, level, quiet=False):
        await self.call("set_volume", level)

    async def get_volume(self):
        level = await self.call("get_volume")
        if level is None:
            raise OSError(f"{self.name} didn't say its volume")
        return level

    async def step_volume(self, steps, quiet=False):
        for done in range(abs(steps)):
            try:
                await self.call("volume_up" if steps > 0 else "volume_down")
            except Uncertain as error:
                raise Uncertain(str(error), steps=(done + 1) * (1 if steps > 0 else -1)) from error
        return steps

    async def set_blank(self, on):
        await self.call("set_screen_state", not on)

    async def get_blank(self):
        client = await self.connect()
        if not getattr(client, "screen_state_assumed", True):
            return not client.tv_state.is_screen_on
        return None

    async def saving(self):
        """Its energy saving, in webOS's words."""
        found = await self.call("request", "settings/getSystemSettings",
                                {"category": "picture", "keys": ["energySaving"]})
        value = (found.get("settings") or {}).get("energySaving")
        if not value:
            raise OSError(f"{self.name} didn't say its energy saving")
        return value

    async def set_dim(self, level):
        value = SAVING.get(level, level)
        if value == self.ignored or await self.saving() == value:
            return
        if level in DIMS:
            self.ignored = value  # don't ask again until it works, since each try could flash an alert
        order = {"uri": "luna://com.webos.settingsservice/setSystemSettings",
                 "params": {"category": "picture", "settings": {"energySaving": value}}}
        alert = await self.call("request", "system.notifications/createAlert", {
            "message": " ", "buttons": [{"label": "", "onClick": order["uri"], "params": order["params"]}],
            "onclose": order, "onfail": order})
        await self.call("request", "system.notifications/closeAlert", {"alertId": alert.get("alertId")})
        for wait in (0.2, 0.4, 0.8):  # the TV never says whether it worked
            await asyncio.sleep(wait)
            if await self.saving() == value:
                self.ignored = None
                return
        raise OSError(f"{self.name} took the alert, but its energy saving isn't {value}." + (
            " This model may not allow it, so Muter won't ask again until it restarts" if self.ignored else ""))

    async def get_dim(self):
        value = await self.saving()
        return next((level for level, name in SAVING.items() if name == value), value)

    async def set_input(self, source):
        if source == "antenna":
            await self.call("launch_app", LIVE_TV)
            return
        await self.call("set_input", self.inputs.get(source) or source.upper().replace("HDMI", "HDMI_"))

    async def get_input(self):
        app = await self.call("get_current_app")
        if app == LIVE_TV:
            return "antenna"
        # Use the input's ID, since the viewer can change its label. An app has no input to go back to.
        inputs = self.client.tv_state.inputs or {}
        return next((input_name(port["id"]) for port in inputs.values()
                     if app and port.get("appId") == app and port.get("id")), "")

    async def show_message(self, text):
        await self.call("send_message", text)


class NetCast(NetworkTV):
    kind = "lg-netcast"
    about = "LG NetCast TVs over the network, 2012 and 2013"
    role = "tv"
    brands = ("lg",)
    match = (r"^\d\d(lm|ls|pm|ph|pn|la|ln|ea)\d",)
    label = "the LG NetCast TV"
    abilities = Abilities(sound=Sound(mute="toggle", steps=True, step_time=0.45, reads_mute=POLL, reads_volume=POLL))
    port = 8080
    MUTE, VOLUME_UP, VOLUME_DOWN = 26, 24, 25

    def __init__(self, **options):
        super().__init__(**options)
        self.base = f"http://{self.host}:{self.port}/roap/api"
        self.session = None

    async def post(self, path, xml):
        return await http("POST", f"{self.base}/{path}", '<?xml version="1.0" encoding="utf-8"?>' + xml,
                          {"Content-Type": "application/atom+xml"})

    async def pair(self, ask):
        status, _ = await self.post("auth", "<auth><type>AuthKeyReq</type></auth>")
        raise_unless(status, "asking the TV to show its pairing key")
        key = (await ask(f"The pairing key on {self.name}'s screen: ")).strip()
        self.save_key(key)
        await self.log_in()
        print("Paired.")

    async def log_in(self):
        if not self.key:
            raise OSError(f"{self.name} needs pairing: ./muter pair")
        status, body = await self.post("auth", f"<auth><type>AuthReq</type><value>{self.key}</value></auth>")
        found = re.search(rb"<session>(\w+)</session>", body or b"")
        if status != 200 or not found:
            raise OSError(f"{self.name} didn't accept the pairing key (HTTP {status}): pair again")
        self.session = found.group(1).decode()

    async def key_press(self, code):
        for attempt in (1, 2):
            if not self.session:
                await self.log_in()
            status, _ = await self.post("command", f"<command><session>{self.session}</session>"
                                                   f"<type>HandleKeyInput</type><value>{code}</value></command>")
            if status == 401 and attempt == 1:
                self.session = None  # the TV forgot the session. Log in again, since the key didn't go through
                continue
            raise_unless(status, f"key {code}")
            return

    async def volume_info(self):
        status, body = await http("GET", f"{self.base}/data?target=volume_info")
        if status == 401:
            await self.log_in()
            status, body = await http("GET", f"{self.base}/data?target=volume_info")
        raise_unless(status, "reading the volume")
        level = re.search(rb"<level>([\d.]+)</level>", body)
        mute = re.search(rb"<mute>(\w+)</mute>", body)
        if not level or not mute:
            raise OSError(f"{self.name} gave no volume")
        return int(float(level.group(1))), mute_state(mute.group(1).decode())

    async def probe(self):
        await self.volume_info()
        return self.abilities

    async def toggle_mute(self):
        await self.key_press(self.MUTE)

    async def get_mute(self):
        return (await self.volume_info())[1]

    async def get_volume(self):
        return (await self.volume_info())[0]

    async def step_volume(self, steps, quiet=False):
        for done in range(abs(steps)):
            try:
                await self.key_press(self.VOLUME_UP if steps > 0 else self.VOLUME_DOWN)
            except Uncertain as error:
                raise Uncertain(str(error), steps=(done + 1) * (1 if steps > 0 else -1)) from error
            await asyncio.sleep(self.abilities.sound.step_time)
        return steps


class LGSoundbar(Bar):
    """Encrypted JSON messages, as LG's app sends them: the byte 10, the length, and AES-CBC data with the same key
    for every soundbar. python-temescal (Google, Apache 2.0) worked this out."""
    kind = "lg-soundbar"
    label = "the LG soundbar"
    about = "LG soundbars with Wi-Fi, over the network"
    role = "audio"
    brands = ("lg",)
    match = (r"^s([a-z]\d{1,2}[a-z]{0,3}|\d\d[a-z]{1,3})$",)
    port = 9741
    requires = ("cryptography",)
    KEY, IV = b"T^&*J%^7tr~4^%^&I(o%^!jIJ__+a0 k", b"'%^Ur7gy$~t+f)%@"
    STATE = "SPK_LIST_VIEW_INFO"

    def crypt(self, data, way):
        """`way` is encryptor or decryptor."""
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        work = getattr(Cipher(algorithms.AES(self.KEY), modes.CBC(self.IV)), way)()
        return work.update(data) + work.finalize()

    def pack(self, message):
        data = json.dumps(message).encode()
        pad = 16 - len(data) % 16
        data = self.crypt(data + bytes([pad]) * pad, "encryptor")
        return struct.pack(">BI", 0x10, len(data)) + data

    async def state(self, **change):
        """Makes the change, if there is one, and returns the soundbar's state after it."""
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(
                self.host, self.port), 3)
        except (OSError, asyncio.TimeoutError) as error:
            raise OSError(f"can't reach {self.name}: {str(error) or 'no answer'}") from error
        try:
            async with asyncio.timeout(5):
                if change:
                    writer.write(self.pack({"cmd": "set", "data": change, "msg": self.STATE}))
                writer.write(self.pack({"cmd": "get", "msg": self.STATE}))
                while True:  # it sends other messages too
                    _, size = struct.unpack(">BI", await reader.readexactly(5))
                    data = self.crypt(await reader.readexactly(size), "decryptor")
                    answer = self.json(data[:-data[-1]])
                    found = answer.get("data") or {}
                    if answer.get("msg") == self.STATE and {**found, **change} == found and "b_mute" in found:
                        return found
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError) as error:
            raise Uncertain(f"{self.name} didn't answer") from error
        finally:
            writer.close()

    async def probe(self):
        self.top = int((await self.state()).get("i_vol_max", self.top))
        self.abilities = self.make_abilities()
        return self.abilities

    async def set_mute(self, on):
        await self.state(b_mute=bool(on))

    async def get_mute(self):
        return mute_state((await self.state())["b_mute"])

    async def set_volume(self, level, quiet=False):
        await self.state(i_vol=int(level))

    async def get_volume(self):
        return int((await self.state())["i_vol"])
