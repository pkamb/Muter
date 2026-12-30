"""Tests that plan shows what the settings do without listening, contacting a device, or keeping learned data."""
import contextlib
import io
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import muter
import plugins

ROOT = Path(__file__).resolve().parents[1]


class PlanTests(unittest.TestCase):
    def preview(self, text, *options):
        with tempfile.TemporaryDirectory() as folder:
            draft = Path(folder) / "draft.toml"
            draft.write_text(text)
            out = io.StringIO()
            with (patch.dict(os.environ, MUTER_SETTINGS=str(draft)),
                  patch.object(sys, "argv", ["muter.py", "plan", *options]),
                  patch("tv.TV.probe", side_effect=AssertionError("device probe")) as probe,
                  patch("drivers.discover.everything", side_effect=AssertionError("discovery")) as discover,
                  patch("subprocess.Popen", side_effect=AssertionError("external command")),
                  patch("socket.socket.connect", side_effect=AssertionError("network")),
                  patch("audio_input.Command.seconds", side_effect=AssertionError("capture")),
                  contextlib.redirect_stdout(out)):
                muter.run()
            probe.assert_not_called()
            discover.assert_not_called()
            self.assertEqual(list(Path(folder).iterdir()), [draft])
            self.assertEqual(draft.read_text(), text)
            return out.getvalue()

    def test_setup_guide_examples(self):
        guide = (ROOT / "SETUP.md").read_text()
        airplay, wired, manual, apps = re.findall(r"```toml\n(.*?)```", guide, re.DOTALL)
        report = self.preview(airplay)
        for phrase in ("Audio from airplay", "Activation speaker", "Device 1 (sony", "Sound via device 1",
                       "off until you choose Muter as a speaker", "turns itself off once nothing has played for 2 hours."):
            self.assertIn(phrase, report)

        with patch.object(plugins.find("device", "apple-tv"), "requires", ()):  # optional pairing library
            report = self.preview(airplay + apps)
        self.assertIn("Device 2 (apple-tv", report)
        self.assertIn("Sound via device 1", report)
        self.assertNotIn("No device is set up to report the app", report)

        for speaker in ("airplay", "bluetooth"):
            report = self.preview(airplay.replace("airplay", speaker) + manual)
            self.assertIn("Activation control", report)
            self.assertIn(f"Requires a separately configured {speaker} speaker", report)

        report = self.preview(wired)
        for phrase in ("Audio from line", "Activation control", "Device 1 (denon", "Sound via device 1",
                       "Only on input sat/cbl", "Screen unchanged"):
            self.assertIn(phrase, report)
        self.assertNotIn("speaker", report)
        self.assertIn("Detection is off until you run ./muter on", report)
        auto = self.preview(wired, "on_off.turn_on=always")
        self.assertIn("Detection starts on", auto)
        self.assertIn("Only on input sat/cbl", auto)

    def test_wired_source_separate_receiver_and_input_guard(self):
        report = self.preview("""
            [audio_input]
            kind = "line"
            card = "USB"
            [on_off]
            turn_on = "always"
            off_at = "08:30"
            off_when_quiet = 0
            [[device]]
            kind = "denon"
            jobs = ["sound"]
            host = "192.0.2.5"
            [[device]]
            kind = "cec"
            to = 0
            jobs = ["program"]
            only_input = "2.3.0.0"
        """)
        for phrase in ("Audio from line", "Activation always", "Sound via device 1",
                       "Device 2 (cec", "Only on input 2.3.0.0", "Screen unchanged"):
            self.assertIn(phrase, report)
        self.assertNotIn("192.0.2.5", report)
        self.assertIn("comes back on at 08:30", report)
        self.assertNotIn("2 hours", report)
        self.assertNotIn("speaker", report)

    def test_separate_speaker_control_and_blind_mute_warning(self):
        report = self.preview("""
            [apps]
            exclude = ["Movies"]
            [audio_input]
            kind = "pipewire"
            output = "alsa_output.dedicated"
            [control]
            kind = "airplay"
            [[device]]
            kind = "ir"
            brand = "vizio"
        """)
        self.assertIn("separately configured airplay speaker", report)
        self.assertIn("blind mute toggle", report)
        self.assertIn("No device is set up to report the app", report)
        self.assertIn("Ads can still be hidden when the app is unknown", report)

    def test_only_input_requires_a_driver_that_can_read_it(self):
        for device in ('kind="ir"\nbrand="vizio"', 'kind="roku"\ntv=false', 'kind="philips"\napi=6',
                       'kind="home-assistant"\nentity="remote.screen"', 'kind="nad"'):
            host = '' if 'kind="ir"' in device else 'host="192.0.2.1"\n'
            with self.subTest(device=device), self.assertRaisesRegex(SystemExit, "report the selected input"):
                self.preview('audio_input={kind="line",card="USB"}\n[[device]]\nonly_input="hdmi1"\n' + host + device)

    def test_explicit_sound_job_excludes_an_unassigned_tv(self):
        bar = '[[device]]\nkind="ir"\nbrand="vizio"\n'
        tv = '[[device]]\nkind="sony"\nhost="192.0.2.1"\n'
        for order, target in ((bar + 'jobs=["sound"]\n' + tv, 1), (tv + bar + 'jobs="sound"\n', 2)):
            report = self.preview('audio_input={kind="line",card="USB"}\n' + order)
            self.assertIn(f"Sound via device {target}: flipping mute", report)
            self.assertNotIn("multiple sound targets", report)
        report = self.preview('audio_input={kind="line",card="USB"}\n' + bar + tv)
        self.assertIn("Warning: multiple sound targets", report)

    def test_lowering_requires_volume_feedback(self):
        with self.assertRaisesRegex(SystemExit, "report the level"):
            self.preview('sound="lower"\naudio_input={kind="line",card="USB"}\n[[device]]\nkind="ir"\nbrand="vizio"')
        receiver = self.preview('sound="lower"\naudio_input={kind="line",card="USB"}\n[[device]]\nkind="cec"\nto=5')
        self.assertIn("Sound via device 1", receiver)

    def test_card_configuration_is_checked_without_opening_the_display(self):
        plan = 'audio_input="airplay"\n[[device]]\nkind="sony"\nhost="192.0.2.1"\n' \
               '[screen]\nkind="switch"\nmuter_input="hdmi2"\n[card]\n'
        for value in ('kind="missing"', 'bogus=true'):
            with self.assertRaisesRegex(SystemExit, "card"):
                self.preview(plan + value)
        with patch("cards.right_back.RightBack.__init__", side_effect=AssertionError("display")):
            self.assertIn("switching input", self.preview(plan + 'kind="right-back"'))

    def test_bluetooth_and_tv_details_stay_out_of_preview(self):
        report = self.preview("""
            [audio_input]
            kind = "bluetooth"
            address = "AA:BB:CC:DD:EE:FF"
            [[device]]
            kind = "sony"
            host = "192.0.2.3"
            name = "Private room"
            psk = "private-secret"
        """)
        self.assertIn("bluetooth speaker", report)
        for private in ("AA:BB", "192.0.", "Private room", "private-secret"):
            self.assertNotIn(private, report)

    def test_plugin_detector_and_device_require_no_special_cases(self):
        with patch.object(plugins, "folders", return_value=[ROOT / "examples"]):
            plugins.plugins(reload=True)
            self.addCleanup(plugins.plugins, reload=True)
            guide = (ROOT / "code/AGENTS.md").read_text()
            sample, = re.findall(r"```toml\n(.*?)```", guide, re.DOTALL)
            report = self.preview(sample)
            self.assertIn("example-tv", report)
            self.assertIn("Detector example-loud", report)

    def test_invalid_plan_returns_an_error(self):
        with self.assertRaisesRegex(SystemExit, "nonempty name"):
            self.preview('audio_input={kind="line",card="USB"}\n[[device]]\nkind=1')
        with self.assertRaisesRegex(SystemExit, "jobs"):
            self.preview('audio_input={kind="line",card="USB"}\n[[device]]\nkind="ir"\njobs=[1]')
        with self.assertRaisesRegex(SystemExit, "No devices"):
            self.preview('audio_input = "airplay"')
        with self.assertRaisesRegex(SystemExit, "effort must be"):
            self.preview('audio_input={kind="line",card="USB"}', "detector.effort=invalid")
