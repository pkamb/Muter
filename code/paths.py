"""Where the settings are: settings/settings.toml, unless MUTER_SETTINGS gives another file. Everything else Muter
keeps goes in the same folder."""
import os
from pathlib import Path


def settings_path(path=None):
    return Path(path or os.environ.get("MUTER_SETTINGS") or
                Path(__file__).resolve().parents[1] / "settings" / "settings.toml")


def write_private(path, data):
    """Writes a file that only its owner can read, for anything that may hold a password. It writes a new file and then
    swaps it in, so a power cut can't leave half a file."""
    path = Path(os.path.realpath(path))  # so a link stays a link
    part = path.with_name(path.name + ".part")
    part.unlink(missing_ok=True)  # one left by a power cut
    with open(part, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
        file.write(data)
    part.replace(path)
