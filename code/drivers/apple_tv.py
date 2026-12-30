"""Use this optional driver to report the current app or change Apple TV audio outputs.
If you only want to receive audio on the Raspberry Pi, see ./muter list airplay.

For app filters, add this alongside the device you want Muter to mute.

  [[device]]
  kind = "apple-tv"
  host = "192.0.2.3"
  jobs = ["program"]

  1. Run .venv/bin/pip install "pyatv>=0.18,<0.19" srptools==1.0.1
  2. Replace host with Apple TV's IPv4 address. Reconnects use this address and the paired identifier.
  3. Leave Settings > AirPlay and HomeKit open on Apple TV. Run ./muter pair and enter the code
     on the Raspberry Pi. If no code appears, check Allow Access. Pair again if the address changes.
     Keep keys.json and apple-tv.json private.

For sound control, include "sound" in jobs. Select the TV or speakers alongside exactly one output
named for Muter. During a break the driver removes the TV output and sets other speakers to zero
if it can read their volume. If sound fails to return, reselect the TV or restore the speaker volume.

HomePod control is untested. Use temporary audio outputs for this setup. A default home theater
pair may prevent selecting Muter alongside it.
"""
import asyncio
import logging
from ipaddress import IPv4Address

from drivers.net import NetworkTV
from parts import PUSH, Abilities, Event, Program, Sound
from pairing_keys import Keys

log = logging.getLogger("muter")


class AppleTV(NetworkTV):
    """Stays connected to Apple TV, and reconnects when that drops."""
    kind = "apple-tv"
    label = "Apple TV"
    setup_fields = {"host": "Apple TV's IPv4 address"}
    about = "Apple TV: reports what's on and in which app, and mutes the TV and HomePods that play its sound"
    role = "box"
    brands = ("apple", "homepod", "homepods")
    abilities = Abilities(sound=Sound(mute="set"), knows_program=PUSH)
    requires = ("pyatv",)
    install = '"pyatv>=0.18,<0.19" srptools==1.0.1'  # pairing in pyatv 0.18 fails with newer srptools

    @classmethod
    def setup(cls, asker, settings):
        asker.note("Open Settings > AirPlay and HomeKit on Apple TV for pairing.")
        return super().setup(asker, settings)

    def __init__(self, host="", name=""):
        try:
            address = IPv4Address(str(host).strip())
        except ValueError:
            address = None
        if not address or address.is_multicast or address.is_unspecified or address.is_reserved:
            raise ValueError("Set host to Apple TV's own IPv4 address from ./muter find")
        super().__init__(str(address), name=name)
        self.atv = self.playing = None
        self.program = Program()
        self.lock = asyncio.Lock()
        self.quieted = set()  # speakers that are at 0 because of Muter
        self.unknown = set()  # speakers that didn't say their volume

    async def storage(self):
        """Where pyatv keeps its part of the pairing."""
        from pyatv.storage.file_storage import FileStorage
        storage = FileStorage(str(Keys.path().with_name("apple-tv.json")), asyncio.get_running_loop())
        await storage.load()
        return storage

    async def endpoint(self, storage, identifier=None):
        """Asks only this address for its services. Without hosts, pyatv would ask the whole network."""
        import pyatv
        from pyatv.const import OperatingSystem
        found = await pyatv.scan(asyncio.get_running_loop(), hosts=[self.host], identifier=identifier, storage=storage)
        # HomePods report tvOS too.
        matches = [c for c in found if str(c.address) == self.host and
                   c.device_info.operating_system == OperatingSystem.TvOS and "HomePod" not in c.device_info.model.name
                   and (identifier is None or identifier in c.all_identifiers)]
        if len(matches) != 1:
            raise OSError(f"Can't identify Apple TV at {self.host}. Check its address with "
                          "./muter find")
        return matches[0]

    async def pair(self, ask):
        import pyatv
        from pyatv.const import Protocol
        storage = await self.storage()
        box = await self.endpoint(storage)
        pairing = await pyatv.pair(box, Protocol.AirPlay, asyncio.get_running_loop(), storage=storage)
        try:
            await pairing.begin()
            pairing.pin((await ask(f"The code {box.name} shows on the TV (in Settings > AirPlay and HomeKit): ")).strip())
            await pairing.finish()
            if not pairing.has_paired:
                raise OSError("pairing failed: try again")
        finally:
            await pairing.close()
        await storage.save()
        Keys.protect(Keys.path().with_name("apple-tv.json"))
        self.save_key({"identifier": box.identifier, "name": box.name})
        print("Paired.")

    async def connect(self):
        import pyatv
        paired = self.key
        if not paired or not paired.get("identifier"):
            raise OSError(f"{self.name} needs pairing: ./muter pair")
        storage = await self.storage()
        box = await self.endpoint(storage, paired["identifier"])
        return await pyatv.connect(box, asyncio.get_running_loop(), storage=storage)

    async def run(self):
        problem = None
        while True:
            try:
                self.lost = asyncio.Event()
                self.atv = await self.connect()
                self.atv.listener = self.atv.audio.listener = self
                log.info("Connected to %s", self.name)
                problem = None
                if "program" in self.jobs:
                    await self.follow_program()
                else:
                    await self.lost.wait()
                log.info("Disconnected from %s", self.name)
            except Exception as error:
                if str(error) != problem:  # log it only once
                    problem = str(error)
                    log.warning("%s", problem)
            finally:
                if self.atv:
                    atv, self.atv, self.playing = self.atv, None, None
                    self.say_program()  # forget the old app before waiting for the connection to close
                    await asyncio.gather(*atv.close(), return_exceptions=True)
            await asyncio.sleep(5)

    async def follow_program(self):
        try:
            self.atv.push_updater.listener = self
            self.atv.push_updater.start()
        except Exception as error:  # it can still mute
            log.info("%s doesn't say what's on: %s", self.name, error)
        while not self.lost.is_set():
            self.say_program()  # it may not report every change of app
            try:
                await asyncio.wait_for(self.lost.wait(), 2)
            except asyncio.TimeoutError:
                pass

    def connection_lost(self, exception):
        self.lost.set()

    def connection_closed(self):
        self.lost.set()

    def playstatus_update(self, updater, playing):
        if not self.atv:
            return
        self.playing = playing
        self.say_program()

    def playstatus_error(self, updater, exception):
        self.playstatus_update(updater, None)

    def say_program(self):
        try:
            app = self.atv.metadata.app
            app = (app.name or app.identifier) if app else "nothing"  # as on the home screen
        except Exception:
            app = ""  # not connected, or this connection can't tell
        if app == "nothing":
            self.playing = None
        said = {name: str(getattr(self.playing, name, None) or "")
                for name in ("series_name", "title", "artist", "genre")} if self.playing else {}
        program = Program(title=said.get("series_name") or said.get("title", ""),
                          channel=said.get("artist", ""),  # the network or, on YouTube, the channel's name
                          app=app, more={"genre": said["genre"]} if said.get("genre") else {})
        if program != self.program:
            self.program = program
            self.tell(Event("program", program))

    async def set_mute(self, on):
        """Remove the TV output and zero speakers with readable volumes. Keep Muter's output active.
        Only restore outputs recorded by keep()."""
        async with self.lock:
            if not self.key:
                raise OSError(f"{self.name} needs pairing: ./muter pair")
            tv, speakers = self.changed()
            if not on and not tv and not speakers:
                return False
            if not self.atv:
                raise OSError(f"Not connected to {self.name}")
            if on:
                return await self.mute_outputs(tv)
            self.quieted.clear()  # from here on, it's Muter that turns them up
            back = [self.bring_back(speaker, level) for speaker, level in speakers.items()]
            await together(*back, *([self.add_tv(tv)] if tv else []))
            return True

    def changed(self):
        """What Muter has changed and not put back: the TV's output, or None, and {speaker: its volume before}."""
        return self.key.get("tv_output"), self.key.get("speakers", {})

    def keep(self, tv=None, speakers=None):
        """Saves what's changed, in case the power goes."""
        paired = {name: value for name, value in self.key.items() if name not in ("tv_output", "speakers")}
        self.save_key({**paired, **({"tv_output": tv} if tv else {}), **({"speakers": speakers} if speakers else {})})

    async def outputs(self):
        for _ in range(30):  # the list arrives shortly after connecting
            if self.atv.audio.output_devices:
                break
            await asyncio.sleep(0.1)
        return self.atv.audio.output_devices

    async def mute_outputs(self, taken_out):
        outputs = await self.outputs()
        receiver = [d.identifier for d in outputs if d.name == self.muter_name]
        own = self.own_identifiers()
        tv = ([d.identifier for d in outputs if d.identifier in own] or
              [d.identifier for d in outputs if d.name == self.key["name"]])
        if len(receiver) != 1 or not receiver[0] or len(tv) > 1 or tv == receiver:
            raise OSError(f"Choose the TV or HomePods in Apple TV's audio list, and one speaker named "
                          f"{self.muter_name!r}")
        if tv and (not tv[0] or taken_out and taken_out != tv[0]):
            raise OSError("Can't identify the original TV output")
        speakers = [d for d in outputs if d.identifier and d.identifier not in receiver + tv]
        await together(*map(self.take_out_tv, tv), *map(self.turn_down, speakers))
        if any(self.changed()):
            return True
        if self.unknown & {d.identifier for d in speakers}:
            raise OSError(f"{self.name} plays only to speakers that don't say their volume, so Muter can't mute them")
        return False  # the viewer had already muted them all

    def own_identifiers(self):
        """How Apple TV identifies its own output, the TV. A HomePod in the same room often has the same name."""
        from pyatv.const import Protocol
        from pyatv.protocols.mrp import protobuf
        mrp = self.atv.audio.get(Protocol.MRP)
        if not mrp or not mrp.protocol.device_info:
            return set()
        about = protobuf.extract_inner(mrp.protocol.device_info)
        return {about.uniqueIdentifier, about.deviceUID} - {""}

    async def take_out_tv(self, tv):
        self.keep(tv, self.changed()[1])
        await self.atv.audio.remove_output_devices(tv)
        if any(d.identifier == tv for d in self.atv.audio.output_devices):
            raise OSError(f"{self.name} hasn't confirmed removal of the TV output")

    async def add_tv(self, tv):
        # pyatv may stop waiting without an error. Keep the saved ID until the output is really back.
        audio = self.atv.audio
        if not any(d.identifier == tv for d in audio.output_devices):
            await audio.add_output_devices(tv)
            if not any(d.identifier == tv for d in audio.output_devices):
                raise OSError(f"{self.name} hasn't confirmed the TV output is back")
        self.keep(None, self.changed()[1])

    async def turn_down(self, speaker):
        level = await self.level(speaker.identifier)
        if level is None:
            if speaker.identifier not in self.unknown:
                self.unknown.add(speaker.identifier)
                log.warning("%s doesn't say its volume, so Muter leaves it alone. Try changing it once", speaker.name)
            return
        tv, speakers = self.changed()
        if level:
            self.keep(tv, {speaker.identifier: level, **speakers})  # if this is a second try, keep the first level
            await self.set_level(speaker.identifier, 0)
        if speaker.identifier in self.changed()[1]:
            self.quieted.add(speaker.identifier)

    async def bring_back(self, speaker, level):
        listed = any(d.identifier == speaker for d in await self.outputs())
        await self.set_level(speaker, level, check=listed)
        if not listed:
            log.warning("%s no longer plays to a speaker that Muter turned down. If it's silent, turn it up", self.name)
        self.forget(speaker)

    def forget(self, speaker):
        tv, speakers = self.changed()
        self.keep(tv, {each: level for each, level in speakers.items() if each != speaker})

    async def set_level(self, speaker, level, check=True):
        from pyatv.interface import OutputDevice
        # pyatv would wait for a report of the change, which may not come. Given the new level, it doesn't.
        await self.atv.audio.set_volume(level, output_device=OutputDevice(speaker, volume=level))
        for wait in (0, 0.2, 0.5, 1) if check else ():
            await asyncio.sleep(wait)
            now = await self.level(speaker)
            if now is None or abs(now - level) <= 1:
                return
        if check:
            raise OSError(f"{self.name} hasn't confirmed a speaker's volume")

    async def level(self, speaker):
        """A speaker's volume, from 0 to 100, or None if it doesn't say. pyatv knows it only once it has changed, so
        this asks for it."""
        from pyatv.const import Protocol
        from pyatv.protocols.mrp import messages, protobuf
        question = messages.create(protobuf.GET_VOLUME_MESSAGE)
        protobuf.extract_inner(question).outputDeviceUID = speaker
        try:
            answer = await self.atv.audio.get(Protocol.MRP).protocol.send_and_receive(question, timeout=1)
            if answer.type == protobuf.GET_VOLUME_RESULT_MESSAGE:
                said = protobuf.extract_inner(answer)
                if said.HasField("volume"):
                    return round(said.volume * 100, 2)
        except Exception as error:  # pyatv has several kinds, even KeyError if the connection closes
            log.debug("No volume from a speaker: %r", error)
        return next((d.volume for d in self.atv.audio.output_devices if d.identifier == speaker and d.volume), None)

    def volume_device_update(self, output_device, old_level, new_level):
        """pyatv calls this when a speaker's volume changes. In a break, the viewer turning one up unmutes, and Muter
        leaves that one at their level."""
        if new_level > 0 and output_device.identifier in self.quieted:
            self.quieted.remove(output_device.identifier)
            self.forget(output_device.identifier)
            self.tell(Event("mute", False))


async def together(*steps):
    """Runs all the steps at once, even if some fail, and then raises the first failure."""
    for result in await asyncio.gather(*steps, return_exceptions=True):
        if isinstance(result, BaseException):
            raise result
