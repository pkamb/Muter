"""Vizio SmartCast TVs and soundbars from 2016 on, over the network.

  1. Run .venv/bin/pip install vizaio. It needs Python 3.12 or newer, which comes with Raspberry Pi OS Trixie.
  2. Set host to the device's address. For a soundbar, also set device = "soundbar".
  3. Run ./muter pair, and type the PIN the TV shows. Most soundbars don't need one.

The TV can turn its screen off with the sound on, but can't report that it's off. Only a key such as Back turns it on
again, so Muter presses Back after the break. If Back would leave your app, set wake_key to another key, such as "EXIT",
or don't use screen = "blank".
"""
import asyncio

from parts import POLL, Abilities, Program, Sound, Uncertain
from drivers.net import NetworkTV, mute_state

NAMES = {"tuner": "antenna"}  # Vizio's names for inputs, where Muter's are different
APPS = "cast"  # what it calls its own apps, as an input


class Vizio(NetworkTV):
    kind = "vizio"
    about = "Vizio SmartCast TVs and soundbars over the network, 2016 on"
    brands = ("vizio",)
    match = (r"^(oled|pq|[demvp])\d\d(q\d|\d*[a-z]*\d*-)", r"^v(4k|qp|qd|fd)\d\d", r"^sb\d{4}")
    label = "the Vizio TV"
    requires = ("vizaio",)

    @classmethod
    def setup(cls, asker, settings):
        if "device" not in settings and asker.yes("Is it a soundbar (not the TV)?"):
            settings["device"] = "soundbar"
        return super().setup(asker, settings)

    def __init__(self, device="tv", wake_key="BACK", **options):
        super().__init__(**options)
        self.device, self.wake_key = device, wake_key
        self.client = None
        self.names_apps = False
        self.top = 100
        self.inputs = {}
        self.abilities = self.make_abilities()

    def make_abilities(self):
        tv = self.device == "tv"
        return Abilities(
            sound=Sound(mute="set", levels=range(0, self.top + 1), steps=True, reads_mute=POLL, reads_volume=POLL),
            screen=dict(blank="panel" if tv else "",
                        inputs=frozenset(self.inputs or (("hdmi1", "hdmi2", "hdmi3", "hdmi4") if tv else ())),
                        reads=POLL),
            knows_program=POLL if tv else "")

    async def connect(self):
        if self.client is not None:
            return self.client
        import vizaio
        host = self.host
        resolve = getattr(vizaio, "async_resolve_host", None)
        if ":" not in host and resolve:
            try:
                host = await resolve(host)
            except Exception as error:
                if isinstance(error, asyncio.CancelledError):
                    raise
                raise OSError(f"can't find {self.name} on ports 7345 or 9000: {error}") from error
        try:  # give the library its own list of apps, or it would get a newer one from Vizio's website
            from vizaio.apps import BUNDLED_APPS, BUNDLED_AVAILABILITY
            apps = {"apps": BUNDLED_APPS, "availability": BUNDLED_AVAILABILITY}
        except ImportError:
            apps = {}
        self.names_apps = bool(apps)
        self.client = vizaio.Vizio(host, device_type=vizaio.DeviceType(self.device), auth_token=self.key or None,
                                   **apps)
        return self.client

    async def call(self, name, *arguments, **options):
        client = await self.connect()
        try:
            return await getattr(client, name)(*arguments, **options)
        except Exception as error:
            if isinstance(error, asyncio.CancelledError):
                raise
            if isinstance(error, (asyncio.TimeoutError, TimeoutError)) or "Timeout" in type(error).__name__:
                raise Uncertain(f"{self.name} didn't answer {name}") from error
            raise OSError(f"{self.name}: {name} failed: {str(error) or type(error).__name__}") from error

    async def pair(self, ask):
        challenge = await self.call("begin_pair", device_id="muter", device_name="Muter")
        pin = (await ask(f"The PIN on {self.name}'s screen: ")).strip()
        token = await self.call("finish_pair", device_id="muter", challenge=challenge, pin=pin)
        self.save_key(token)
        self.client = None
        print("Paired.")

    async def probe(self):
        if not self.key and self.device == "tv":
            raise OSError(f"{self.name} needs pairing: ./muter pair")
        await self.call("get_power_state" if self.device == "tv" else "get_volume")
        try:
            self.top = int(await self.call("get_max_volume") or 100)
        except OSError:
            pass
        try:
            ids = [each.cname for each in await self.call("get_inputs")]
            self.inputs = {NAMES.get(i, i): i for i in ids if i and i != APPS}
        except OSError:
            pass
        self.abilities = self.make_abilities()
        return self.abilities

    async def close(self):
        if self.client is not None:
            try:
                await self.client.aclose()
            except Exception:
                pass
            self.client = None

    async def set_mute(self, on):
        await self.call("mute" if on else "unmute")

    async def get_mute(self):
        return mute_state(await self.call("is_muted"))

    async def set_volume(self, level, quiet=False):
        await self.call("set_volume", level)

    async def get_volume(self):
        return int(await self.call("get_volume"))

    async def step_volume(self, steps, quiet=False):
        await self.call("volume_up" if steps > 0 else "volume_down", abs(steps))
        return steps

    async def set_blank(self, on):
        await self.call("blank_screen" if on else "send_key", *(() if on else (self.wake_key,)))

    async def set_input(self, source):
        await self.call("set_input", self.inputs.get(source, source))

    async def get_input(self):
        """Uses the input's ID, since the viewer can change its name. An app has no input to go back to."""
        now = next((each.cname for each in await self.call("get_inputs") if each.is_current), "")
        return "" if now == APPS else NAMES.get(now, now)

    async def get_program(self):
        if str(await self.call("get_current_input")).lower() not in (APPS, "smartcast") or not self.names_apps:
            return Program()
        app = await self.call("get_current_app") or ""
        return Program(app="" if app.startswith("_") else app)  # _UNKNOWN_APP
