"""Tests the commands of muter.py, with pretend devices."""
import array
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

from tests.pretend import PretendAudioInput, says
from drivers.discover import Found
import muter


class CommandTests(unittest.TestCase):
    def test_launcher_installs_only_on_request_and_preserves_arguments(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="Muter test ")))
        launcher = shutil.copy2(Path(muter.__file__).parents[1] / "muter", folder)
        # Simulate both Python commands without installing anything or starting the app.
        python = folder / "python3"
        python.write_text("""#!/bin/sh
if [ "$1" = -m ] && [ "$2" = venv ]; then
    mkdir -p "$3/bin"
    cp "$0" "$3/bin/python"
    cp "$0" "$3/bin/pip"
fi
printf '%s\\n' "$@"
""")
        python.chmod(0o700)

        def run(*args):
            return subprocess.run([launcher, *args], capture_output=True, text=True,
                                  env=dict(os.environ, PATH=f"{folder}:{os.defpath}"))

        self.assertIn("./muter install", run("plan").stderr)
        self.assertIn("-m\npip\ninstall\n-r\n" + str(folder / "code/requirements.txt"), run("install").stdout)
        self.assertNotIn("\nvenv\n", run("install").stdout)
        self.assertEqual(run().stdout.splitlines(), [str(folder / "code/muter.py")])
        self.assertEqual(run("plan", "apps.include=One, Two").stdout.splitlines(),
                         [str(folder / "code/muter.py"), "plan", "apps.include=One, Two"])

    def test_check_validates_detector_options_before_contacting_devices(self):
        config = muter.settings_file.Settings(detector={"effort": "unknown"})
        with (patch.object(sys, "argv", ["muter.py", "check"]),
              patch.object(muter.settings_file, "read", return_value=config),
              patch.object(config, "make_audio_input", return_value=PretendAudioInput([])),
              patch.object(config, "tv") as devices):
            with self.assertRaisesRegex(SystemExit, "effort must be"):
                muter.run()
        devices.assert_not_called()

    def test_help_and_typos(self):
        with patch.object(sys, "argv", ["muter.py", "help"]), patch("builtins.print") as said:
            muter.run()
        said.assert_called_once_with(muter.__doc__)
        with patch.object(sys, "argv", ["muter.py", "chek"]), self.assertRaisesRegex(SystemExit, "no command chek"):
            muter.run()

    def test_setup_without_a_keyboard_says_what_to_do_instead(self):
        with patch.object(sys, "argv", ["muter.py", "setup"]), patch("muter.setup", side_effect=EOFError):
            with self.assertRaisesRegex(SystemExit, "copy settings.example.toml"):
                muter.run()

    def test_find_prints_copyable_settings(self):
        tv = Found("roku", "TV", "SSDP", "tv", {"host": "192.0.2.1", "tv": True, "name": 'TV "A"'},
                   note="Check network control.")
        with (patch.object(sys, "argv", ["muter.py", "find"]),
              patch("drivers.discover.everything", AsyncMock(return_value=[tv])),
              patch("audio_input.line.cards", return_value=[("USB:1", "Adapter")]),
              patch("audio_input.line.channels", return_value=2), contextlib.redirect_stdout(io.StringIO()) as out):
            muter.run()
        blocks = "\n".join(line for line in out.getvalue().splitlines() if line.startswith("    "))
        self.assertEqual(tomllib.loads(blocks), {"audio_input": {"kind": "line", "card": "USB:1"},
                                                "device": [tv.device()]})

    def send(self, device, *args):
        with (patch.object(sys, "argv", ["muter.py", "send", *args]),
              patch.object(muter.settings_file, "read") as read, patch("builtins.print")):
            read.return_value.tv.return_value.devices = [device]
            muter.run()

    def test_send_requires_raw_for_commands_outside_the_table(self):
        table = {"commands": {"mute_on": "MUTE"}, "inputs": {"hdmi1": {"send": "INPUT 1"}}}
        tv = SimpleNamespace(name="TV", table=table, send=AsyncMock(return_value=True), close=AsyncMock())
        for args in (("mut_on",), ("INPUT", "1"), ("--raw",), ()):
            with self.assertRaises(SystemExit):
                self.send(tv, *args)
        tv.send.assert_not_awaited()
        for args, expected in [(("mute_on",), "MUTE"), (("hdmi1",), "INPUT 1"), (("--raw", "TEST", "1"), "TEST 1")]:
            self.send(tv, *args)
            tv.send.assert_awaited_with(expected)
        self.assertEqual(tv.close.await_count, 3)

    def test_send_accepts_named_infrared_codes_but_requires_raw_for_remote_keys(self):
        tv = SimpleNamespace(name="TV", press=AsyncMock(), close=AsyncMock())
        with self.assertRaisesRegex(SystemExit, "Unknown key"):
            self.send(tv, "ExampleKey")
        tv.press.assert_not_awaited()
        self.send(tv, "--raw", "ExampleKey")
        tv.press.assert_awaited_once_with("ExampleKey")
        tv.codes = {"mute": "example"}
        self.send(tv, "mute")
        tv.press.assert_awaited_with("mute")

    def test_shows_what_it_hears_and_makes_of_it(self):
        quiet, loud = np.zeros(96000, np.int16), np.full(96000, -32768, np.int16)
        folder = self.enterContext(tempfile.TemporaryDirectory())
        with wave.open(f"{folder}/game.wav", "wb") as recording:
            recording.setparams((2, 2, 48000, 0, "NONE", ""))
            recording.writeframes(np.concatenate([quiet, quiet, loud]).tobytes())
        live = [quiet, array.array("h", loud.tobytes()), None]
        config = Mock(make_detector=lambda folder: detector,
                      make_audio_input=lambda: Mock(seconds=lambda: iter(live), hint=""))
        detector = says(np.any, "loud")
        said = []
        with patch("builtins.print", lambda text, **_: said.append(text)):
            muter.listen(config, f"{folder}/game.wav")
            self.assertEqual(said, ["0:00:01  show (loud)", "0:00:03  AD (loud)"])
            muter.listen(config)
        self.assertIn("-100.0 dB", said[3])
        self.assertTrue(said[4].endswith("AD (loud)  too loud"), said[4])
        self.assertEqual(said[5], "stopped")
