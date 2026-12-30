"""Tests the speaker scripts with an empty PATH, pretend system files, and a pretend sudo."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from audio_input import airplay

CODE = Path(__file__).resolve().parents[1] / "code"


class SpeakerScripts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.calls = self.root / "calls"
        self.calls.touch()
        # Point the script's check at the temporary files. Never run systemctl.
        for tool, body in (("grep", 'exec /usr/bin/grep "$1" "$2" "$3" ".$4"'),
                           ("sudo", 'echo "$*" >>calls')):
            path = self.root / tool
            path.write_text("#!/bin/bash\n" + body + "\n")
            path.chmod(0o700)

    def command(self, script, *args):
        return subprocess.run([CODE / script, *args], cwd=self.root, env={"PATH": str(self.root)},
                              timeout=5, capture_output=True, text=True)

    def test_airplay_pipes_use_the_service_directory(self):
        script = (CODE / "setup-airplay.sh").read_text()
        for path in (airplay.PIPE, airplay.METADATA):
            self.assertEqual(Path(path).parent, Path("/run/muter-airplay"))
            self.assertIn(f'"{path}"', script)
        self.assertIn("RuntimeDirectory=muter-airplay", script)
        self.assertIn("RuntimeDirectoryMode=0750", script)
        self.assertIn('usermod -aG shairport-sync "$USER"', script)

    def test_disable_requires_our_installation_and_only_stops_that_service(self):
        for kind, service, marker, text in (
                ("airplay", "muter-airplay", "muter-airplay.service", "Description=Muter: AirPlay speaker"),
                ("bluetooth", "bluealsa", "bluealsa.service.d/muter.conf", "ExecStart=/usr/bin/bluealsa -p a2dp-sink")):
            with self.subTest(kind=kind):
                path = self.root / "etc/systemd/system" / marker
                path.parent.mkdir(parents=True, exist_ok=True)
                self.calls.write_text("")
                for content in (None, "Some other configuration", text):
                    if content:
                        path.write_text(content + "\n")
                    result = self.command("disable-speaker.sh", kind)
                    installed = content == text
                    self.assertEqual(result.returncode, 0 if installed else 1, result.stderr)
                    self.assertEqual(self.calls.read_text(), f"systemctl disable --now {service}\n" if installed else "")

    def test_mistyped_disable_or_a_name_never_installs_anything(self):
        for kind in ("airplay", "bluetooth"):
            for given in ("--disable", "Muter Den"):
                result = self.command(f"setup-{kind}.sh", given)
                self.assertEqual(result.returncode, 2)
                self.assertIn(f"disable-speaker.sh {kind}", result.stderr)
                self.assertIn("set name in settings.toml", result.stderr)
        self.assertEqual(self.command("disable-speaker.sh", "all").returncode, 2)
        self.assertEqual(self.calls.read_text(), "")
