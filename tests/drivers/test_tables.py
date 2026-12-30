"""Tests every table, and the devices that use tables, against pretend ones: older TVs, and receivers that are chatty,
silent, or binary."""
import asyncio
import unittest
from unittest.mock import Mock

from tests.pretend import Link, PretendSocket, make
import plugins
import settings
from drivers.table import TableError, check, checksum, driver
from parts import POLL, Uncertain
from sound import Wanted
from tv import TV


class TableTests(unittest.IsolatedAsyncioTestCase):
    async def test_amplifier_and_projector_mute_frames(self):
        for model, kind, on, off, query, yes, no in [
            ("H190", "hegel", b"-m.1\r", b"-m.0\r", b"-m.?\r", b"-m.1\r", b"-m.0\r"),
            ("CXA81", "cambridge-cxa", b"#01,04,1\r", b"#01,04,0\r", b"#01,03\r", b"#02,03,1\r", b"#02,03,0\r"),
            ("MH760", "benq-mh760", b"\r*mute=on#\r", b"\r*mute=off#\r", b"\r*mute=?#\r",
             b">*MUTE=ON#\r", b">*MUTE=OFF#\r"),
        ]:
            with self.subTest(model):
                self.assertIn(kind, plugins.suggest(model))
                device = make(kind, {"port": "/dev/null"} if kind == "cambridge-cxa" else {"host": "192.0.2.1"})
                device.link = Link([yes, yes, yes, no, no, no] if device.form.get("confirms") is False
                                   else [yes, yes, no, no])
                device.gap = 0
                await device.set_mute(True)
                self.assertTrue(await device.get_mute())
                await device.set_mute(False)
                self.assertFalse(await device.get_mute())
                self.assertEqual(list(dict.fromkeys(device.link.sent)), [on, query, off])

    async def test_adcom_write_only_with_handshake(self):
        amp = make("adcom-gfp915", {"port": "/dev/null"})
        self.assertEqual(amp.link.flow, "rtscts")
        self.assertFalse(amp.abilities.sound.reads_mute)
        amp.link = Link()
        self.assertIsNone(await amp.set_mute(True))
        self.assertIsNone(await amp.set_mute(False))
        self.assertEqual(amp.link.sent, [b"W 1 10 2\r", b"W 1 10 1\r"])

    def test_every_table_loads_and_frames_its_commands(self):
        for name in plugins.table_files():
            table = plugins.find("device", name).table
            with self.subTest(name):
                network = table["link"].get("kind") == "network"
                tv = driver(table)(host="192.0.2.1") if network else driver(table)(port="/dev/null")
                for key, command in table.get("commands", {}).items():
                    for part in command if isinstance(command, list) else [command]:
                        if isinstance(part, str):
                            tv.frame(part, level=5, text="Ads")
                for key, query in table.get("queries", {}).items():
                    tv.frame(query["send"])
                for _, (command, _) in tv.inputs().items():
                    for part in command if isinstance(command, list) else [command]:
                        if isinstance(part, str):
                            tv.frame(part)
                for part in ("pip", "split"):
                    for key, value in table.get(part, {}).items():
                        if key in ("ad", "small", "source_when", "shows"):
                            continue
                        for command in (value.values() if isinstance(value, dict) else [value]):
                            for piece in command if isinstance(command, list) else [command]:
                                if isinstance(piece, str):
                                    tv.frame(piece)
                self.assertTrue(table.get("sources"), "every table says where its commands came from")

    async def test_screen_and_input_tables_need_no_sound_commands(self):
        base = dict(name="Display", maker="Example", link={}, format={"after": "\r", "reply_end": "\r"})
        for extra in (dict(commands={"blank_on": "DARK", "blank_off": "LIGHT"}),
                      dict(queries={"input": {"send": "SOURCE?", "reply": "^SRC (.+)$"}})):
            table = dict(base, **extra)
            check(table)
            display = driver(table)(port="/dev/null")
            self.assertFalse(display.abilities.sound.mute)
            with self.assertRaisesRegex(ValueError, "can't mute"):
                TV(display)
            receiver = make("denon", {"host": "192.0.2.1"})
            if "queries" in extra:
                display.only_input = "hdmi1"
                display.link = Link([b"SRC HDMI1\r"])
                self.assertTrue(await TV([display, receiver]).matches_input())
            else:
                from screen import ScreenEffect
                unit = TV([display, receiver], screen=ScreenEffect("blank"))
                self.assertIs(unit.screen.device, display)
                self.assertIs(unit.sound[0], receiver)

    def test_checksums(self):
        samsung = bytes.fromhex("08 22 00 00 00 02")
        self.assertEqual(checksum("neg-sum", samsung), 0xD4)
        self.assertEqual(checksum("sum", bytes.fromhex("8C 00 06 03 01 01")), 0x97)  # Sony
        self.assertEqual(checksum("not-sum", bytes.fromhex("DF 80 70 F8 02 08 00")), 0x2E)  # Mitsubishi
        self.assertEqual(checksum("xor", bytes([1, 2, 4])), 7)

    def test_catches_mistakes_in_a_table(self):
        good = {"name": "x", "maker": "x", "link": {}, "format": {}, "commands": {"mute_on": "a", "mute_off": "b"}}
        check(good)
        for wrong, said in ((dict(good, colour=1), "unknown key colour"),
                            (dict(good, commands={"mute_on": "a", "volume_up": "u", "volume_down": "d"}), "go together"),
                            (dict(good, commands={"power_on": "a"}), "needs mute"),
                            (dict(good, queries={"mute": {"send": "a", "reply": "b"}}), "group"),
                            (dict(good, link={"parity": "strange"}), "parity"),
                            (dict(good, pip={"places": {"middle": "a"}, "off": "b"}), "places are")):
            with self.assertRaisesRegex(TableError, said):
                check(wrong)

    async def test_reads_replies(self):
        table = {"name": "LG", "maker": "LG", "link": {}, "fields": {"id": "01"},
                 "commands": {"mute_on": "ke {id} 00", "mute_off": "ke {id} 01"},
                 "format": {"after": "\r", "reply_end": "x", "done": r"\w \w\w OK.*", "refused": r"\w \w\w NG.*"},
                 "queries": {"volume": {"send": "kf {id} FF", "reply": r"OK([0-9A-F]{2})", "base": 16},
                             "mute": {"send": "ke {id} FF", "reply": r"OK(\d\d)", "on": "00"}}}
        check(table)
        tv = driver(table)(port="/dev/null")
        tv.link = Link([b"f 01 OK1Ax", b"e 01 OK00x", b"e 01 OK00x", b"e 01 NG01x"])
        self.assertEqual(await tv.get_volume(), 26)
        self.assertTrue(await tv.get_mute())
        self.assertTrue(await tv.set_mute(True))
        with self.assertRaises(OSError):
            await tv.set_mute(True)
        self.assertEqual(tv.link.sent[:2], [b"kf 01 FF\r", b"ke 01 FF\r"])
        self.assertEqual(tv.abilities.sound.reads_mute, POLL)

    async def test_hex_frames(self):
        table = {"name": "Samsung", "maker": "Samsung", "link": {}, "commands": {"mute_toggle": "08 22 02 00 00 00",
                 "volume": "08 22 01 00 00 {level:02X}"}, "volume": {"range": [0, 100]},
                 "format": {"kind": "hex", "checksum": "neg-sum", "reply_size": 3, "done": "03 0C F1",
                            "refused": "03 0C FF"}}
        check(table)
        tv = driver(table)(port="/dev/null")
        tv.link = Link([b"\x03\x0c\xf1", b"\x03\x0c\xf1"])
        await tv.toggle_mute()
        await tv.set_volume(20)
        self.assertEqual(tv.link.sent, [bytes.fromhex("08 22 02 00 00 00 D4"), bytes.fromhex("08 22 01 00 00 14 C1")])

    def test_suggests_tables_by_model(self):
        self.assertEqual(plugins.suggest("OLED65C2"), ["lg-webos", "lg-serial"])

    def test_unknown_kind_says_what_exists(self):
        with self.assertRaisesRegex(ValueError, "Did you mean"):
            make("samsun")


class OlderTVTests(unittest.IsolatedAsyncioTestCase):
    """The table features that older TVs need, each tested with a table that uses it."""

    def table_tv(self, name, replies, **settings):
        tv = make(name, {"port": "/dev/null", **settings})
        tv.link = Link(replies)
        return tv

    def test_reads_a_reply_that_gives_its_own_length(self):
        from drivers.links import SerialLink
        port = Mock()
        reply = bytes.fromhex("7F 60 80 41 01 05 4A")  # NEC: the fifth byte is the data's length
        port.read.side_effect = lambda n: [reply[:5], reply[5:]][port.read.call_count - 1]
        link = SerialLink("/dev/null")
        link.serial = port
        self.assertEqual(link.exchange(b"x", b"", 0, True, None, (4, 6)), reply)
        self.assertEqual([c.args[0] for c in port.read.call_args_list], [5, 2])

    async def test_nec_frames_and_replies(self):
        tv = self.table_tv("nec-plasma", [bytes.fromhex("3F 60 80 3E 00 FF"), bytes.fromhex("3B 60 80 3E 00 FF"),
                                          bytes.fromhex("7F 60 80 41 01 05 4A")])
        self.assertTrue(await tv.set_mute(True))
        with self.assertRaises(OSError):
            await tv.set_mute(True)  # not on this set
        self.assertEqual(await tv.get_input(), "pc 1")
        self.assertEqual(tv.link.sent[0], bytes.fromhex("9F 80 60 3E 00 BD"))

    async def test_mitsubishi_toggles_blind(self):
        tv = self.table_tv("mitsubishi-dlp", [bytes.fromhex("7F 70 80 F8 03 08 00 00 00")])
        await tv.toggle_mute()
        self.assertEqual(tv.link.sent, [bytes.fromhex("DF 80 70 F8 02 08 00 2E")])
        unit = TV(tv, Wanted())
        self.assertEqual(unit.sound[1], "blind")

    async def test_fujitsu_wraps_each_command_in_a_session_and_mutes_with_the_volume_flag(self):
        ok = b"@S\r"
        tv = self.table_tv("fujitsu-plasmavision", [ok, ok, b"@S14\r", ok, ok, ok, ok, ok])
        self.assertIs(type(tv).__name__, "Fujitsu")
        self.assertTrue(await tv.set_mute(True))
        self.assertEqual(tv.link.sent, [b"@G\r", b"%A0400\r", b"%A2280\r", b"@Q\r",
                                        b"@G\r", b"%A0400\r", b"%A2254\r", b"@Q\r"])
        tv.link = Link([ok, ok, b"@S54\r", ok])
        self.assertTrue(await tv.get_mute())
        tv.link = Link([ok, ok, b"@S54\r", ok])
        self.assertEqual(await tv.get_volume(), 0x14)
        self.assertEqual(tv.abilities.sound.mute, "set")

    async def test_invalid_feedback_does_not_authorize_a_restore(self):
        for kind, bad in [("lg-serial", b"e 02 OK00x"), ("lg-serial-2006", b"e 01 OKffx"),
                          ("sony-pro-serial", bytes.fromhex("70 00 02 FF 71")),
                          ("panasonic-pro", b"\x02ER401\x03"), ("sharp-aquos", b"9\r")]:
            with self.subTest(kind):
                with self.assertRaises(OSError):
                    await self.table_tv(kind, [bad]).get_mute()
        tv = self.table_tv("fujitsu-plasmavision", [b"@S\r", b"@S\r", b"@SFF\r", b"@S\r"])
        with self.assertRaises(OSError):
            await tv.set_mute(False)
        self.assertEqual(tv.link.sent, [b"@G\r", b"%A0400\r", b"%A2280\r", b"@Q\r"])

    async def test_sony_direct_mute_and_query_checksums(self):
        tv = self.table_tv("sony-pro-serial", [bytes.fromhex(data) for data in
                           ("70 00 70", "70 00 02 01 73", "70 00 70")])
        tv.gap = 0
        await tv.set_mute(True)
        self.assertTrue(await tv.get_mute())
        await tv.set_mute(False)
        self.assertEqual(tv.link.sent, [bytes.fromhex(data) for data in
                         ("8C 00 06 03 01 01 97", "83 00 06 FF FF 87", "8C 00 06 03 01 00 96")])

    async def test_lg_mute_value_can_be_flipped_in_the_settings(self):
        tv = self.table_tv("lg-serial", [b"e 01 OK00x"])
        await tv.set_mute(True)
        self.assertEqual(tv.link.sent, [b"ke 01 00\r"])
        tv = self.table_tv("lg-serial-2006", [b"e 05 OK01x", b"e 05 OK01x"], mute="01", unmute="00", id="05")
        await tv.set_mute(True)
        self.assertTrue(await tv.get_mute())
        self.assertEqual(tv.link.sent, [b"ke 05 01\r", b"ke 05 ff\r"])

    async def test_a_volume_outside_the_range_is_not_believed(self):
        tv = self.table_tv("nec-plasma", [bytes.fromhex("DF 60 80 0E 01 FF 00")])
        with self.assertRaisesRegex(OSError, "outside"):
            await tv.get_volume()

    async def test_sharp_goes_over_the_network_when_given_a_host(self):
        tv = make("sharp-aquos", {"host": "192.0.2.4"})
        self.assertEqual((tv.link.host, tv.link.port, tv.link.login), ("192.0.2.4", 10002, []))
        self.assertEqual(type(make("sharp-aquos", {"port": "/dev/null"}).link).__name__, "SerialLink")


class ReceiverTableTests(unittest.IsolatedAsyncioTestCase):
    """Receiver tables against pretend receivers on the network."""

    async def serve(self, answer, split=b"\r"):
        server = PretendSocket(answer, split)
        await server.start()
        self.addAsyncCleanup(server.close)
        return server

    async def test_denon_secondary_zone_ignores_main_zone(self):
        server = await self.serve(lambda line: [b"MUOFF\r", b"MV70\r", b"Z2MUON\r", b"Z242\r"])
        avr = make("denon", {"host": "127.0.0.1", "port": server.port, "mute": "Z2MU", "vol": "Z2"})
        self.addAsyncCleanup(avr.close)
        self.assertTrue(await avr.get_mute())
        self.assertEqual(await avr.get_volume(), 42)
        self.assertEqual(server.heard, [b"Z2MU?\r", b"Z2?\r"])

    def test_model_suggestions_exclude_unrelated_models(self):
        self.assertNotIn("jbl-ma", plugins.suggest("MA310"))
        self.assertIn("jbl-ma", plugins.suggest("MA7100HP"))
        self.assertNotIn("arcam-hda", plugins.suggest("SDP-40"))
        self.assertIn("arcam-hda", plugins.suggest("AVR850"))
        self.assertIn("arcam-450", plugins.suggest("AVR450"))

    async def test_a_chatty_denon(self):
        state = {"MU": "OFF", "MV": "50", "SI": "TV", "ZM": "ON"}

        def answer(line):
            text = line.decode().strip()
            if text.endswith("?"):
                key = text[:-1]
                news = [b"Z2MUOFF\r", b"Z245\r"]  # the receiver reports another change first
                extra = [b"MVMAX 98\r"] if key == "MV" else []
                return news + [f"{key}{state[key]}\r".encode()] + extra
            if text.startswith("MU"):
                state["MU"] = text[2:]
            elif text.startswith("MV") and text[2:].isdigit():
                state["MV"] = text[2:]
            elif text.startswith("SI"):
                state["SI"] = text[2:]
            return [f"{text[:2]}{state.get(text[:2], text[2:])}\r".encode(), b"MVMAX 98\r"]
        server = await self.serve(answer)
        avr = make("denon", {"host": "127.0.0.1", "port": server.port, "program_inputs": ["TV", "SAT/CBL"]})
        self.addAsyncCleanup(avr.close)
        self.assertTrue(avr.abilities.knows_playing)
        await avr.set_mute(True)
        self.assertTrue(await avr.get_mute())
        self.assertEqual(await avr.get_volume(), 50)
        await avr.set_volume(42)
        self.assertEqual(await avr.get_volume(), 42)
        self.assertTrue(await avr.plays_sound())
        state["SI"] = "MPLAY"
        self.assertFalse(await avr.plays_sound())
        state["ZM"] = "OFF"
        self.assertFalse(await avr.plays_sound())

    async def test_a_yamaha_that_doesnt_answer_commands(self):
        state = {"MUTE": "Off"}

        def answer(line):
            text = line.decode().strip()
            zone, _, rest = text.partition(":")
            function, _, value = rest.partition("=")
            if value == "?":
                return [b"@MAIN:MUTE=Off\r\n", f"{zone}:{function}={state.get(function, 'On')}\r\n".encode()]
            if state.get(function) == value:
                return []  # nothing changed, so it doesn't answer
            state[function] = value
            return [f"{zone}:{function}={value}\r\n".encode()]
        server = await self.serve(answer, b"\n")
        avr = make("yamaha-ynca", {"host": "127.0.0.1", "port": server.port, "zone": "ZONE2"})
        self.addAsyncCleanup(avr.close)
        started = asyncio.get_running_loop().time()
        await avr.set_mute(True)
        await avr.set_mute(True)  # already muted: no answer, and no waiting for one
        self.assertLess(asyncio.get_running_loop().time() - started, 0.5)
        self.assertTrue(await avr.get_mute())
        self.assertIn(b"@ZONE2:MUTE=On\r\n", server.heard)
        state["MUTE"] = "Att -20 dB"
        self.assertTrue(await avr.get_mute())

    async def test_an_answer_that_isnt_about_mute_doesnt_count(self):
        server = await self.serve(lambda line: [b"PWON\r", b"MUOFF\r"])  # it ignored the command
        avr = make("denon", {"host": "127.0.0.1", "port": server.port})
        self.addAsyncCleanup(avr.close)
        with self.assertRaises(Uncertain):
            await avr.set_mute(True)

    async def test_an_early_rotel(self):
        state = {"mute": "off"}

        def answer(line):
            text = line.decode().strip("!")
            if text.startswith("mute_"):
                state["mute"] = text[5:]
                return [f"mute={state['mute']}!".encode()]
            return [{"get_mute_status": f"mute={state['mute']}!", "get_volume": "volume=26!"}.get(text, "").encode()]
        server = await self.serve(answer, b"!")
        self.assertEqual(plugins.suggest("RA-1570"), ["rotel-early"])
        self.assertEqual(plugins.suggest("RA-1592"), ["rotel"])
        amp = make("rotel-early", {"host": "127.0.0.1", "port": server.port})
        self.addAsyncCleanup(amp.close)
        await amp.set_mute(True)
        self.assertTrue(await amp.get_mute())
        self.assertEqual(await amp.get_volume(), 26)

    async def test_a_jbl_in_binary(self):
        state = {0x07: 0, 0x06: 13}  # a volume of 13 is also the byte that ends each message

        def answer(data):
            if data[3] != 0xF0:
                state[data[1]] = data[3]
            return [start + bytes([0x23, data[1], 0x00, 0x01, state[data[1]], 0x0D])]
        for start in (b"\x02", b""):
            server = await self.serve(answer, None)
            avr = make("jbl-ma", {"host": "127.0.0.1", "port": server.port})
            self.addAsyncCleanup(avr.close)
            self.assertEqual(await avr.get_volume(), 13)
            for on in (True, False):
                await avr.set_mute(on)
                self.assertEqual(await avr.get_mute(), on)
            await avr.set_volume(40)
            self.assertEqual(await avr.get_volume(), 40)
            state[0x06] = 13

    async def test_an_arcam_in_binary(self):
        for kind, mute in (("arcam-hda", 0x1A), ("arcam-450", 0x77)):
            with self.subTest(kind):
                await self.check_arcam(kind, mute)

    async def check_arcam(self, kind, mute):
        state = {"muted": False, "volume": 40}

        def answer(data):
            code, value = data[2], data[4]
            if code == 0x08:  # the remote's codes
                state["muted"] = {mute: True, 0x78: False}.get(data[5], state["muted"])
                return [bytes([0x21, 0x01, 0x08, 0x00, 0x02, 0x10, data[5], 0x0D])]
            if code == 0x0E:
                return [bytes([0x21, 0x01, 0x0E, 0x00, 0x01, 0x00 if state["muted"] else 0x01, 0x0D])]
            if code == 0x0D:
                if value != 0xF0:
                    state["volume"] = value
                return [bytes([0x21, 0x01, 0x0D, 0x00, 0x01, state["volume"], 0x0D])]
            return []
        server = await self.serve(answer, None)  # whole messages: 0D is also the volume command
        avr = make(kind, {"host": "127.0.0.1", "port": server.port})
        self.addAsyncCleanup(avr.close)
        await avr.set_mute(True)
        self.assertTrue(await avr.get_mute())
        await avr.set_mute(False)
        self.assertFalse(await avr.get_mute())
        self.assertEqual(await avr.get_volume(), 40)
        await avr.set_volume(31)
        self.assertEqual(state["volume"], 31)
        self.assertIn(bytes([0x21, 0x01, 0x08, 0x02, 0x10, mute, 0x0D]), server.heard)

    async def test_russound_changes_only_its_room(self):
        state = {"mute": "OFF", "volume": "20", "status": "ON", "currentSource": "3"}

        def answer(line):
            line = line.decode().strip()
            if line.startswith("GET C[1].Z[4]."):
                key = line.rpartition(".")[2]
                return [b'N C[1].Z[2].mute="ON"\r\n', f'S C[1].Z[4].{key}="{state[key]}"\r\n'.encode()]
            event = line.removeprefix("EVENT C[1].Z[4]!")
            if event in ("ZoneMuteOn", "ZoneMuteOff"):
                state["mute"] = event.removeprefix("ZoneMute").upper()
            elif event.startswith("KeyPress Volume "):
                state["volume"] = event.split()[-1]
            else:
                return [b"E Invalid command\r\n"]
            return [b"S\r\n"]
        server = await self.serve(answer)
        room = make("russound", {"host": "127.0.0.1", "port": server.port, "zone": 4, "program_inputs": "3"})
        self.addAsyncCleanup(room.close)
        for on in (True, False):
            await room.set_mute(on)
            self.assertEqual(await room.get_mute(), on)
        await room.set_volume(12)
        self.assertEqual(await room.get_volume(), 12)
        self.assertTrue(await room.plays_sound())
        with self.assertRaisesRegex(OSError, "refused"):
            await room.send("EVENT C[1].Z[4]!Nonsense")
