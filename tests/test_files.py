"""Catch private files and recordings that Git already tracks despite .gitignore."""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class FilesTest(unittest.TestCase):
    def test_ignored_files_are_not_tracked(self):
        if not (ROOT / ".git").exists():
            self.skipTest("an installed copy, not the repository")
        tracked = subprocess.check_output(
            ["git", "ls-files", "--cached", "--ignored", "--exclude-from=.gitignore"], cwd=ROOT, text=True
        )
        self.assertEqual(tracked.splitlines(), [])
