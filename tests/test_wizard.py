"""Tests the setup questions with scripted answers, and the settings they write."""
import contextlib
import io
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import settings
from controls import key
from audio_input import line
from parts import Abilities
import wizard
from drivers.discover import Found


def answers(said, *replies):
    """Gives these answers in turn. ("pick", "text") picks the last option that starts with text."""
    replies = list(replies)

    def ask(question):
        reply = replies.pop(0)
        if isinstance(reply, tuple):
            options = [line.strip() for line in said if line.startswith("  ") and line.strip()[:1].isdigit()]
            return next(o.split(".")[0] for o in reversed(options) if o.split(". ", 1)[1].startswith(reply[1]))
        return reply
    return ask


class WizardTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.path = self.folder / "settings.toml"
        self.said = []

    def tearDown(self):
        import shutil
        shutil.rmtree(self.folder)

    def run_wizard(self, found, *replies):
        w = wizard.Wizard(answers(self.said, *replies), self.said.append, found)
        top, devices = w.run()
        self.assertTrue(w.save(self.path, top, devices))
        with self.path.open("rb") as file:
            return tomllib.load(file)

    def test_plugin_choices_and_text_fields(self):
        from parts import Control, AudioInput
        from plugins import Plugin

        class Cable(AudioInput):
            kind, about = "cable", "my cable"
            setup_fields = {"port": "Which port?"}

        class Remote(Control):
            kind, about = "remote", "my remote"
            setup_fields = {"key": "Which key?"}

        plugin = Plugin("demo", "local", parts=[Cable, Remote])
        w = wizard.Wizard(answers(self.said, ("pick", "my cable"), "usb", ("pick", "my remote"), "play"),
                          self.said.append)
        with patch("plugins.plugins", return_value=[plugin]):
            audio_input = w.audio_input()
            self.assertEqual(audio_input, {"kind": "cable", "port": "usb"})
            self.assertEqual(w.turning_on(audio_input), {"control": {"kind": "remote", "key": "play"}})

    def test_a_plug_in_asks_its_own_questions(self):
        from parts import Driver
        from plugins import Plugin

        class Acme(Driver):
            kind, about, requires = "acme", "Acme bars", ("acme-lib",)

            @classmethod
            def offers(cls, model):
                return [("an Acme bar with a clock", {"clock": True})] if model.startswith("AC-") else []

            @classmethod
            def setup(cls, asker, settings):
                settings["zone"] = ["main", "den"][asker.choose("Which zone?", ["the main one", "the den's"])]
                asker.note("Turn on its network control")
                return settings

        w = wizard.Wizard(answers(self.said, "AC-12", ("pick", "an Acme bar"), "2"), self.said.append)
        with patch("plugins.plugins", return_value=[Plugin("demo", "local", parts=[Acme])]):
            self.assertEqual(w.by_model("the soundbar"), {"kind": "acme", "clock": True, "zone": "den"})
        self.assertEqual(w.notes, ["The [[device]] of kind 'acme' needs acme-lib: .venv/bin/pip install acme-lib",
                                   "./muter list acme    Check what to connect or enable on this device.",
                                   "Turn on its network control"])

    def test_a_cable_and_a_button(self):
        w = wizard.Wizard(answers(self.said, "3", "2", "1", "", "y"), self.said.append)
        pressed = {"device": "/dev/input/by-id/usb-remote-event-kbd", "key": 28}
        with patch.object(line, "cards", return_value=[("Other", "Another sound card"), ("Device", "USB sound card")]), \
                patch.object(line, "channels", return_value=1), \
                patch.object(key, "learn", side_effect=[None, pressed]):
            audio_input = w.audio_input()
            sections = {"audio_input": audio_input} | w.turning_on(audio_input)
        self.assertTrue(w.save(self.path, {}, [{"kind": "cec"}], sections))
        chosen = settings.read(self.path)
        self.assertEqual(chosen.audio_input, {"kind": "line", "card": "Device"})
        self.assertEqual([b.key for b in chosen.make_controls(chosen.make_audio_input())], [28])
        self.assertEqual(chosen.make_on_off(chosen.make_audio_input()).turn_on, "control")
        self.assertIn("one channel", self.path.read_text())

    def test_blank_audio_choice_reprompts_and_wired_setup_needs_no_speakers(self):
        w = wizard.Wizard(answers(self.said, "", ("pick", "through optical"), "1", ("pick", "only commands")),
                          self.said.append)
        with patch.object(line, "cards", return_value=[("USB", "Recording input")]):
            audio_input = w.audio_input()
        self.assertEqual(audio_input, {"kind": "line", "card": "USB"})
        self.assertEqual(w.turning_on(audio_input), {})
        self.assertFalse(any("setup-" in note for note in w.notes))

    def test_a_model_the_search_did_not_find(self):
        """The TV over the network comes first, unless a serial adapter is plugged in."""
        adapter = Found("", "FTDI", "serial", settings={"port": "/dev/ttyUSB0"})
        for found, first in (([], "lg-webos"), ([adapter], "lg-serial")):
            self.said.clear()
            w = wizard.Wizard(answers(self.said, "LG OLED65C3", "1", "192.0.2.10" if first == "lg-webos" else "1"),
                              self.said.append, found)
            self.assertEqual(w.by_model("the TV", {"tv"})["kind"], first)
        for model, kinds in (("TCL", ("roku", "google-tv")), ("Unheard Of 55", ("roku", "google-tv")),
                             ("Epson", ("pjlink",))):
            self.said.clear()
            w = wizard.Wizard(answers(self.said, model, ("pick", "Try another"), ""), self.said.append)
            self.assertIsNone(w.by_model("the TV", {"tv", "projector"}))
            offered = [line.split(". ", 1)[1].split(":")[0] for line in self.said if line.startswith("  ")]
            self.assertEqual(tuple(offered[:len(kinds)]), kinds)
            self.assertIn("cec", offered)

    def test_model_choices_show_confidence_and_skip_guessed_commands(self):
        adapter = Found("", "FTDI", "serial", settings={"port": "/dev/ttyUSB0"})
        w = wizard.Wizard(answers(self.said, "TX-P50VT30", ("pick", "Try another"), ""), self.said.append, [adapter])
        self.assertIsNone(w.by_model("the TV", {"tv"}))
        self.assertNotIn("panasonic-viera-serial", str(self.said))
        self.assertIn("[untested]", str(self.said))
        with self.assertRaisesRegex(ValueError, "guessed commands"):
            settings.Settings(devices=[{"kind": "panasonic-viera-serial", "port": "/dev/null"}]).drivers()

    def test_homepods_go_through_apple_tv(self):
        found = Found("apple-tv", "Den", "mDNS", "box", {"host": "192.0.2.20"}, host="192.0.2.20")
        written = self.run_wizard([found], ("pick", "HomePods"), "1", "", "", "1")
        self.assertEqual(written["device"], [{"kind": "apple-tv", "host": "192.0.2.20", "jobs": ["sound", "program"]}])

    def test_which_apps(self):
        tv = [{"kind": "sony", "host": "192.0.2.10"}]
        for knows, typed, apps, note in (
                (False, ["1"], None, ""), (False, ["2", "Sports", ""], {"include": ["Sports"]}, "never mute"),
                (False, ["2", "Sports", "y"], None, ""), (True, ["3", "Plex"], {"exclude": ["Plex"]}, ""),
                (False, ["3", "Plex", ""], {"exclude": ["Plex"]}, "all of them")):
            w = wizard.Wizard(answers(self.said, *typed), self.said.append)
            w.knows_program, devices = knows, [dict(d) for d in tv]
            self.assertEqual(w.apps(devices), {"apps": apps} if apps else {})
            self.assertTrue(any(note in n for n in w.notes) if note else not w.notes, (typed, w.notes))
            self.assertEqual(devices, tv)
        self.path.unlink(missing_ok=True)
        self.assertTrue(w.save(self.path, {}, devices, {"apps": {"include": ["YouTube TV", "MLB"]}}))
        self.assertEqual(settings.read(self.path).include_apps, ("YouTube TV", "MLB"))

    def test_app_source_is_optional_and_independent_of_the_audio_input(self):
        def found(kind, host):
            return Found(kind, "Den", "mDNS", "box", {"host": host}, host=host)

        tv = found("roku", "192.0.2.10")
        boxes = [tv, found("apple-tv", "192.0.2.20"), found("google-tv", "192.0.2.30")]
        for choice, source in (("", None), ("2", boxes[1]), ("3", boxes[2])):
            w = wizard.Wizard(answers(self.said, "2", "YouTube TV, MLB", choice), self.said.append, boxes)
            devices = [tv.device()]
            w.knows_program = True
            self.assertEqual(w.apps(devices), {"apps": {"include": ["YouTube TV", "MLB"]}})
            if source:
                self.assertEqual(devices[0]["jobs"], ["sound", "screen"])
                self.assertEqual(devices[1]["kind"], source.kind)
                self.assertEqual(devices[1]["host"], source.host)
                self.assertEqual(devices[1]["jobs"], ["program"])
            else:
                self.assertEqual(devices, [tv.device()])
                self.assertEqual(w.notes, [])

    def test_what_turns_it_on(self):
        for kind, typed, sections, note in (
                ("airplay", [""], {}, ""), ("line", ["1", "n"], {}, "./muter key"),
                ("airplay", [("pick", "only commands")], {"on_off": {"turn_on": "control"}}, ""),
                ("bluetooth", [("pick", "switch in Apple"), "n"],
                 {"control": {"kind": "homekit"}, "on_off": {"turn_on": "control"}}, "HomeKit Device"),
                ("airplay", [("pick", "switch in Apple"), ""], {"control": {"kind": "homekit"}}, "iPhone"),
                ("line", [("pick", "choosing Muter as an AirPlay")], {"control": {"kind": "airplay"}}, "setup-airplay.sh"),
                ("line", [("pick", "choosing Muter as a Blue")], {"control": {"kind": "bluetooth"}}, "setup-bluetooth.sh"),
                ("line", [("pick", "switch in Apple")], {"control": {"kind": "homekit"}}, "iPhone"),
                ("line", [("pick", "only commands")], {}, ""),
                ("line", [("pick", "nothing: always on")], {"on_off": {"turn_on": "always"}}, "")):
            w = wizard.Wizard(answers(self.said, *typed), self.said.append)
            self.assertEqual(w.turning_on({"kind": kind}), sections)
            self.assertTrue(any(note in n for n in w.notes) if note else not w.notes, (typed, w.notes))

    def test_a_serial_tv_with_its_own_speakers(self):
        self.enterContext(patch.dict(sys.modules, serial=object()))
        port = Found("", "FTDI FT232R at /dev/ttyUSB0", "serial", settings={"port": "/dev/ttyUSB0"})
        written = self.run_wizard(
            [port],
            "1",          # the TV's own speakers
            "1",          # the TV's remote
            "",           # no headphones
            "TH-65PB2",   # not found, so by model
            ("pick", "panasonic-pro:"),
            "1",          # the serial port found
            "1",          # mute
            ("pick", "the ad in a small picture"),  # pip
            ("pick", "hdmi"))  # where Muter's picture comes in
        self.assertEqual(written["device"], [{"kind": "panasonic-pro", "port": "/dev/ttyUSB0"}])
        self.assertEqual((written["sound"], written["screen"]), ("mute", {"kind": "pip", "muter_input": "hdmi"}))
        unit = settings.read(self.path).tv()
        self.assertEqual(unit.screen.how, "pip")
        self.assertEqual(unit.sound[1], "set")

    def test_only_supported_screen_choices_and_a_safe_return_input(self):
        w = wizard.Wizard(answers(self.said, "2", "2", "1"), self.said.append)
        tv = Mock(only_input="", abilities=Abilities(screen=dict(inputs=frozenset({"hdmi1", "hdmi2"}))))
        self.assertEqual(w.screen(tv), {"kind": "switch", "muter_input": "hdmi2", "usual_input": "hdmi1"})
        self.assertFalse(any("small picture" in line or "Frame" in line for line in self.said))
        w = wizard.Wizard(answers(self.said, ("pick", "show art"), "2"), self.said.append)
        tv = Mock(only_input="", abilities=Abilities(screen=dict(inputs=frozenset({"art", "hdmi1", "hdmi2"}))))
        self.assertEqual(w.screen(tv), {"kind": "switch", "show": "art", "usual_input": "hdmi2"})

    def test_only_the_device_that_selects_the_input_is_restricted(self):
        receiver = Found("denon", "AVR", "SSDP", "audio", {"host": "192.0.2.1"})
        tv = Found("sony", "Screen", "SSDP", "tv", {"host": "192.0.2.2"})
        w = wizard.Wizard(answers(self.said, "3", "2", "1", "", "y", "1", "1",
                                  ("pick", "the Sony TV"), "hdmi2", "1"), self.said.append, [receiver, tv])
        top, devices = w.run(separate=True)
        unit = settings.Settings(devices=devices).tv()
        self.assertEqual(unit.input_device.kind, "sony")
        self.assertEqual(unit.only_input, "hdmi2")
        self.assertEqual(unit.sound[0].kind, "denon")
        self.assertNotIn("screen", top)
        self.assertFalse(any("switch the TV" in line for line in self.said))

    def test_without_an_input_match_a_box_defaults_to_manual_control(self):
        for source in ({"kind": "line", "card": "USB"}, {"kind": "airplay"}, {"kind": "bluetooth"}):
            said = []
            w = wizard.Wizard(answers(said, ""), said.append)
            config = settings.Settings(audio_input=source, **w.turning_on(source, separate=True))
            switch = config.make_on_off(config.make_audio_input())
            self.assertEqual(switch.turn_on, "control")
            switch.hear(1)
            self.assertFalse(switch.on)
            self.assertFalse(any("always on" in line for line in said))
            self.assertIn("before switching away", str(w.notes))

    def test_speaker_activation_for_a_box_requires_a_choice_or_an_input_restriction(self):
        for kind in ("airplay", "bluetooth"):
            for only_input, reply in (("", ("pick", "choosing Muter as a speaker")), ("hdmi1", "")):
                said = []
                w = wizard.Wizard(answers(said, reply), said.append)
                source = {"kind": kind}
                sections = w.turning_on(source, separate=True, only_input=only_input)
                config = settings.Settings(audio_input=source, **sections)
                self.assertEqual(config.make_on_off(config.make_audio_input()).turn_on, "speaker")

    def test_serial_input_restriction_before_installing_pyserial(self):
        adapter = Found("", "USB adapter", "serial", settings={"port": "/dev/ttyUSB0"})
        w = wizard.Wizard(answers(self.said, "1", "1", "", "LG OLED65C3", ("pick", "lg-serial:"),
                                  "1", "1", "2", "hdmi2", "1"), self.said.append, [adapter])
        with patch("plugins.missing", side_effect=lambda part: list(part.requires)):
            top, devices = w.run(separate=True)
            self.assertEqual(devices[0]["only_input"], "hdmi2")
            self.assertIn("pyserial", str(w.notes))
            with self.assertRaisesRegex(ValueError, "pyserial"):
                settings.Settings(devices=devices).drivers()

    def test_a_receiver_found_on_the_network(self):
        receiver = Found("denon", "Living Room", "SSDP", "audio", {"host": "10.0.0.31"}, host="10.0.0.31")
        tv = Found("sony", "BRAVIA", "SSDP", "tv", {"host": "10.0.0.20"},
                   "set Remote start and IP control on", "10.0.0.20")
        written = self.run_wizard(
            [receiver, tv],
            "3",   # a receiver
            "2",   # the receiver's remote
            "1",   # the Denon
            "y",   # headphones too
            "y",   # connect to the TV too
            "1",   # the Sony
            "2",   # lower
            "50%",
            "1")   # leave the screen
        self.assertEqual(written["device"][0], {"kind": "denon", "host": "10.0.0.31", "jobs": ["sound"]})
        self.assertEqual(written["device"][1], {"kind": "sony", "host": "10.0.0.20", "jobs": ["screen", "program"]})
        self.assertEqual(written["lower"], "50%")
        self.assertIn("optical", self.path.read_text())
        self.assertEqual(settings.read(self.path).tv().sound[0].kind, "denon")

    def test_a_soundbar_it_cant_reach_goes_through_the_tv(self):
        written = self.run_wizard(
            [],
            "2",                  # a soundbar
            "1",                  # the TV's remote
            "",                   # the soundbar's model: skipped
            "y",                  # verified the TV itself mutes the bar
            "",                   # no headphones
            "Samsung",            # the TV's brand
            ("pick", "samsung:"),
            "10.0.0.9",
            "1",                  # mute
            "1")                  # leave the screen
        self.assertEqual(written["device"], [{"kind": "samsung", "host": "10.0.0.9"}])
        self.assertIn("TV command also silences the soundbar", self.path.read_text())

    def test_tv_remote_alone_does_not_establish_control_of_external_audio(self):
        w = wizard.Wizard(answers(self.said, "2", "1", "", ""), self.said.append)
        self.assertEqual(w.run(), ({}, None))

    def test_external_sound_and_app_source_keep_their_own_jobs(self):
        tv = Found("sony", "Screen", "SSDP", "tv", {"host": "192.0.2.10"}, host="192.0.2.10")
        box = Found("roku", "Player", "SSDP", "box", {"host": "192.0.2.11"}, host="192.0.2.11")
        w = wizard.Wizard(answers(self.said, "2", "2", "Vizio", ("pick", "infrared, with vizio codes"),
                                  "", "y", "1", "1", "1", "y", "2", "Sports", "2"), self.said.append,
                          [tv, box])
        top, devices = w.run()
        self.assertTrue(w.apps(devices))
        self.assertEqual([d["jobs"] for d in devices], [["sound"], ["screen"], ["program"]])
        unit = settings.Settings(devices=devices).tv()
        self.assertEqual((unit.sound[0].kind, unit.sound[1]), ("ir", "blind"))
        self.assertTrue(any("only toggles" in line for line in self.said))

    def test_a_soundbar_by_infrared(self):
        written = self.run_wizard(
            [],
            "2", "2",             # a soundbar, with its own remote
            "Vizio",              # its brand
            ("pick", "infrared, with vizio codes"),
            "",                   # no headphones
            "",                   # the TV: skipped
            "1", "y")
        self.assertEqual(written["device"], [{"kind": "ir", "brand": "vizio", "jobs": ["sound"]}])

    def test_lowering_by_remote_without_volume_feedback_stops_setup(self):
        w = wizard.Wizard(answers(self.said, "2", "2", "Vizio", ("pick", "infrared, with vizio codes"),
                                  "", "", "2", "10 steps"), self.said.append)
        self.assertEqual(w.run(), ({}, None))
        self.assertIn("report the level", self.said[-1])

    def test_declining_a_blind_toggle_stops_setup(self):
        w = wizard.Wizard(answers(self.said, "2", "2", "Vizio", ("pick", "infrared, with vizio codes"),
                                  "", "", "1", "n"), self.said.append)
        self.assertEqual(w.run(), ({}, None))
        self.assertTrue(any("only toggles" in line for line in self.said))

    def test_keeps_the_old_settings(self):
        self.path.write_text('[[device]]\nkind = "cec"\n')
        w = wizard.Wizard(answers(self.said, "y"), self.said.append)
        w.save(self.path, {}, [{"kind": "roku", "host": "10.0.0.5"}])
        self.assertIn('kind = "cec"', (self.folder / "settings.toml.bak").read_text())

    def test_only_you_can_read_the_settings(self):
        """They can hold a password, and others may have been able to read the old file."""
        self.path.write_text('[[device]]\nkind = "pjlink"\npassword = "abc"\n')
        self.path.chmod(0o644)
        w = wizard.Wizard(answers(self.said, "y"), self.said.append)
        w.save(self.path, {}, [{"kind": "roku", "host": "10.0.0.5"}])
        for name in ("settings.toml", "settings.toml.bak"):
            self.assertEqual((self.folder / name).stat().st_mode & 0o777, 0o600, name)


class SetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_driver_package_leaves_steps_for_after_installation(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "settings.toml"
        found = Found("lg-webos", "Screen", "SSDP", "tv", {"host": "192.0.2.1"})
        # AirPlay, TV speakers, no screen change, only in one app.
        typed = iter(["1", "", "1", "1", "", "1", "1", "1", "2", "Sports", ""])
        with (patch("wizard.discover.everything", AsyncMock(return_value=[found])),
              patch("wizard.shutil.which", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out,
              patch("plugins.missing", side_effect=lambda part: list(part.requires)),
              patch("tryout.pair", AsyncMock()) as pair, patch("tryout.try_break", AsyncMock()) as tried):
            self.assertTrue(await wizard.setup(path, lambda q: next(typed)))
        config = settings.read(path)
        self.assertEqual(config.devices[0]["kind"], "lg-webos")
        self.assertEqual(config.include_apps, ("Sports",))
        self.assertNotIn("None of these devices", out.getvalue())
        steps = out.getvalue().split("Next steps")[-1]
        self.assertEqual(steps.count("pip install aiowebostv"), 1)
        self.assertIn("./muter plan", steps)
        self.assertIn("./muter check", steps)
        pair.assert_not_called()
        tried.assert_not_called()

    async def test_wired_box_can_start_automatically_only_on_the_chosen_input(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "settings.toml"
        receiver = Found("denon", "AVR", "SSDP", "audio", {"host": "192.0.2.1"})
        # USB audio, independent box, receiver, mute, restrict to cable, every app, automatic.
        typed = iter(["3", "1", "y", "3", "2", "1", "", "", "1", "2", "SAT/CBL", "1", "6", ""])
        with (patch("wizard.discover.everything", AsyncMock(return_value=[receiver])),
              patch("wizard.shutil.which", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out,
              patch.object(line, "cards", return_value=[("USB", "Wired input")]),
              patch.object(line, "channels", return_value=2),
              patch("tryout.pair", AsyncMock()) as pair, patch("tryout.try_break", AsyncMock()) as tried):
            self.assertTrue(await wizard.setup(path, lambda q: next(typed)))
        config = settings.read(path)
        self.assertEqual(config.tv().only_input, "sat/cbl")
        self.assertTrue(config.make_on_off(config.make_audio_input()).on)
        steps = out.getvalue().split("Next steps")[-1]
        self.assertIn("Detection starts on", steps)
        self.assertIn("matched' on SAT/CBL", steps)
        self.assertNotIn("setup-airplay", steps)
        self.assertNotIn("./muter pair", steps)
        commands = ["./muter plan", "./muter check", "./muter listen", "./muter try 15", "./muter status"]
        positions = [steps.index(command) for command in commands]
        self.assertEqual(positions, sorted(positions))
        pair.assert_not_called()
        tried.assert_not_called()

    async def test_ends_by_pairing_and_trying_it(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        found = Found("lg-netcast", "Den", "SSDP", "tv", {"host": "10.0.0.9"}, host="10.0.0.9")

        def ask(question):
            if question == "Number: ":
                return "1"  # explicitly choose AirPlay
            if "already exists" in question:
                return "y"
            return "y" if question.startswith(("\nPair with", "\nTry a 7-second", "Did the sound")) else ""

        with patch("wizard.discover.everything", AsyncMock(return_value=[found])), \
                patch("wizard.shutil.which", return_value=None), contextlib.redirect_stdout(io.StringIO()), \
                patch("tryout.pair", AsyncMock()) as pair, patch("tryout.try_break", AsyncMock()) as tried:
            (folder / "settings.toml").write_text('name = "Muter Den"\n')
            self.assertTrue(await wizard.setup(folder / "settings.toml", ask))
        self.assertEqual([thing.kind for thing in pair.await_args[0][0]], ["lg-netcast"])
        self.assertEqual(tried.await_args[0][0].devices[0].host, "10.0.0.9")
        self.assertEqual(tried.await_args.args[1], 7)
        self.assertEqual(tried.await_args.args[2].kind, "airplay")
        self.assertEqual(tried.await_args.args[2].muter_name, "Muter Den")  # from the old settings

    async def test_enter_does_not_pair_or_mute(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        found = Found("lg-netcast", "Screen", "SSDP", "tv", {"host": "192.0.2.1"})
        with (patch("wizard.discover.everything", AsyncMock(return_value=[found])),
              patch("wizard.shutil.which", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out,
              patch("tryout.pair", AsyncMock()) as pair, patch("tryout.try_break", AsyncMock()) as tried):
            self.assertTrue(await wizard.setup(folder / "settings.toml", lambda q: "1" if q == "Number: " else ""))
        steps = out.getvalue().split("Next steps")[-1]
        self.assertLess(steps.index("code/setup-airplay.sh"), steps.index("./muter pair"))
        self.assertIn("Detection is off until you choose Muter as a speaker", steps)
        pair.assert_not_called()
        tried.assert_not_called()
