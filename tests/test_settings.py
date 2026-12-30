"""Tests reading settings.toml and the command line."""
import datetime
import os
import sys
from unittest.mock import Mock, patch

from tests.pretend import ROOT, Folder, make
import on_off
import settings
from audio_input import airplay, bluetooth


class SettingsTests(Folder):
    def read(self, text, *overrides):
        path = self.folder / "settings.toml"
        path.write_text(text)
        return settings.read(path, overrides)

    def test_keys_follow_the_settings_directory(self):
        from pairing_keys import Keys

        with patch.dict(os.environ, MUTER_SETTINGS=str(self.folder / "room.toml")):
            self.assertEqual(settings.read().data_dir, self.folder)
            self.assertEqual(Keys.path(), self.folder / "keys.json")

    def test_missing_audio_input_never_selects_a_speaker_or_starts_capturing_audio(self):
        for text in ("", "[audio_input]", '[audio_input]\ncard = "USB"'):
            with self.assertRaisesRegex(ValueError, r"kind under \[audio_input\]"):
                self.read(text).make_audio_input()

    def test_explicit_airplay_needs_no_button(self):
        chosen = self.read('[audio_input]\nkind = "airplay"')
        self.assertIsInstance(chosen.make_audio_input(), airplay.AirPlay)
        self.assertEqual(chosen.make_controls(chosen.make_audio_input()), [])
        self.assertEqual(chosen.make_on_off(chosen.make_audio_input()).turn_on, "speaker")

    def test_a_cable_and_a_key(self):
        chosen = self.read('[audio_input]\nkind = "line"\ncard = "Device"\n[control]\ndevice = "/dev/x"\nkey = 28\n'
                           '[on_off]\noff_at = 05:30:00\noff_when_quiet = 3')
        self.assertEqual(chosen.make_audio_input().card, "Device")
        on_off = chosen.make_on_off(chosen.make_audio_input())
        self.assertEqual(([b.key for b in chosen.make_controls(chosen.make_audio_input())], on_off.turn_on, on_off.off_when_quiet),
                         ([28], "control", 3))
        self.assertEqual(on_off.off_at, datetime.time(5, 30))

    def test_several_controls(self):
        chosen = self.read('[audio_input]\nkind = "line"\ncard = "USB"\n[[control]]\nkind = "airplay"\n[[control]]\ndevice = "/dev/x"\nscan = 7')
        speaker, remote = chosen.make_controls(chosen.make_audio_input())
        self.assertIsInstance(speaker.audio_input, airplay.AirPlay)
        self.assertEqual((remote.scan, speaker.sound_cue, remote.sound_cue), (7, False, True))

    def test_on_the_command_line(self):
        self.assertIsInstance(self.read("", "audio_input=bluetooth").make_audio_input(), bluetooth.Bluetooth)
        self.assertEqual(self.read("", "audio_input.kind=line", "audio_input.card=Two").make_audio_input().card, "Two")
        chosen = self.read("", "audio_input=line", "audio_input.card=USB", "on_off=always")
        self.assertTrue(chosen.make_on_off(chosen.make_audio_input()).on)

    def test_mistakes_never_show_a_password(self):
        for text in ('jobs = ["noise"]\nkind = "sony"', ""):
            with self.assertRaises(ValueError) as raised:
                self.read(f'[[device]]\nhost = "192.0.2.1"\npsk = "s3cret"\n{text}').drivers()
            self.assertNotIn("s3cret", str(raised.exception))

    def test_mistakes_say_what_to_fix(self):
        for text, said in (('[audio_input]\nkind = "radio"', "airplay, bluetooth, line"),
                           ("[control]\nkey = 3", "./muter key"), ("[on_off]\noff_when_quiet = -1", "hours"),
                           ('[on_off]\noff_at = "26:00"', "time of day"),
                           ('[audio_input]\nkind = "airplay"\n[control]\nkind = "airplay"', "already"),
                           ('[on_off]\nturn_on = "sound"', "speaker, control, always"), ("[on_off]\nx = 1", "x"),
                           ('on_off.turn_on = "speaker"\n[audio_input]\nkind = "line"\ncard = "USB"', "use control or always")):
            chosen = self.read(text if "[audio_input]" in text else '[audio_input]\nkind = "line"\ncard = "USB"\n' + text)
            with self.assertRaisesRegex(ValueError, said):
                chosen.make_controls(chosen.make_audio_input()), chosen.make_on_off(chosen.make_audio_input())

    def test_seconds_must_be_a_number(self):
        for wrong in ('"abc"', "[1]"):
            with self.assertRaisesRegex(ValueError, "fade_down is a number of seconds"):
                self.read(f"fade_down = {wrong}")

    def test_muters_name_goes_to_its_speakers_its_switch_and_apple_tv(self):
        text = '[audio_input]\nkind = "bluetooth"\n[[control]]\nkind = "airplay"\n[[control]]\nkind = "homekit"\n' \
               '[[device]]\nkind = "apple-tv"\nhost = "192.0.2.1"\n'
        for line, name in (("", "Muter"), ('name = "Muter Den"\n', "Muter Den")):
            chosen = self.read(line + text)
            with patch("plugins.missing", return_value=[]):
                audio_input, driver = chosen.make_audio_input(), chosen.drivers()[0]
                speaker, switch = chosen.make_controls(audio_input)
            for part in (audio_input, speaker.audio_input, switch, driver):
                self.assertEqual(part.muter_name, name)
            self.assertIn(f"and {name}.", audio_input.hint)
            self.assertIn(f"the {name} switch", switch.how)
        for wrong in ("'say \"hi\"'", "'back\\slash'", '"50%"', '"two\\nlines"', f'"{"long" * 20}"'):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, "name is"):
                self.read(f"name = {wrong}\n")
        with self.assertRaisesRegex(ValueError, "restart Muter"):
            settings.change((), ["name=Den"])

    def test_switching_algorithms_discards_unrelated_options(self):
        for override in ("detector=demo", "detector.kind=demo"):
            chosen = self.read('[detector]\nkind = "default"\neffort = "high"\n', override, "detector.threshold=3")
            self.assertEqual(chosen.detector, {"kind": "demo", "threshold": 3})

    def test_local_data_and_detector_settings(self):
        chosen = self.read('[detector]\nkind = "demo"\n', "detector.threshold=5")
        self.assertEqual(chosen.data_dir, chosen.path.parent)
        self.assertEqual(chosen.detector, {"kind": "demo", "threshold": 5})

    def test_reads_the_file_and_the_command_line(self):
        self.enterContext(patch.dict(sys.modules, serial=Mock()))
        chosen = self.read('fade_down = 2\n[apps]\nexclude = ["Plex"]\n[[device]]\nkind = "lg-serial"\n'
                           'port = "/dev/ttyUSB1"\n', "apps.exclude=Netflix, Films", "volume_bar=hide")
        self.assertEqual((chosen.wanted.fade_down, chosen.wanted.volume_bar),
                         (2.0, "hide"))
        self.assertEqual(chosen.exclude_apps, ("Netflix", "Films"))
        self.assertEqual(chosen.devices, [{"kind": "lg-serial", "port": "/dev/ttyUSB1"}])
        unit = chosen.tv()
        self.assertIsNone(unit.screen)
        self.assertEqual(unit.devices[0].link.port, "/dev/ttyUSB1")

    def test_app_filters_take_text_or_a_list_of_names(self):
        for value in ('" News, Sports "', '[" News ", "Sports"]'):
            self.assertEqual(self.read(f"[apps]\ninclude = {value}").include_apps, ("News", "Sports"))
        self.assertEqual(self.read('apps.exclude = ["News"]', "apps.exclude=").exclude_apps, ())

    def test_invalid_app_filters_say_which_setting_to_fix(self):
        for setting in ("apps.include", "apps.exclude"):
            for value in ("true", "false", "12", "[12]", '["News", false]'):
                with self.subTest(setting=setting, value=value), self.assertRaisesRegex(ValueError, setting):
                    self.read(f"{setting} = {value}")

    def test_says_what_is_wrong(self):
        with self.assertRaisesRegex(ValueError, "Unknown setting colour"):
            self.read('colour = "red"\n')
        with self.assertRaisesRegex(ValueError, "No devices"):
            self.read('sound = "lower"\n').tv()
        with self.assertRaisesRegex(ValueError, "name=value"):
            self.read("", "sound")

    def test_the_example_file_requires_a_real_device_choice(self):
        chosen = settings.read(ROOT / "settings/settings.example.toml")
        with self.assertRaisesRegex(ValueError, "No devices"):
            chosen.tv()
        chosen.devices = [{"kind": "sony", "host": "192.0.2.1"}]
        chosen.tv()

    def test_a_serial_driver_never_guesses_a_port_or_ignores_a_host(self):
        for options in ({}, {"host": "192.0.2.1"}, {"port": 1}, {"port": "   "}):
            with self.assertRaisesRegex(ValueError, "serial port"):
                make("lg-serial", options)

    def test_same_receiver_needs_pyserial_only_for_a_serial_connection(self):
        with patch.dict(sys.modules, serial=None):
            network = settings.Settings(devices=[dict(kind="denon", host="192.0.2.1")])
            self.assertEqual(network.tv().sound[0].kind, "denon")
            for port in ("/dev/null", "socket://192.0.2.1:4999"):
                with self.assertRaisesRegex(ValueError, 'pip install "pyserial'):
                    settings.Settings(devices=[dict(kind="denon", port=port)]).tv()
