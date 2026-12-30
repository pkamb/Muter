"""Control a TV, soundbar, or receiver over HDMI-CEC. The Raspberry Pi still needs a separate audio feed.

  1. Connect the Raspberry Pi to an HDMI input and run sudo apt install v4l-utils. The default adapter is
     /dev/cec0. For the second port on a Raspberry Pi 4 or 5, set device = "/dev/cec1".
  2. Enable CEC on the TV. Look for Anynet+, SimpLink, BRAVIA Sync, VIERA Link, or Kuro Link.
  3. Add a [[device]] with kind = "cec" and to = 0 for the TV or to = 5 for the soundbar or receiver.

The audio system can report mute and volume. The TV path has no feedback. With a blind toggle, use
./muter show to hear the rest of a break. Set discrete = true only for verified separate mute and unmute keys.

Optional input restriction (untested on real hardware)
  only_input = "hdmi1"       direct HDMI connection
  only_input = "2.3.0.0"     example path through a receiver
  only_input = "antenna"     TV tuner, if the TV reports it is on screen

Choose one value. Stop Muter and run ./muter check on the intended input, on other sources, and in
standby. Some boxes switch to themselves when queried. If this happens or the results are unreliable,
only use Muter if you can turn detection off before switching away. Follow the manual activation
steps in SETUP.md. CEC can't identify individual TV apps.
"""
import asyncio
import logging
import re
import time
from functools import partial

from drivers.links import cec_address, cec_ctl
from parts import POLL, Abilities, Driver, Sound, Uncertain

TV, AUDIO_SYSTEM = 0, 5
REPORT_POWER, ACTIVE_SOURCE, TUNER_STATUS = 0x90, 0x82, 0x07
POWER = ("on", "standby", "turning on", "turning off")
log = logging.getLogger("muter")


def received(text, opcode):
    """Reads only the reply. Some versions of cec-ctl print the question too."""
    answers = text.split("Received from ")
    if len(answers) != 2:
        raise OSError("Expected one CEC reply")
    raw = re.findall(r"^\s*Raw:((?: 0x[0-9a-f]{2})+)\s*(?:\(.*\))?$", answers[1], re.M | re.I)
    if len(raw) != 1:
        raise OSError("Expected one raw CEC response")
    frame = bytes(int(b, 16) for b in raw[0].split())
    if len(frame) < 3 or frame[1] != opcode:
        raise OSError("Unexpected CEC reply")
    return frame


class CEC(Driver):
    kind = "cec"
    about = "TVs, soundbars, and receivers that support HDMI-CEC, from the Raspberry Pi's HDMI port"
    any_device = True
    input_interval = 8  # seconds. Each check is two messages on a slow, shared wire. During a break it's faster

    @classmethod
    def setup(cls, asker, settings):
        if "to" not in settings:
            settings["to"] = AUDIO_SYSTEM if asker.yes("Is it a soundbar or receiver (not the TV)?") else TV
        return settings

    def __init__(self, to=None, device="/dev/cec0", discrete=False, inputs=(), name=""):
        if type(to) is not int or to not in (TV, AUDIO_SYSTEM):
            raise ValueError("Set to = 0 for the TV or to = 5 for the soundbar or receiver")
        if type(discrete) is not bool:
            raise ValueError("Use discrete = true only for verified separate mute and unmute keys")
        self.run_ctl = partial(cec_ctl, device)
        self.to = to
        # The HDMI inputs, as CEC addresses: hdmi1 is 1.0.0.0 on most TVs.
        self.inputs = {f"hdmi{n}": f"{n}.0.0.0" for n in range(1, 5)}
        self.inputs.update(inputs)
        self.address = None  # Muter's own CEC address, once it has one
        self.last_power = 0
        self.lock = asyncio.Lock()
        audio = to == AUDIO_SYSTEM
        self.name = name or f"the {'soundbar or receiver' if audio else 'TV'} over HDMI-CEC"
        self.abilities = Abilities(
            sound=Sound(mute="set" if discrete else "toggle", steps=audio, step_time=0.3,
                        reads_mute=POLL if audio else "", reads_volume=POLL if audio else ""),
            screen=dict(inputs=frozenset(self.inputs) | {"muter"}))

    async def register(self):
        if not self.address:
            self.address = await cec_address(self.run_ctl)

    async def send(self, *message, to=None, reply=False):
        async with self.lock:
            return await self.transmit(*message, to=to, reply=reply)

    async def transmit(self, *message, to=None, reply=False):
        """Call this with the adapter's lock held, from a key's press to its release."""
        await self.register()
        text = await self.run_ctl("-s", "--to", str(self.to if to is None else to), *message)
        if re.search(r"Not Acknowledged|Max Retries|Arbitration Lost|Low Drive|"
                     r"Tx, (?:Aborted|Error)|CEC_TRANSMIT: failed", text, re.I):
            raise OSError(f"{self.name} didn't take {message[0]}: is it on, with CEC turned on?")
        # cec-ctl prints the command before sending it, and can succeed even if sending failed. Only a completed send
        # prints a sequence number.
        if not reply and not re.search(r"Sequence:\s*\d+", text):
            self.address = None
            raise Uncertain(f"cec-ctl didn't confirm sending {message[0]}")
        if reply and re.search(r"Timeout|Timed out|Feature[ _]Abort", text, re.I):
            raise OSError(f"{self.name} didn't answer {message[0]}")
        return text

    async def key(self, name):
        async with self.lock:
            to = self.to
            await self.transmit("--user-control-pressed", f"ui-cmd={name}", to=to)
            await self.release(name, to)

    async def release(self, name, to):
        """Sending an accepted press again could flip mute back, so this repeats only the release."""
        for attempt in range(2):
            try:
                await self.transmit("--user-control-released", to=to)
                return
            except OSError as error:
                if attempt:
                    log.warning("CEC %s was pressed but release failed: %s", name, error)

    async def probe(self):
        async with self.lock:
            self.address = None  # the address may be different when the cable is plugged back in
            await self.register()
        if "sound" in self.jobs and self.to == AUDIO_SYSTEM:
            await self.audio_status()
        return self.abilities

    async def power(self):
        """Whether the TV is on. Only address 0, the TV itself, can say."""
        async with self.lock:
            # Leave time between these questions, even when a check before muting follows a regular one.
            if (wait := self.last_power + 0.5 - time.monotonic()) > 0:
                await asyncio.sleep(wait)
            self.last_power = time.monotonic()
            text = await self.transmit("--give-device-power-status", "-r", to=TV, reply=True)
        frame = received(text, REPORT_POWER)
        if len(frame) != 3 or frame[0] >> 4 != TV or frame[2] >= len(POWER):
            raise OSError("No usable TV power status")
        return POWER[frame[2]]

    async def active_source(self):
        """Request the active path without announcing the Raspberry Pi as a source. Other devices may react to the
        request."""
        text = await self.send("--request-active-source", "-r", to=15, reply=True)
        frame = received(text, ACTIVE_SOURCE)
        sender = frame[0] >> 4
        if len(frame) != 4 or frame[0] & 15 != 15 or sender == 15:
            raise OSError("Invalid CEC active source")
        digits = frame[2:].hex()
        path = ".".join(digits)
        if ((sender == TV) != (digits == "0000") or "0" in digits.rstrip("0")
                or digits == "ffff" or path == self.address):
            raise OSError("Inconsistent CEC active source")
        return path

    async def tuner(self):
        """Asks the TV once whether its tuner is showing. A tuned channel or a recording doesn't mean that it is."""
        text = await self.send("--give-tuner-device-status", "status-req=3", "-r", to=TV, reply=True)
        frame = received(text, TUNER_STATUS)
        display = frame[2] & 0x7f  # the high bit means it's recording
        if (frame[0] >> 4 != TV or len(frame) not in (7, 10) or display > 2
                or display == 0 and len(frame) != 10 or display == 2 and len(frame) != 7):
            raise OSError("No usable TV tuner status")
        return ("digital", "not displayed", "analog")[display]

    def source_name(self, path):
        if path == "0.0.0.0":
            return "internal"
        if path == self.only_input or self.inputs.get(self.only_input) == path:
            return self.only_input
        return next((name for name, address in self.inputs.items() if path == address), path)

    async def get_input(self):
        if await self.power() != "on":
            return ""
        if self.only_input == "antenna":
            return "antenna" if await self.tuner() in ("digital", "analog") else ""
        return self.source_name(await self.active_source())

    async def audio_status(self):
        text = await self.send("--give-audio-status", reply=True)
        mute = re.search(r"aud-mute-status:\s*(on|off)", text)
        volume = re.search(r"aud-vol-status:\s*(0x[0-9a-fA-F]+|\d+)", text)
        if not mute or not volume:
            raise OSError(f"{self.name} didn't say its volume")
        return int(volume.group(1), 0), mute.group(1) == "on"

    async def set_mute(self, on):
        await self.key("mute-function" if on else "restore-volume-function")

    async def toggle_mute(self):
        await self.key("mute")

    async def get_mute(self):
        return (await self.audio_status())[1]

    async def get_volume(self):
        level, _ = await self.audio_status()
        if level > 100:  # 0x7f means unknown. The mute bit is still good
            raise OSError(f"{self.name} didn't report a usable volume")
        return level

    async def step_volume(self, steps, quiet=False):
        for done in range(abs(steps)):
            try:
                await self.key("volume-up" if steps > 0 else "volume-down")
            except Uncertain as error:
                raise Uncertain(str(error), steps=(done + 1) * (1 if steps > 0 else -1)) from error
            await asyncio.sleep(self.abilities.sound.step_time)
        return steps

    async def set_input(self, source):
        if source == "muter":
            async with self.lock:
                await self.register()
                await self.transmit("--active-source", f"phys-addr={self.address}", to=15)
        else:
            await self.send("--set-stream-path", f"phys-addr={self.inputs[source]}", to=15)
