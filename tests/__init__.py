"""Run them all from the Muter folder: .venv/bin/python -m unittest. This is what lets the tests find the code."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
