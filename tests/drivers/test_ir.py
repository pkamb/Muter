"""Tests for infrared, from the Raspberry Pi's own LED and from blasters."""
import unittest
import urllib.parse
from pathlib import Path

from tests.pretend import PretendWeb, PretendSocket, make
from parts import MUTE
from tv import TV
from sound import Wanted


class IRTests(unittest.IsolatedAsyncioTestCase):
    def make(self, settings):
        tv = make("ir", settings)
        tv.ran = []

        async def run_ctl(*arguments):
            sent = [a for a in arguments]
            if "--send" in arguments:
                path = arguments[arguments.index("--send") + 1]
                if Path(path).exists():
                    sent.append(Path(path).read_text().splitlines()[:2])
            tv.ran.append(sent)
        tv.run_ctl = run_ctl
        return tv

    def test_every_stock_remote_can_be_encoded_for_a_blaster(self):
        from drivers.ir import brands, durations
        for brand in brands():
            with self.subTest(brand):
                tv = self.make({"brand": brand, "via": "tasmota", "host": "localhost"})
                for code in tv.codes.values():
                    protocol, value = code.split(":")
                    carrier, times = durations(protocol, int(value, 0))
                    self.assertGreater(carrier, 0)
                    self.assertEqual(len(times) % 2, 1)
                    self.assertTrue(all(t > 0 if i % 2 == 0 else t < 0 for i, t in enumerate(times)))

    def test_sharp_and_nec32_follow_linux_scancode_layout(self):
        from drivers.ir import durations

        def decode(spaces):
            return sum((abs(space) > 1000) << i for i, space in enumerate(spaces))

        carrier, times = durations("sharp", 0x0117)
        self.assertEqual((carrier, len(times), times[31]), (38000, 63, -40000))
        self.assertEqual(decode(times[1:31:2]), 1 | (0x17 << 5) | (1 << 13))
        self.assertEqual(decode(times[33::2]), 1 | (0xE8 << 5) | (2 << 13))
        _, times = durations("nec32", 0x12345678)
        self.assertEqual(decode(times[3::2]), 0x56781234)

    async def test_sends_codes_ir_ctl_knows(self):
        tv = self.make({"brand": "lg"})
        await tv.toggle_mute()
        await tv.step_volume(2)
        self.assertEqual([ran[1:] for ran in tv.ran],
                         [["-S", "nec:0x0409"], ["-S", "nec:0x0402"], ["-S", "nec:0x0402"]])

    async def test_sends_sony_codes_three_times(self):
        tv = self.make({"brand": "sony"})
        await tv.toggle_mute()
        self.assertEqual(tv.ran, [["--gap=25000"] + ["-S", tv.codes["mute"]] * 3])

    async def test_makes_pulses_for_the_rest(self):
        tv = self.make({"brand": "samsung"})
        await tv.toggle_mute()
        carrier, send, path, first = tv.ran[0]
        self.assertEqual((carrier, send, first), ("--carrier=38000", "--send", ["pulse 4512", "space 4512"]))

    def test_samsung_panasonic_and_rca_match_their_remotes(self):
        from drivers.ir import encode

        def read(durations, count, long_space, msb=True):
            spaces = [abs(d) > long_space for d in durations[2:-1][1::2]][:count]
            return [int(b) for b in spaces]
        _, durations = encode("samsung32", 0x070702)
        self.assertEqual(int("".join(map(str, read(durations, 32, 600))), 2), 0xE0E040BF)
        _, durations = encode("kaseikyo", 0x80003D)
        sent = read(durations, 48, 500)
        self.assertEqual(bytes(sum(b << i for i, b in enumerate(sent[k:k + 8])) for k in range(0, 48, 8)),
                         bytes.fromhex("0220 8000 3DBD"))
        _, durations = encode("rca", 0xF2A)
        self.assertEqual(int("".join(map(str, read(durations, 24, 1000))), 2), 0xF2A0D5)

    def test_its_name(self):
        self.assertEqual(make("ir", {"brand": "sony"}).name, "the TV by infrared (sony)")
        self.assertEqual(make("ir", {"brand": "sony", "name": "the den TV"}).name, "the den TV")

    async def test_codes_add_to_a_brand(self):
        tv = self.make({"brand": "vizio", "codes": {"hdmi4": "nec:0x0484"}})
        self.assertIn("hdmi4", tv.abilities.screen["inputs"])
        await tv.set_input("hdmi4")
        self.assertEqual(tv.ran[0][1:], ["-S", "nec:0x0484"])

    def test_mute_is_blind_and_no_blank_from_a_flip(self):
        tv = make("ir", {"brand": "sony"})
        self.assertEqual(TV(tv, Wanted(sound=MUTE)).sound[1], "blind")
        self.assertEqual(tv.abilities.screen["blank"], "")

    def test_says_whats_wrong(self):
        with self.assertRaisesRegex(ValueError, "choose one of"):
            make("ir", {"brand": "nobody"})
        with self.assertRaisesRegex(ValueError, "protocol:number"):
            make("ir", {"codes": {"mute": "nec:mute"}})

    def test_every_brands_codes_read(self):
        from drivers.ir import brands
        for brand in brands():
            with self.subTest(brand):
                tv = make("ir", {"brand": brand})
                self.assertEqual(tv.abilities.sound.mute, "toggle")
                self.assertTrue(tv.abilities.sound.steps)


class BlasterTests(unittest.IsolatedAsyncioTestCase):
    async def test_sends_through_a_global_cache(self):
        server = PretendSocket(lambda line: [b"completeir,1:1," + line.split(b",")[2] + b"\r"], b"\r")
        await server.start()
        self.addAsyncCleanup(server.close)
        ir = make("ir", {"brand": "lg", "via": "globalcache", "host": "127.0.0.1", "port": server.port})
        await ir.toggle_mute()
        line = server.heard[0].decode().strip().split(",")
        self.assertEqual(line[:6], ["sendir", "1:1", "1", "38000", "1", "1"])
        self.assertEqual(line[6:8], ["342", "171"])  # NEC's 9 ms and 4.5 ms, in 38 kHz periods
        self.assertEqual(len(line) - 6, 68)  # 67 light and dark, and a gap after

    async def test_sends_through_tasmota(self):
        web = PretendWeb({("GET", "/cm"): lambda query: (200, '{"IRSend":"Done"}')})
        self.addCleanup(web.close)
        ir = make("ir", {"brand": "sony", "via": "tasmota", "host": f"127.0.0.1:{web.port}"})
        await ir.step_volume(-1)
        query = urllib.parse.unquote(web.heard[0][1].split("?", 1)[1])
        self.assertTrue(query.startswith("cmnd=IRsend 40,2400,600,"), query)
        self.assertEqual(query.count("2400,"), 3)  # Sony TVs want each code three times

    def test_learned_files_need_ir_ctl(self):
        with self.assertRaisesRegex(ValueError, "only go through ir-ctl"):
            make("ir", {"codes": {"mute": "raw:mute.txt"}, "via": "tasmota", "host": "10.0.0.5"})
