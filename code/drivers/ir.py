"""Send infrared commands to a TV or sound system. Verify that the codes match your exact model.

  1. Choose what sends the infrared:
       A wired LED         With the Raspberry Pi off, wire an infrared LED, with a transistor, to GPIO 18. Add
                           dtoverlay=gpio-ir-tx,gpio_pin=18 to the end of /boot/firmware/config.txt. Restart the
                           Raspberry Pi, and run sudo apt install v4l-utils
       A USB blaster       One that Linux supports. It needs v4l-utils too.
       A network blaster   An iTach, Flex, or GC-100 (via = "globalcache"), or a Tasmota bridge (via = "tasmota"), with
                           its address as host. output = "1:3" is the third output of a Global Cache device. For
                           Broadlink, ESPHome, and others, use home-assistant.
  2. Point it straight at the TV's sensor.
  3. Give the TV's brand, from ./muter list ir, or its codes:
       [[device]]
       kind = "ir"
       brand = "samsung"
       codes = { hdmi2 = "samsung32:0x0707BE" }     # added to the brand's codes, or replacing them
  4. Review the codes in code/drivers/ir-codes.toml before testing. If they don't match, look up or learn the right
     ones, as below. Run ./muter plan before a test break.

To look up a code that isn't listed, find the brand in irdb (github.com/probonopd/irdb, in its codes folder). Each line
gives a protocol, device, subdevice, and function in decimal. Write the numbers in hexadecimal, two digits each, and
leave out a subdevice of -1. So MUTE,NEC1,4,-1,9 is nec:0x0409, and MUTE,NEC1,134,5,14 is necx:0x86050E. NECx2 is
samsung32, and Panasonic is kaseikyo. Sony always takes a subdevice, so Sony12,1,-1,20 is sony12:0x010014. irdb has its
own license, so keep its codes in your settings, not in Muter.

To learn one from the remote, use an infrared receiver on the Raspberry Pi: ir-ctl -d /dev/lirc1 -r -1 > mute.txt.
Then set codes = { mute = "raw:mute.txt" }. Raw files don't work with a network blaster.

Muter can't read the TV's state over infrared. Start unmuted. A missed command or a remote press can
reverse the mute toggle. Use ./muter show during a break. Automatic lowering needs volume feedback.
"""
import asyncio
import shutil
import tempfile
import urllib.parse
from pathlib import Path

from parts import Abilities, Driver, Sound, Uncertain

NATIVE = {"nec", "necx", "nec32", "sony12", "sony15", "sony20", "rc5", "rc5x_20", "rc5_sz", "rc6_0", "rc6_6a_20",
          "rc6_6a_24", "rc6_6a_32", "rc6_mce", "jvc", "sanyo", "sharp"}
GAP = 25000  # microseconds of dark before a code is repeated
NOT_INPUTS = {"about", "mute", "volume_up", "volume_down", "power", "power_on", "power_off", "input", "picture_off",
              "picture_on"}


def brands():
    """Code sets by brand, from Muter and from plug-ins."""
    from plugins import ir_brands
    return ir_brands()


def bits(value, count, msb=False):
    order = range(count - 1, -1, -1) if msb else range(count)
    return [(value >> i) & 1 for i in order]


def pulses(header, data, zero, one, unit):
    """Microseconds of light and dark in turn, starting and ending with light: a header, the data bits, and a last
    pulse."""
    durations = [n * unit for n in header]
    for bit in data:
        durations += [n * unit for n in (one if bit else zero)]
    return durations + [unit]


def encode(protocol, code):
    """(carrier in Hz, durations in microseconds) for the protocols that ir-ctl can't send itself. They follow the
    descriptions in IrpTransmogrifier's IrpProtocols.xml."""
    if protocol in ("samsung32", "pioneer"):
        if protocol == "samsung32":  # NECx2: NEC with a 4.5 ms header
            device, sub, function, header, carrier = code >> 16, (code >> 8) & 0xFF, code & 0xFF, (8, -8), 38000
        else:  # NEC's timing at 40 kHz
            device, function, header, carrier = code >> 8, code & 0xFF, (16, -8), 40000
            sub = 255 - device
        data = bits(device, 8) + bits(sub, 8) + bits(function, 8) + bits(~function & 0xFF, 8)
        return carrier, pulses(header, data, (1, -1), (1, -3), 564)
    if protocol == "kaseikyo":  # Panasonic: vendor 02 20, then device, subdevice, function, and their XOR
        device, sub, function = code >> 16, (code >> 8) & 0xFF, code & 0xFF
        data = [b for byte in (0x02, 0x20, device, sub, function, device ^ sub ^ function) for b in bits(byte, 8)]
        return 37000, pulses((8, -4), data, (1, -1), (1, -3), 432)
    if protocol == "rca":
        device, function = code >> 8, code & 0xFF
        data = (bits(device, 4, True) + bits(function, 8, True) + bits(~device & 0xF, 4, True)
                + bits(~function & 0xFF, 8, True))
        return 58000, pulses((8, -8), data, (1, -2), (1, -4), 460)
    if protocol == "mitsubishi":
        return 32600, pulses((), bits(code >> 8, 8) + bits(code & 0xFF, 8), (1, -3), (1, -7), 300)
    raise ValueError(f"unknown infrared protocol {protocol}")


def manchester(data, unit, one_rises):
    """Durations for Manchester-coded bits. Each bit is half dark and half light, or the other way around."""
    levels = []
    for bit, width in data:
        first, second = (0, 1) if bool(bit) == one_rises else (1, 0)
        levels += [first] * width + [second] * width
    return levels


def from_levels(levels, unit):
    """Durations from a list of units that are on (1) or off (0), starting and ending with light."""
    while levels and not levels[0]:
        levels = levels[1:]
    while levels and not levels[-1]:
        levels = levels[:-1]
    durations, last = [], None
    for level in levels:
        if level == last:
            durations[-1] += unit if level else -unit
        else:
            durations.append(unit if level else -unit)
            last = level
    return durations


def durations(protocol, code):
    """(carrier in Hz, durations in microseconds, light positive) for any protocol Muter can build: those in encode(),
    and those that ir-ctl sends itself, from the kernel's scancodes."""
    if protocol in ("nec", "necx", "nec32"):
        if protocol == "nec":
            address, command = code >> 8, code & 0xFF
            data = [address, ~address & 0xFF, command, ~command & 0xFF]
        elif protocol == "necx":
            data = [code >> 16, (code >> 8) & 0xFF, code & 0xFF, ~code & 0xFF]
        else:
            # Linux keeps each pair of NEC32 bytes in reverse order.
            data = [(code >> shift) & 0xFF for shift in (16, 24, 0, 8)]
        return 38000, pulses((16, -8), [b for byte in data for b in bits(byte, 8)], (1, -1), (1, -3), 562)
    if protocol in ("sony12", "sony15", "sony20"):
        device, sub, function = code >> 16, (code >> 8) & 0xFF, code & 0x7F
        data = bits(function, 7) + bits(device, {"sony12": 5, "sony15": 8, "sony20": 5}[protocol])
        if protocol == "sony20":
            data += bits(sub, 8)
        times = [2400, -600]
        for bit in data:
            times += [1200 if bit else 600, -600]
        return 40000, times[:-1]
    if protocol == "sharp":
        # As in v4l-utils' sharp_encode, the second frame inverts only the command and the flags.
        address = bits(code >> 8, 5)
        times = []
        for command, flags in ((code, 1), (~code, 2)):
            if times:
                times.append(-40000)
            for bit in address + bits(command, 8) + bits(flags, 2):
                times.extend((320, -1680 if bit else -680))
            times.append(320)
        return 38000, times
    if protocol == "jvc":
        address, command = code >> 8, code & 0xFF
        return 38000, pulses((16, -8), bits(address, 8) + bits(command, 8), (1, -1), (1, -3), 525)
    if protocol == "rc5":
        address, command = (code >> 8) & 0x1F, code & 0x7F
        data = [1, 0 if command & 0x40 else 1, 0] + bits(address, 5, True) + bits(command & 0x3F, 6, True)
        return 36000, from_levels(manchester([(b, 1) for b in data], 889, True), 889)
    if protocol == "rc6_0":
        address, command = (code >> 8) & 0xFF, code & 0xFF
        data = [(1, 1), (0, 1), (0, 1), (0, 1), (0, 2)]  # start, mode 0, and the toggle bit, which is twice as long
        data += [(b, 1) for b in bits(address, 8, True) + bits(command, 8, True)]
        return 36000, from_levels([1] * 6 + [0] * 2 + manchester(data, 444, False), 444)
    return encode(protocol, code)


def pulse_file(durations):
    return "".join(f"{'pulse' if i % 2 == 0 else 'space'} {abs(d)}\n" for i, d in enumerate(durations))


class IR(Driver):
    kind = "ir"
    about = "Any TV through an infrared LED or blaster, with a code table or learned codes"
    any_device = True

    @classmethod
    def offers(cls, model):
        first = model.lower().split()[0]
        return [(f"infrared, with {brand} codes: {codes['about']}", {"brand": brand})
                for brand, codes in brands().items() if brand == first or brand.startswith(f"{first}-")]

    @classmethod
    def setup(cls, asker, settings):
        if "brand" not in settings:
            known = sorted(brands())
            asker.say("Brands with codes for their TVs: " + ", ".join(known))
            brand = asker.text("Which one (Enter to use codes from its own remote)").lower()
            if brand in known:
                settings["brand"] = brand
            else:
                settings["codes"] = {"mute": "raw:mute.txt"}
                asker.note("Learn the mute code from the device's own remote, and save it as mute.txt, "
                           "or look it up in irdb")
        asker.note("The infrared codes are for TVs. For a soundbar or receiver, look them up in irdb, or learn them "
                   "from its remote. ./muter list ir explains how, and how to use a network "
                   "blaster")
        return settings

    def __init__(self, brand="", codes=(), device="/dev/lirc0", via="ir-ctl", host="", port=4998, output="1:1", name=""):
        self.device, self.via, self.host, self.port, self.output = device, via, host, int(port), output
        known = brands()
        if brand and brand not in known:
            raise ValueError(f"No infrared codes for {brand}: choose one of {', '.join(sorted(known))}, or give "
                             "codes yourself")
        self.codes = {k: v for k, v in known.get(brand, {}).items() if k != "about"}
        self.codes.update(codes)
        if not self.codes:
            raise ValueError("The ir driver needs a brand, or codes: see ir-codes.toml")
        for key, code in self.codes.items():
            self.check(key, code)
        if self.via not in ("ir-ctl", "globalcache", "tasmota"):
            raise ValueError(f"Infrared goes via ir-ctl, globalcache, or tasmota, not {self.via}")
        if self.via != "ir-ctl":
            if not self.host:
                raise ValueError(f"Infrared via {self.via} needs the blaster's host")
            for key, code in self.codes.items():
                protocol, _, value = code.partition(":")
                try:
                    durations(protocol, int(value, 0))
                except ValueError:
                    raise ValueError(f"{key} = {code} can only go through ir-ctl: give it as a protocol and number "
                                     "Muter can build, or learn it with the blaster's own tools") from None
        self.sent = 0
        self.name = name or f"the TV by infrared ({brand or 'own codes'})"
        inputs = frozenset(k for k in self.codes if k not in NOT_INPUTS)
        self.abilities = Abilities(
            sound=Sound(mute="toggle" if "mute" in self.codes else "",
                        steps={"volume_up", "volume_down"} <= set(self.codes), step_time=0.3),
            # Only with separate on and off codes, since Muter can't see the screen, and couldn't safely undo a flip.
            screen=dict(blank="panel" if {"picture_off", "picture_on"} <= set(self.codes) else "",
                            inputs=inputs))

    @staticmethod
    def check(key, code):
        protocol, _, value = str(code).partition(":")
        if protocol == "raw":
            return
        try:
            int(value, 0)
        except ValueError:
            raise ValueError(f"The infrared code for {key} should be protocol:number, such as nec:0x0409: {code}")
        if protocol not in NATIVE and protocol not in ("samsung32", "pioneer", "kaseikyo", "rca", "mitsubishi"):
            raise ValueError(f"Unknown infrared protocol in {key} = {code}")

    async def run_ctl(self, *arguments):
        if shutil.which("ir-ctl") is None:
            raise OSError("infrared needs ir-ctl: sudo apt install v4l-utils")
        process = await asyncio.create_subprocess_exec("ir-ctl", "-d", self.device, *arguments,
                                                       stdout=asyncio.subprocess.PIPE,
                                                       stderr=asyncio.subprocess.STDOUT)
        try:
            output, _ = await asyncio.wait_for(process.communicate(), 5)
        except asyncio.TimeoutError as error:
            process.kill()
            raise Uncertain("ir-ctl didn't finish") from error
        if process.returncode:
            raise OSError(f"ir-ctl failed: {output.decode(errors='replace').strip()[-200:]}")

    async def press(self, name):
        code = self.codes.get(name)
        if code is None:
            raise OSError(f"No infrared code for {name}")
        protocol, _, value = code.partition(":")
        count = 3 if protocol.startswith("sony") else 1  # Sony's remotes do this, and its TVs ignore fewer
        if self.via == "ir-ctl" and protocol == "raw":
            await self.run_ctl(f"--gap={GAP}", *["--send", value] * count)
        elif self.via == "ir-ctl" and protocol in NATIVE:
            await self.run_ctl(f"--gap={GAP}", *["-S", code] * count)
        else:
            carrier, times = durations(protocol, int(value, 0))
            times = (times + [-GAP]) * (count - 1) + times
            if self.via != "ir-ctl":
                await self.blast(carrier, times)
                return
            with tempfile.NamedTemporaryFile("w", suffix=".txt") as file:
                file.write(pulse_file(times))
                file.flush()
                await self.run_ctl(f"--carrier={carrier}", "--send", file.name)

    async def blast(self, carrier, times):
        """Sends one code through a blaster on the network."""
        from drivers.net import http, raise_unless
        host = self.host
        if self.via == "tasmota":
            raw = ",".join(str(abs(t)) for t in times)
            command = urllib.parse.quote(f"IRsend {carrier // 1000},{raw}")
            status, body = await http("GET", f"http://{host}/cm?cmnd={command}")
            raise_unless(status, f"infrared through {host}")
            if b"Error" in body or b"Unknown" in body:
                raise OSError(f"{host} refused the infrared code: {body[:100].decode(errors='replace')}")
            return
        self.sent = self.sent % 65535 + 1
        counts = ",".join(str(max(1, round(abs(t) * carrier / 1e6))) for t in times + [-50000])
        line = f"sendir,{self.output},{self.sent},{carrier},1,1,{counts}\r"
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, self.port), 3)
        except (OSError, asyncio.TimeoutError) as error:
            raise OSError(f"can't reach the Global Cache at {host}: {str(error) or 'no answer'}") from error
        try:
            writer.write(line.encode())
            await writer.drain()
            answer = (await asyncio.wait_for(reader.readuntil(b"\r"), 3)).decode(errors="replace").strip()
        except (asyncio.TimeoutError, asyncio.IncompleteReadError) as error:
            raise Uncertain(f"the Global Cache at {host} didn't answer") from error
        finally:
            writer.close()
        if not answer.startswith("completeir"):
            raise OSError(f"the Global Cache at {host} refused the code: {answer}")

    async def probe(self):
        if self.via != "ir-ctl":
            return self.abilities
        if not Path(self.device).exists():
            raise OSError(f"no infrared sender at {self.device}: see the setup in code/drivers/ir.py")
        return self.abilities

    async def toggle_mute(self):
        await self.press("mute")

    async def step_volume(self, steps, quiet=False):
        for done in range(abs(steps)):
            try:
                await self.press("volume_up" if steps > 0 else "volume_down")
            except Uncertain as error:
                raise Uncertain(str(error), steps=(done + 1) * (1 if steps > 0 else -1)) from error
            await asyncio.sleep(self.abilities.sound.step_time)
        return steps

    async def set_blank(self, on):
        await self.press("picture_off" if on else "picture_on")

    async def set_input(self, source):
        await self.press(source)
