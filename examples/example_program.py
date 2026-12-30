"""Read an existing player status file, e.g. {"app": "Player"}. For a new source of titles or
channels, query the player directly so Muter never needs to write those details to disk.

  [[device]]
  kind = "example-program"
  path = "/tmp/whats-on.json"
  jobs = ["program"]
"""
import json
from pathlib import Path

from parts import POLL, Abilities, Driver, Program


class ExampleProgram(Driver):
    kind = "example-program"
    name = "the what's-on file"
    about = "Program details from an existing player status file"
    abilities = Abilities(knows_program=POLL)

    def __init__(self, path):
        self.path = Path(path)

    async def get_program(self):
        """Muter asks at startup and periodically while detection is on."""
        said = json.loads(self.path.read_text())
        return Program(title=said.get("title", ""), channel=said.get("channel", ""), app=said.get("app", ""),
                       more=said.get("more", {}))
