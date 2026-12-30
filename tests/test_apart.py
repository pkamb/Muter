"""Keeps the parts of Muter separate, by listing what each may import. A part that imports more couldn't be a plug-in.
If this fails, move the shared code into a file that both may use, rather than adding to the list."""
import ast
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CODE = ROOT / "code"

MAY_USE = {
    # The parts, each in its own folder. They can also import from that folder.
    "audio_input": {"parts"},
    "detectors": {"parts", "plugins"},  # plug-ins can add voters
    "controls": {"parts", "pairing_keys", "paths", "commands", "audio_input"},  # an audio input can also be a control
    "cards": {"screen"},
    "drivers": {"parts", "pairing_keys", "plugins"},  # plug-ins can add infrared codes and discovery rules
    # What the parts can import
    "parts": set(),
    "paths": set(),
    "pairing_keys": {"paths"},
    "commands": set(),
    # Muter itself. It names no TV, audio input, or control. plugins.py finds the ones in the settings.
    "plugins": {"parts", "drivers.table", "controls.speaker"},
    "changes": {"parts"},
    "sound": {"parts", "changes"},
    "tv": {"parts", "changes", "sound"},
    "screen": {"parts", "changes"},  # optional: only what makes one from the settings, or describes one, may import it
    "on_off": set(),
    "state": {"parts", "on_off"},
    "whats_on": {"parts"},  # optional: it only asks, and never changes the TV
    "settings": {"parts", "paths", "plugins", "sound", "on_off", "tv", "screen"},
    "process": set(),
    "loop": {"commands", "controls.command_line", "parts", "process", "state", "whats_on"},
    "muter": {"commands", "controls.command_line", "controls.key", "drivers.discover", "audio_input",
              "audio_input.line", "loop", "parts", "paths", "plugins", "process", "settings", "state", "tryout",
              "wizard"},
    # Setup
    "asker": set(),
    "tryout": {"parts", "audio_input", "process", "screen", "whats_on"},
    "wizard": {"parts", "plugins", "settings", "paths", "tv", "asker", "tryout", "process", "screen",
               "drivers.discover"},
}
CORE = "parts", "changes", "sound", "tv", "state", "whats_on", "on_off", "loop", "commands", "process"
SHARED_BY_DRIVERS = {"drivers.net", "drivers.links", "drivers.soundbar", "drivers.table", "drivers.screen_layout"}


def modules():
    """Every file of Muter's, by the name it's imported by."""
    names = {".".join(path.relative_to(CODE).with_suffix("").parts): path for path in CODE.rglob("*.py")}
    return {name.removesuffix(".__init__"): path for name, path in names.items()}


def uses(name, path, known):
    """Which of Muter's files one imports, at the top or inside functions."""
    found = set()
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            whole = ".".join(filter(None, [package if node.level else "", node.module]))
            found |= {f"{whole}.{alias.name}" if f"{whole}.{alias.name}" in known else whole for alias in node.names}
    return (found & known) - {name}


class ApartTests(unittest.TestCase):
    def setUp(self):
        files = modules()
        self.uses = {name: uses(name, path, set(files)) for name, path in files.items()}

    def test_each_uses_only_what_it_may(self):
        for name, used in self.uses.items():
            piece = name.split(".")[0]
            self.assertIn(piece, MAY_USE, f"Define the allowed imports for {piece}")
            extra = {other for other in used if other.split(".")[0] != piece} - MAY_USE[piece]
            self.assertFalse(extra, f"{name} uses {extra}")

    def test_no_driver_uses_another_makers(self):
        for name, used in self.uses.items():
            if name.startswith("drivers."):
                others = {other for other in used if other.startswith("drivers.")} - SHARED_BY_DRIVERS
                self.assertFalse(others, f"{name} uses {others}")

    def test_nothing_goes_in_a_circle(self):
        def follow(name, path):
            self.assertNotIn(name, path, " uses ".join([*path, name]))
            if name not in done:
                for other in self.uses[name]:
                    follow(other, [*path, name])
                done.add(name)

        done = set()
        for name in self.uses:
            follow(name, [])

    def test_the_core_knows_nothing_of_what_the_screen_does(self):
        """The screen is optional (screen.py). The core only gets changes from it, and undoes them like the
        sound's."""
        words = re.compile(r"(?i:picture-in-picture|split[ -]screen|layout|corner|=pip\b|['\"](pip|split)['\"])"
                           r"|\b(PIP|Pip|SPLIT|Split|Card)\b")
        for name in CORE:
            self.assertNotIn("screen", self.uses[name], name)
            # parts.py may say once where to find it
            found = [line for line in modules()[name].read_text().splitlines()
                     if words.search(line) and "screen.py" not in line]
            self.assertFalse(found, name)

    def test_changing_the_tv_knows_nothing_of_whats_on(self):
        """Only state.py and the detector use the app and the title. How and what to mute never depends on them."""
        words = re.compile(r"\bProgram\b|_program\b|['\"]program['\"]|\b(title|channel|app)s?\b")
        for name in ("changes", "sound", "tv"):
            found = [line for line in modules()[name].read_text().splitlines() if words.search(line)]
            self.assertFalse(found, name)

    def test_the_core_mutes_without_the_screen_file(self):
        script = """if True:
            import asyncio, sys
            sys.modules["screen"] = None  # as if it were deleted
            from tests.pretend import FakeTV
            import loop, muter, plugins, settings, tryout, wizard
            from tv import TV
            for kind in plugins.table_files():
                plugins.find("device", kind)
            tv = FakeTV()

            async def a_break():
                unit = TV(tv, settings.read("none").wanted)
                await unit.hide(True)
                await unit.hide(False)

            asyncio.run(a_break())
            print(tv.did)"""
        done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(done.stdout.strip(), "['mute', 'unmute']", done.stderr)

    def test_the_examples_use_only_the_plug_in_api(self):
        for path in (ROOT / "examples").glob("*.py"):
            self.assertLessEqual(uses(path.stem, path, set(self.uses)), {"parts", "screen"}, path.name)
