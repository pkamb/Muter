"""Google TV, Android TV, and Google Cast, over the network.

  google-tv   TVs from Sony, TCL, Hisense, Philips, and others since about 2015, and Chromecast with Google TV.
                1. Run .venv/bin/pip install androidtvremote2
                2. Set host to the TV's address. Run ./muter pair, and type the code the TV shows.
  cast        Speakers and soundbars with Google Cast, such as Nest and some from JBL, Sony, and LG. Run
              .venv/bin/pip install PyChromecast, and set host to the speaker's address. A group of speakers also needs
              its port.

google-tv uses the remote's mute toggle and reads back its state. To lower the volume you need Google Cast.
Run .venv/bin/pip install PyChromecast and set cast = true. Verify whether the TV or its HDMI soundbar changes.

A soundbar with Google Cast may only take these commands while it's on. Run ./muter check while you watch TV.
"""
import asyncio

from parts import PUSH, Abilities, Event, Program, Sound, Uncertain
from drivers.net import NetworkTV
from pairing_keys import Keys

INPUTS = {"hdmi1": "KEYCODE_TV_INPUT_HDMI_1", "hdmi2": "KEYCODE_TV_INPUT_HDMI_2",
          "hdmi3": "KEYCODE_TV_INPUT_HDMI_3", "hdmi4": "KEYCODE_TV_INPUT_HDMI_4"}
# The usual apps: the package names it reports, and the names people use in [apps].
APPS = {"com.google.android.youtube.tvunplugged": "YouTube TV", "com.google.android.youtube.tv": "YouTube",
        "com.netflix.ninja": "Netflix", "com.plexapp.android": "Plex", "com.amazon.amazonvideo.livingroom": "Prime Video",
        "com.hulu.livingroomplus": "Hulu", "com.disney.disneyplus": "Disney+", "com.hbo.hbonow": "HBO Max",
        "com.peacocktv.peacockandroid": "Peacock", "com.cbs.ott": "Paramount+", "com.apple.atve.android.appletv": "Apple TV",
        "com.apple.atve.sony.appletv": "Apple TV", "org.xbmc.kodi": "Kodi", "org.jellyfin.androidtv": "Jellyfin",
        "tv.emby.embyatv": "Emby", "tv.twitch.android.app": "Twitch", "com.spotify.tv.android": "Spotify",
        "com.google.android.apps.tv.launcherx": "nothing", "com.google.android.tvlauncher": "nothing"}  # home screens


def cast_device(host, port=8009):
    """Connects to a Google Cast device, and to nothing else: pychromecast's own search would ask the whole network. Run
    this in a thread, since the library waits for each answer. If the connection drops, the library connects again."""
    try:
        import pychromecast
    except ImportError as error:
        raise OSError("Google Cast needs PyChromecast: .venv/bin/pip install PyChromecast") from error
    device = pychromecast.get_chromecast_from_host((host, port, None, None, None), timeout=5)
    try:
        device.wait(timeout=10)
    except Exception as error:
        device.disconnect()
        raise OSError(f"{host} didn't answer as a Google Cast device") from error
    return device


async def ask_cast(name, command, *arguments):
    """Runs one of pychromecast's commands, which wait for an answer."""
    try:
        await asyncio.to_thread(command, *arguments)
    except Exception as error:  # the library's own errors
        if type(error).__name__ in ("NotConnected", "RequestFailed"):  # nothing was sent
            raise OSError(f"{name} isn't connected") from error
        raise Uncertain(f"{name} didn't answer: {str(error) or type(error).__name__}") from error


class GoogleTV(NetworkTV):
    kind = "google-tv"
    about = "Google TV and Android TV over the network (the remote protocol, and Cast for setting the volume)"
    role = "tv"
    many_brands = True
    brands = ("google", "chromecast", "android", "sony", "tcl", "hisense", "philips", "sharp", "panasonic", "onn",
              "skyworth", "xiaomi", "westinghouse", "haier", "sceptre", "element", "rca", "jvc")
    label = "Google TV"
    requires = ("androidtvremote2",)

    def __init__(self, cast=False, **options):
        super().__init__(**options)
        self.use_cast = cast
        if cast:
            self.requires = (*self.requires, "PyChromecast")
        self.remote = self.cast = None
        self.volume = {}  # level, max, and muted, as the TV last reported
        self.abilities = self.make_abilities()

    def make_abilities(self):
        cast = self.use_cast
        return Abilities(
            sound=Sound(mute="set" if cast else "toggle", levels=range(0, 101) if cast else None,
                        reads_mute=PUSH, reads_volume=PUSH),
            screen=dict(inputs=frozenset(INPUTS)), knows_program=PUSH)

    @property
    def files(self):
        base = Keys.path().with_name(f"google-tv {self.host}")
        return f"{base} cert.pem", f"{base} key.pem"

    async def connect(self, pairing=False):
        if self.remote is not None and not pairing:
            return self.remote
        from androidtvremote2 import AndroidTVRemote
        cert, key = self.files
        remote = AndroidTVRemote("Muter", cert, key, self.host)
        if await remote.async_generate_cert_if_missing():
            for path in self.files:
                Keys.protect(path)
        if pairing:
            return remote
        try:
            await remote.async_connect()
        except Exception as error:
            if isinstance(error, asyncio.CancelledError):
                raise
            if type(error).__name__ == "InvalidAuth":
                raise OSError(f"{self.name} needs pairing: ./muter pair") from error
            raise OSError(f"can't connect to {self.name}: {str(error) or type(error).__name__}") from error
        remote.add_volume_info_updated_callback(self.volume_changed)
        remote.add_is_on_updated_callback(lambda on: self.tell(Event("power", on)))
        remote.add_current_app_updated_callback(self.app_changed)
        remote.add_is_available_updated_callback(self.available_changed)
        remote.keep_reconnecting()
        self.volume = dict(remote.volume_info or {})
        self.remote = remote
        self.app_changed(remote.current_app)
        return remote

    def app_changed(self, app):
        self.tell(Event("program", Program(app=APPS.get(app, app or ""))))

    def available_changed(self, available):
        if not available:  # what it said before may no longer be true, and mute only flips
            self.volume = {}
            self.tell(Event("lost"))

    def volume_changed(self, info):
        before, self.volume = self.volume, dict(info)
        if before.get("muted") != info.get("muted"):
            self.tell(Event("mute", info.get("muted")))
        if before.get("level") != info.get("level"):
            self.tell(Event("volume", self.percent(info)))

    @staticmethod
    def percent(info):
        top = info.get("max") or 100
        return round(info.get("level", 0) * 100 / top)

    async def pair(self, ask):
        remote = await self.connect(pairing=True)
        await remote.async_start_pairing()
        code = (await ask(f"The code on {self.name}'s screen: ")).strip()
        await remote.async_finish_pairing(code)
        print("Paired.")

    async def probe(self):
        await self.connect()
        if self.use_cast:
            await self.connect_cast()
        return self.abilities

    async def connect_cast(self):
        if self.cast is None:
            self.cast = await asyncio.to_thread(cast_device, self.host)
        return self.cast

    async def press(self, key):
        remote = await self.connect()
        try:
            remote.send_key_command(key)
        except Exception as error:
            raise Uncertain(f"{self.name} may not have had {key}: {str(error) or type(error).__name__}") from error

    async def run(self):
        while True:
            try:
                await self.connect()
            except OSError:
                pass
            await asyncio.sleep(30)

    async def close(self):
        if self.remote is not None:
            self.remote.disconnect()
            self.remote = None
        if self.cast is not None:
            await asyncio.to_thread(self.cast.disconnect)
            self.cast = None

    async def set_mute(self, on):
        await ask_cast(self.name, (await self.connect_cast()).set_volume_muted, on)

    async def toggle_mute(self):
        await self.press("KEYCODE_VOLUME_MUTE")

    async def get_mute(self):
        await self.connect()
        if "muted" not in self.volume:
            raise OSError(f"{self.name} hasn't said whether it's muted")
        return self.volume["muted"]

    async def set_volume(self, level, quiet=False):
        await ask_cast(self.name, (await self.connect_cast()).set_volume, level / 100)

    async def get_volume(self):
        await self.connect()
        if "level" not in self.volume:
            raise OSError(f"{self.name} hasn't said its volume")
        return self.percent(self.volume)

    async def set_input(self, source):
        await self.press(INPUTS[source])


class Cast(NetworkTV):
    kind = "cast"
    about = "Speakers and soundbars with Google Cast, such as Nest, over the network"
    role = "audio"
    many_brands = True
    brands = ("google", "nest", "chromecast")
    label = "the Cast speaker"
    port = 8009
    requires = ("PyChromecast",)

    def __init__(self, **options):
        super().__init__(**options)
        self.device = self.last_status = self.loop = None  # status is what the speaker last reported, while it's connected
        self.lock = asyncio.Lock()
        self.abilities = self.make_abilities()

    def make_abilities(self):
        if self.last_status and self.last_status.volume_control_type == "fixed":  # it leaves the volume to what it's plugged into
            return Abilities()
        return Abilities(sound=Sound(mute="set", levels=range(0, 101), steps=True, reads_mute=PUSH, reads_volume=PUSH))

    async def connect(self):
        async with self.lock:
            if self.device is None:
                self.loop = asyncio.get_running_loop()
                self.device = await asyncio.to_thread(cast_device, self.host, self.port)
                self.last_status = self.device.status
                self.device.register_status_listener(self)
                self.device.register_connection_listener(self)
        return self.device

    # The library calls these two from its own thread

    def new_cast_status(self, status):
        self.loop.call_soon_threadsafe(self.heard, status)

    def new_connection_status(self, status):
        if status.status != "CONNECTED":
            self.loop.call_soon_threadsafe(self.heard, None)

    def heard(self, status):
        before, self.last_status = self.last_status, status
        if not before or not status:
            return
        if before.volume_muted != status.volume_muted:
            self.tell(Event("mute", status.volume_muted))
        if before.volume_level != status.volume_level:
            self.tell(Event("volume", round(status.volume_level * 100)))

    async def probe(self):
        await self.connect()
        self.abilities = self.make_abilities()
        return self.abilities

    async def run(self):
        while True:
            try:
                await self.connect()
            except OSError:
                pass
            await asyncio.sleep(30)

    async def close(self):
        if self.device is not None:
            device, self.device = self.device, None
            await asyncio.to_thread(device.disconnect)

    async def reported(self):
        await self.connect()
        if self.last_status is None:
            raise OSError(f"{self.name} isn't connected")
        return self.last_status

    async def set_mute(self, on):
        await ask_cast(self.name, (await self.connect()).set_volume_muted, on)

    async def get_mute(self):
        return (await self.reported()).volume_muted

    async def set_volume(self, level, quiet=False):
        await ask_cast(self.name, (await self.connect()).set_volume, level / 100)

    async def get_volume(self):
        return round((await self.reported()).volume_level * 100)

    async def step_volume(self, steps, quiet=False):
        now = await self.get_volume()
        target = max(0, min(100, now + steps))
        await self.set_volume(target)
        return target - now
