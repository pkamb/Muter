"""Samsung TVs and soundbars, over the network. Set host to the device's address.

  samsung            TVs from 2016 on. Run .venv/bin/pip install "samsungtvws[async]". Run ./muter pair, and accept on
                     the TV.
  samsung-legacy     TVs from 2010 to 2013, including many plasmas. Run ./muter pair, and accept on the TV.
  samsung-soundbar   Soundbars from 2024 on. First turn on IP control for the soundbar in the SmartThings app. Only one
                     app at a time can control it this way.

For 2014 and 2015 models with unsupported pairing, check the upnp and cec drivers.

Run ./muter check with the TV on. Muter uses its UPnP volume service for mute and volume.
If the TV has no such service, set blind = true to use the remote's mute toggle. It has no feedback.
Start unmuted and use ./muter show to hear the rest of a break. Lowering requires UPnP.

The Frame can show its Art Mode during ads. This hasn't been tested on a real one:

  [screen]
  kind = "switch"
  show = "art"
  usual_input = "hdmi1"     # the input to go back to, since the TV doesn't always go back by itself

Muter must then hear the show from something other than the TV, whose own apps may stop in Art Mode. If Apple TV goes
to sleep when the art appears, turn off Control TVs and Receivers in its settings.
"""
import asyncio
import base64
import json
import struct
import time

from parts import POLL, Abilities, Event, Sound, Uncertain
from drivers.net import NetworkTV, Renderer, find_renderer, http, mute_state, raise_unless
from drivers.soundbar import Bar

INPUTS = {"hdmi1": "KEY_HDMI1", "hdmi2": "KEY_HDMI2", "hdmi3": "KEY_HDMI3", "hdmi4": "KEY_HDMI4",
          "antenna": "KEY_TV", "tv": "KEY_TV"}
ART = "art"
ASK_ART = 2  # seconds between checks that the viewer has left Art Mode


class KeysAndRenderer(NetworkTV):
    """Use the volume service unless the viewer explicitly chose the remote toggle."""
    others = frozenset()  # what else it can switch to, without a key

    def __init__(self, keys=True, upnp="", blind=False, **options):
        super().__init__(**options)
        if type(blind) is not bool or blind and (not keys or upnp):
            raise ValueError("Use blind = true only with remote keys and no UPnP service")
        self.keys, self.blind = keys, blind
        self.renderer = Renderer(upnp) if upnp else None
        self.abilities = self.make_abilities()

    def make_abilities(self):
        sound = Sound(mute="toggle") if self.blind else Sound(
            mute="set", levels=range(101), reads_mute=POLL, reads_volume=POLL)
        return Abilities(sound=sound, screen=dict(inputs=frozenset(INPUTS if self.keys else ()) | self.others))

    async def press(self, key):
        raise NotImplementedError

    async def service(self):
        if self.renderer is None:
            url = await find_renderer(self.host)
            if not url:
                raise OSError(f"{self.name} didn't report a UPnP volume service. Check the TV is on. "
                              "Use blind = true only if the TV has no service.")
            self.renderer = Renderer(url)
        return self.renderer

    async def probe(self):
        self.abilities = self.make_abilities()
        if not self.blind and "sound" in self.jobs:
            await self.get_mute()
        return self.abilities

    async def set_mute(self, on):
        await (await self.service()).set_mute(on)

    async def toggle_mute(self):
        await self.press("KEY_MUTE")

    async def get_mute(self):
        return await (await self.service()).get_mute()

    async def set_volume(self, level, quiet=False):
        await (await self.service()).set_volume(level)

    async def get_volume(self):
        return await (await self.service()).get_volume()

    async def set_input(self, source):
        await self.press(INPUTS[source])


class Samsung(KeysAndRenderer):
    kind = "samsung"
    about = "Samsung Tizen TVs over the network, 2016 on"
    role = "tv"
    brands = ("samsung",)
    match = (r"^(qn|qe|qa|gq|tq)\d\d", r"^(un|ue|ua|gu|tu|hg)\d\d([kmnrt]|[abcd]u|u\d|ls)")
    label = "the Samsung TV"
    port = 8002
    requires = ("samsungtvws[async]",)
    others = frozenset({ART})  # until the TV says it isn't a Frame

    def __init__(self, **options):
        super().__init__(**options)
        self.remote = None
        # What Muter has done with Art Mode: "asked", "shown", "leaving", or "" for nothing. It's None until the TV
        # says it's a Frame, and then "unknown", since Muter may have stopped while it was on.
        self.art = None

    async def probe(self):
        try:
            _, body = await http("GET", f"http://{self.host}:8001/api/v2/")
            frame_tv = str(json.loads(body)["device"].get("FrameTVSupport")).lower() == "true"
            self.others = frozenset({ART} if frame_tv else ())
            if frame_tv and self.art is None:
                self.art = "unknown"
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            pass  # it may be off
        return await super().probe()

    async def run(self):
        """Notices when the viewer leaves Art Mode with the remote."""
        while True:
            await asyncio.sleep(ASK_ART)
            if self.art == "shown":
                try:
                    mode = await asyncio.to_thread(self.art_mode)
                except OSError:
                    continue
                if mode == "off" and self.art == "shown":  # and Muter isn't the one leaving it
                    self.tell(Event("input", ""))

    async def connect(self):
        if self.remote is not None:
            if self.remote.is_alive():
                return self.remote
            await self.close_remote(self.remote)  # the TV hung up, as it does when it's turned off
            self.remote = None
        from samsungtvws.async_remote import SamsungTVWSAsyncRemote
        remote = SamsungTVWSAsyncRemote(host=self.host, port=self.port, token=self.key, name="Muter", timeout=10,
                                        key_press_delay=0)  # it would wait a second after each key
        try:
            await remote.start_listening()
        except Exception as error:
            if isinstance(error, asyncio.CancelledError):
                raise
            await self.close_remote(remote)
            if "Unauthorized" in type(error).__name__:
                raise OSError(f"{self.name} refused Muter: pair again, and accept on the TV") from error
            raise OSError(f"can't connect to {self.name}: {str(error) or type(error).__name__}") from error
        self.save_key(getattr(remote, "token", None))
        self.remote = remote
        return remote

    @staticmethod
    async def close_remote(remote):
        try:
            await remote.close()
        except Exception:
            pass

    async def press(self, key):
        from samsungtvws.remote import SendRemoteKey
        remote = await self.connect()
        try:
            await remote.send_command(SendRemoteKey.click(key))
        except Exception as error:
            if isinstance(error, asyncio.CancelledError):
                raise
            self.remote = None
            await self.close_remote(remote)
            raise Uncertain(f"{self.name} may not have had {key}: {str(error) or type(error).__name__}") from error

    async def set_input(self, source):
        if not self.key and (source == ART or self.art):
            await self.connect()  # some Frames ask whether to allow Muter only now
        if source == ART:
            self.art = "asked"
            await asyncio.to_thread(self.art_mode, "on")
            self.art = "shown"
            return
        if self.art:
            before, self.art = self.art, "leaving"
            was = await asyncio.to_thread(self.art_mode, "off")
            self.art = ""
            if was == "off" and before in ("asked", "shown"):
                return  # the viewer left it with the remote, to watch something
        await super().set_input(source)

    def art_mode(self, wanted=None):
        """Returns whether Art Mode was "on" or "off", and changes it if `wanted` is given. Run it in a thread, since
        the library waits for each answer."""
        from samsungtvws.art import SamsungTVArt
        art = SamsungTVArt(self.host, token=self.key, port=self.port, timeout=5, name="Muter")
        try:
            was = art.get_artmode()
            if wanted in (None, was):
                return was
            art.set_artmode(wanted)
            for wait in (0, 0.25, 0.5, 1, 2):
                time.sleep(wait)
                if art.get_artmode() == wanted:
                    return was
        except Exception as error:  # the library's own errors
            raise Uncertain(f"{self.name} didn't answer about Art Mode: "
                            f"{str(error) or type(error).__name__}") from error
        finally:
            art.close()
        raise Uncertain(f"{self.name} hasn't turned Art Mode {wanted}")

    async def pair(self, ask):
        print(f"Accept Muter on {self.name}'s screen, with the remote.")
        await self.connect()
        print("Paired.")

    async def close(self):
        if self.remote:
            await self.close_remote(self.remote)
            self.remote = None


def _field(data, raw=False):
    data = data if raw else base64.b64encode(data.encode() if isinstance(data, str) else data)
    return struct.pack("<H", len(data)) + data


def frame(payload):
    """Samsung's remote message from 2010 to 2013: an empty app name, then the payload."""
    return b"\x00" + _field(b"", raw=True) + _field(payload, raw=True)


GRANTED, DENIED, KEY_DONE = b"\x64\x00\x01\x00", b"\x64\x00\x00\x00", b"\x00\x00\x00\x00"


class SamsungLegacy(KeysAndRenderer):
    kind = "samsung-legacy"
    about = "Samsung TVs over the network, 2010 to 2013 (port 55000)"
    role = "tv"
    brands = ("samsung",)
    match = (r"^(un|ue|ua|pn|ps|ln|le)\d\d[cdef][a-z]?\d",)
    label = "the Samsung TV"
    port = 55000

    def __init__(self, **options):
        super().__init__(**options)
        self.reader = self.writer = None
        self.lock = asyncio.Lock()

    async def read_reply(self, timeout):
        header = await asyncio.wait_for(self.reader.readexactly(3), timeout)
        await self.reader.readexactly(struct.unpack("<H", header[1:3])[0])  # the TV's name
        size = struct.unpack("<H", await self.reader.readexactly(2))[0]
        return await self.reader.readexactly(size)

    async def connect(self, timeout=10):
        if self.writer:
            return
        try:
            self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 5)
        except (OSError, asyncio.TimeoutError) as error:
            raise OSError(f"can't reach {self.name} on port {self.port} ({str(error) or 'no answer'})") from error
        self.writer.write(frame(b"\x64\x00" + _field("Muter") + _field("") + _field("Muter")))
        try:
            while True:  # the TV says it's waiting for someone to answer on the screen
                reply = await self.read_reply(timeout)
                if reply == GRANTED:
                    return
                if reply == DENIED or reply[:1] == b"\x65":
                    raise OSError(f"{self.name} refused Muter: allow it on the TV, under External Device Manager")
                if reply[:1] != b"\x0a":
                    raise OSError(f"{self.name} gave an unknown answer to Muter: {reply.hex()}")
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError) as error:
            await self.close()
            raise OSError(str(error) or f"{self.name} didn't answer") from error

    async def press(self, key):
        async with self.lock:
            await self.connect()
            try:
                self.writer.write(frame(b"\x00\x00\x00" + _field(key)))
                await self.writer.drain()
                reply = await self.read_reply(3)
            except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError) as error:
                await self.close()
                raise Uncertain(f"{self.name} didn't answer {key}") from error
        if reply != KEY_DONE:
            raise OSError(f"{self.name} refused {key}")

    async def pair(self, ask):
        print(f"Allow Muter on {self.name}'s screen, with the remote.")
        await self.connect(timeout=60)
        print("Paired.")

    async def close(self):
        if self.writer:
            self.writer.close()
        self.reader = self.writer = None


class SamsungSoundbar(Bar):
    """The soundbar gives out one key at a time, so Muter and another app, such as Home Assistant, take it from each
    other."""
    kind = "samsung-soundbar"
    label = "the Samsung soundbar"
    about = "Samsung soundbars from 2024 on, with IP control on"
    role = "audio"
    brands = ("samsung",)
    match = (r"^hw-[a-z]*\d+[df-h]",)
    port = 1516

    def __init__(self, scheme="https", **options):
        super().__init__(**options)
        self.scheme, self.token = scheme, None

    async def call(self, method, **params):
        url = f"{self.scheme}://{self.host}:{self.port}/"
        for attempt in range(2):
            if self.token is None and method != "createAccessToken":
                self.token = (await self.call("createAccessToken"))["AccessToken"]
            body = {"jsonrpc": "2.0", "method": method, "id": 1,
                    "params": {**params, **({"AccessToken": self.token} if method != "createAccessToken" else {})}}
            status, answer = await http("POST", url, body, insecure=True)
            raise_unless(status, f"{method} on {self.name}")
            answer = self.json(answer)
            error = answer.get("error")
            if not error:
                return answer.get("result", {})
            if "token" in str(error).lower() and attempt == 0:
                self.token = None  # another app took the key, so ask for a new one
                continue
            if "not found" in str(error).lower():
                raise NotImplementedError(f"{self.name} has no {method}")
            raise OSError(f"{self.name} refused {method}: {error}")

    async def set_mute(self, on):
        try:
            await self.call("muteControl", mute=bool(on))
        except NotImplementedError:
            if await self.get_mute() != on:
                await self.call("remoteKeyControl", remoteKey="MUTE")

    async def get_mute(self):
        result = await self.call("getMute")
        return mute_state(result.get("mute"))

    async def set_volume(self, level, quiet=False):
        await self.call("volumeControl", volume=int(level))

    async def get_volume(self):
        return int((await self.call("getVolume"))["volume"])
