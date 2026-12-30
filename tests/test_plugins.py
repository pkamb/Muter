"""Tests for plug-ins, and the names they import."""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from tests.pretend import ROOT, make
import muter
import drivers.discover
import plugins
from parts import Program, Second, Status
from tv import TV


ACME = '''"""Acme receivers."""
from parts import Abilities, Driver, Sound


class Acme(Driver):
    kind = "acme"
    about = "Acme receivers over the network"
    abilities = Abilities(sound=Sound(mute="set"))

    def __init__(self, host):
        self.name = f"the Acme at {host}"
'''


class PluginAPITests(unittest.TestCase):
    def test_device_descriptions_are_private_to_the_app(self):
        import parts
        self.assertFalse(set(parts.__all__) & {"where", "HOW", "READ_WORDS", "describe"})

    def test_the_api_keeps_its_names(self):
        """Plug-ins import these names from parts.py. Removing one breaks them, so change this list only on
        purpose."""
        import parts
        for name in ("Abilities", "Sound", "Program", "Event", "Driver",
                     "Part", "AudioInput", "Detector", "Second", "Verdict", "Voter", "Evidence", "Control", "Status",
                     "Uncertain", "Unsupported", "PUSH", "POLL", "PROBE", "MUTE", "LOWER", "KEEP"):
            self.assertIn(name, parts.__all__)
            self.assertTrue(hasattr(parts, name), name)


class PluginTests(unittest.TestCase):
    def setUp(self):
        import shutil
        self.folder = Path(tempfile.mkdtemp())
        patcher = patch.dict(os.environ, {"MUTER_PLUGINS": str(self.folder)})
        patcher.start()
        self.addCleanup(lambda: plugins.plugins(reload=True))
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.folder)

    def write(self, name, text):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def listed(self, words):
        """The parts that ./muter list shows for some words."""
        with patch("builtins.print") as said:
            muter.show_list(words.split())
        return [row for shown in said.call_args_list for row in shown.args[1:]]

    def test_the_list_shows_a_whole_kind_of_part_by_its_name(self):
        voters = plugins.known("voter")
        for word in ("voter", "voters"):
            self.assertEqual({row.split()[0] for row in self.listed(word)}, set(voters))

    def test_listing_works_when_the_default_detector_has_no_voters(self):
        example = (ROOT / "examples/example_detector.py").read_text()
        self.write("custom.py", example.replace("example-loud", "default"))
        plugins.plugins(reload=True)
        self.assertTrue(self.listed("line"))
        self.assertTrue(self.listed("voter"))

    def test_detector_help_lists_only_settings_the_user_can_supply(self):
        self.write("demo.py", (ROOT / "examples/example_detector.py").read_text())
        plugins.plugins(reload=True)
        with patch("builtins.print") as said:
            muter.show_list(["example-loud"])
        self.assertIn("Its settings: threshold", said.call_args.args[0])
        self.assertNotIn("data_dir", said.call_args.args[0])

    def test_setup_notes_include_what_was_tested(self):
        for section, kind in (("device", "pioneer-elite-2006"), ("audio_input", "airplay")):
            part = plugins.find(section, kind)
            self.assertIn(f"Tested: {part.tested}", muter.explain(part))

    def test_voters_share_one_analysis_and_one_break_from_settings(self):
        import numpy as np
        import settings
        from parts import Program, Second, Verdict

        self.write("example.py", """from parts import Voter, Verdict
class Start(Voter):
    kind = "start"

    def vote(self, now):
        self.seen = now
        if now and now.program.title == "Game":
            return Verdict(True, "opening")

class Back(Voter):
    kind = "back"

    def vote(self, now):
        self.seen = now
        if now and now.in_break:
            return Verdict(False, "back")
""")
        plugins.plugins(reload=True)
        self.write("settings.toml", '[detector]\neffort = "low"\nextra_voters = ["start", "back"]\n')
        config = settings.read(self.folder / "settings.toml")
        detector = config.make_detector()
        start, back = detector.voters[-2:]
        self.assertIsNot(start, config.make_detector().voters[-2])
        second = Second(np.full(96000, 2000, np.int16), Program(title="Game"))
        with patch.object(detector.features, "hear", wraps=detector.features.hear) as hear:
            self.assertEqual(detector.hear(second), Verdict(True, "opening"))
            self.assertIs(start.seen, back.seen)
            self.assertIsInstance(start.seen.embedding, tuple)
            self.assertEqual(len(start.seen.embedding), 1024)
            self.assertEqual(detector.hear(second), Verdict(True, "opening"))  # tie
            self.assertEqual(detector.since_gap, 1)
            self.assertEqual(detector.hear(Second(second.samples)), Verdict(False, "back"))
            self.assertEqual(hear.call_count, 3)
        detector.hear(None)
        self.assertIsNone(start.seen)
        self.assertIsNone(back.seen)

    def voters(self, **settings):
        return plugins.make("detector", {"effort": "low", **settings}, data_dir=self.folder).voters

    def test_voters_can_be_added_left_out_and_replaced(self):
        usual = list(plugins.find("detector", "default").VOTERS)
        self.assertEqual([v.kind for v in self.voters()], usual)
        kinds = [v.kind for v in self.voters(extra_voters=["show-memory", "mono"], without_voters=["speech", "clock"])]
        self.assertEqual(kinds, [k for k in usual if k not in ("speech", "clock")] + ["show-memory"])
        self.assertEqual(self.voters(extra_voters="show-memory, mono-dialogue")[-1].kind, "mono-dialogue")
        # A plug-in's part replaces one of Muter's own with the same name.
        self.write("mine.py", "from parts import Voter\nclass Mine(Voter):\n    kind = 'speech'\n"
                              "    def vote(self, now): return None\n")
        plugins.plugins(reload=True)
        self.assertEqual([v.kind for v in self.voters()], usual)
        self.assertEqual([type(v).__name__ for v in self.voters() if v.kind == "speech"], ["Mine"])

    def test_a_voter_that_does_not_exist(self):
        for setting in ("extra_voters", "without_voters"):
            for names in ("one", ["missing"], [None], ["mono", "sport"]):
                with self.subTest(names=names), self.assertRaisesRegex(ValueError, "no voter of kind"):
                    self.voters(**{setting: names})

    def test_a_broken_voter_does_not_silence_other_voters(self):
        import numpy as np
        from parts import Second, Verdict
        self.write("example.py", """from parts import Voter, Verdict
class Bad(Voter):
    kind = "bad"
    def vote(self, now): raise RuntimeError("oops")

class Invalid(Voter):
    kind = "invalid"
    def vote(self, now): return False

class Good(Voter):
    kind = "good"
    def vote(self, now): return Verdict(True, "working") if now else None
""")
        plugins.plugins(reload=True)
        detector = plugins.make("detector", {"effort": "low", "extra_voters": ["bad", "invalid", "good"]},
                                data_dir=self.folder)
        with self.assertLogs("muter.detector", "ERROR") as logged:
            self.assertEqual(detector.hear(Second(np.full(96000, 2000, np.int16))), Verdict(True, "working"))
        self.assertEqual(len(logged.records), 2)
        self.assertEqual([v.kind for v in detector.voters], [*detector.VOTERS, "good"])

    def test_a_detector_in_a_file(self):
        self.write("acme.py", "from parts import Detector, Verdict\nclass Acme(Detector):\n"
                              "    kind = 'acme'\n    def hear(self, second): return Verdict(second is not None)\n")
        plugins.plugins(reload=True)
        detector = plugins.make("detector", {"kind": "acme"}, data_dir=self.folder)
        self.assertTrue(detector.hear([1]).ad)
        self.assertFalse(detector.hear(None).ad)
        self.assertEqual(detector.data_dir, self.folder)
        with self.assertRaisesRegex(ValueError, "no .detector. of kind .missing"):
            plugins.make("detector", {"kind": "missing"}, data_dir=self.folder)

    def test_a_driver_in_a_file(self):
        self.write("acme.py", ACME)
        plugins.plugins(reload=True)
        tv = make("acme", {"host": "10.0.0.2"})
        self.assertEqual(tv.name, "the Acme at 10.0.0.2")
        self.assertEqual(self.listed("acme"), ["acme                         Acme receivers over the network  "
                                               f"[untested, plug-in ({self.folder.name})]"])
        with self.assertRaisesRegex(ValueError, "no setting called hots. It has host."):
            make("acme", {"hots": "10.0.0.2"})

    def test_an_audio_input_and_a_control_in_a_file(self):
        self.write("mine.py", "from parts import Control, AudioInput\n"
                              "class Radio(AudioInput):\n    kind, about = 'radio', 'from a radio'\n"
                              "class Clap(Control):\n    kind, about = 'clap', 'clapping'\n")
        plugins.plugins(reload=True)
        self.assertEqual(plugins.make("audio_input", {"kind": "radio"}).about, "from a radio")
        self.assertEqual(plugins.make("control", {"kind": "clap"}).about, "clapping")

    def test_speaker_dependencies_follow_the_control_only_when_selected(self):
        self.write("speaker.py", """from parts import AudioInput
class Custom(AudioInput):
    kind, speaker = "custom", True
    requires = ("missing-muter-example-package",)
    install = "-r custom.txt"
""")
        plugins.plugins(reload=True)
        self.assertIsNotNone(plugins.make("control", {"kind": "key", "device": "/dev/null", "key": 28}))
        for section in ("audio_input", "control"):
            with self.assertRaisesRegex(ValueError, "pip install -r custom.txt"):
                plugins.make(section, {"kind": "custom"})

    def test_a_table_and_infrared_codes(self):
        self.write("tables/acme-tv.toml", (ROOT / "code/drivers/tables/lg-serial.toml").read_text()
                   .replace('name = "LG TV', 'name = "Acme TV'))
        self.write("ir-codes.toml", '[acme]\nabout = "Acme TVs"\nmute = "nec:0x2001"\nvolume_up = "nec:0x2002"\n'
                                    'volume_down = "nec:0x2003"\n')
        self.write("discovery.toml", '[[find]]\nkind = "acme-tv"\nrole = "tv"\nmdns = "_acme._tcp"\n')
        plugins.plugins(reload=True)
        self.assertTrue(make("acme-tv", {"port": "/dev/null"}).name.startswith("the Acme TV"))
        self.assertEqual(drivers.discover.rules()[0]["kind"], "acme-tv")
        self.assertEqual(make("ir", {"brand": "acme"}).codes["mute"], "nec:0x2001")
        self.assertIn(f"plug-in ({self.folder.name})", *self.listed("acme-tv"))

    def test_a_plugin_table_replaces_a_built_in_one(self):
        self.write("tables/lg-serial.toml", (ROOT / "code/drivers/tables/lg-serial.toml").read_text()
                   .replace("timeout = 1\n", "timeout = 5\n"))
        plugins.plugins(reload=True)
        self.assertEqual(plugins.find("device", "lg-serial").table["link"]["timeout"], 5)

    def test_invalid_tables_do_not_break_other_parts_or_replace_a_working_table(self):
        valid = (ROOT / "examples/tables/example-serial-tv.toml").read_text()
        self.write("tables/lg-serial.toml", "broken = [")
        self.write("tables/bad-pattern.toml", 'match = ["("]\n' + valid)
        self.write("tables/incomplete.toml", 'name = "No commands"')
        self.write("tables/working.toml", valid)
        problems = " ".join(msg for plugin in plugins.plugins(reload=True) for msg in plugin.problems)
        for name in ("lg-serial", "bad-pattern", "incomplete"):
            self.assertIn(name + ".toml", problems)
        self.assertNotIn("incomplete", plugins.known("device"))
        self.assertIn("lg-serial", plugins.suggest("OLED65C2"))
        self.assertTrue(self.listed("working"))

    def test_suggests_kinds_by_brand_and_model(self):
        for typed, roles, kinds in (
                ("QN65S90C", {"tv"}, ["samsung"]), ("Samsung UN55F8000", {"tv"}, ["samsung-legacy", "samsung-exlink"]),
                ("XBR-65X900F", {"tv"}, ["sony"]), ("Vizio M65Q7", (), ["vizio"]),
                ("TCL C845", (), ["roku", "google-tv"]),
                ("Samsung soundbar", {"audio"}, ["samsung-soundbar"]), ("Marantz SR6015", {"audio"}, ["denon"]),
                ("Lexicon RV-6", {"audio"}, ["arcam-hda"]), ("Bose Smart Soundbar 600", {"audio"}, [])):
            with self.subTest(typed):
                self.assertEqual(plugins.suggest(typed, roles), kinds)

    def test_a_broken_plugin_is_reported_and_skipped(self):
        self.write("broken.py", "raise RuntimeError('oops')\n")
        found = plugins.plugins(reload=True)
        problems = " ".join(p for plugin in found for p in plugin.problems)
        self.assertIn("broken.py didn't load: RuntimeError: oops", problems)
        self.assertIn("sony", plugins.known("device"))

    def test_an_installed_package(self):
        package = self.folder / "site" / "muter_acme"
        (package / "tables").mkdir(parents=True)
        (package / "__init__.py").write_text("from parts import Driver\n\n\nclass Bar(Driver):\n"
                                             "    kind = 'acme-bar'\n")

        class Entry:
            name, value = "acme", "muter_acme"

            def load(self):
                import importlib
                return importlib.import_module("muter_acme")
        sys.path.insert(0, str(self.folder / "site"))
        self.addCleanup(sys.path.remove, str(self.folder / "site"))
        self.addCleanup(sys.modules.pop, "muter_acme", None)
        with patch("importlib.metadata.entry_points", return_value=[Entry()]):
            found = plugins.plugins(reload=True)
        self.assertEqual([part.kind for part in found[0].parts], ["acme-bar"])


class ExampleTests(unittest.TestCase):
    def test_examples_load_together_without_hardware(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(plugins, "folders", return_value=[ROOT / "examples"]):
            self.addCleanup(plugins.plugins, reload=True)
            plugins.plugins(reload=True)
            plugins.find("device", "example-serial-tv")
            tv = make("example-tv", {})
            said = Path(tmp) / "whats-on.json"
            said.write_text('{"title": "The Show", "app": "YouTube TV"}')
            source = make("example-program", {"path": said})
            self.assertEqual(asyncio.run(source.get_program()), Program(title="The Show", app="YouTube TV"))
            asyncio.run(self.use_the_page(plugins.make("control", {"kind": "example-web", "port": 0})))
            path = Path(tmp) / "sound.raw"
            path.write_bytes(np.full(96000, 2000, "<i2").tobytes())
            audio_input = plugins.make("audio_input", {"kind": "example-file", "path": path})
            detector = plugins.make("detector", {"kind": "example-loud", "threshold": 1000}, data_dir=tmp)
            unit = TV(tv)
            asyncio.run(unit.hide(detector.hear(Second(next(audio_input.seconds()))).ad))
            self.assertTrue(tv.muted)
            asyncio.run(unit.hide(detector.hear(None).ad))
            self.assertFalse(tv.muted)
            card = plugins.make("card", {"kind": "example-player", "command": f"'{sys.executable}' -c 'import time; time.sleep(60)'"})
            card.changed(Status(on=True, hiding=True))
            self.assertIsNone(card.playing.poll())
            card.changed(Status(on=True))
            self.assertIsNone(card.playing)

    async def use_the_page(self, page):
        """The example control: a web page on this computer."""
        started, sent, start = asyncio.Event(), [], asyncio.start_server

        async def serve(*args):
            page.server = await start(*args)
            started.set()
            return page.server

        async def ask(first_line):
            reader, writer = await asyncio.open_connection(*page.server.sockets[0].getsockname())
            writer.write(f"{first_line} HTTP/1.1\r\n\r\n".encode())
            answer = (await reader.read()).decode()
            writer.close()
            return answer

        status = Status(on=True, program=Program(title="Private title", channel="Private channel", app="Private app"))
        page.changed(status)
        with patch.object(asyncio, "start_server", serve):
            task = asyncio.create_task(page.run(lambda command: sent.append(command) or str(status)))
            await asyncio.wait_for(started.wait(), 2)
        current = await ask("GET /")
        reply = await ask("POST /set+screen%3Ddim")
        self.assertIn("Muter is on.", current)
        self.assertIn("Sent set screen=dim.", reply)
        self.assertNotIn("Private", current + reply)
        await ask("POST /dance")
        self.assertEqual(sent, ["set screen=dim"])
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
