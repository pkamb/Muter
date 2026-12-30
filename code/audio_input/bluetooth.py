"""First try Bluetooth headphones alongside the TV speakers. If muting the TV silences both,
Muter would lose the feed too. Use another output.

  1. Set kind = "bluetooth" under [audio_input]. For a different speaker name, put name at the top
     of settings.toml, above the first section.
  2. Run code/setup-bluetooth.sh on a dedicated Raspberry Pi. It configures BlueALSA as a silent speaker,
     takes over Bluetooth audio, and starts it at boot.
  3. Run ./muter pair. The TV has three minutes to find the Raspberry Pi. Select Muter on the TV and confirm
     the TV's name on the Raspberry Pi. Play a program and check with ./muter listen.

Muter saves the paired TV's address in bluetooth.address in the settings folder. For a TV you already paired, you can set
address = "AA:BB:CC:DD:EE:FF". Remove that setting before pairing a different TV.

If the Raspberry Pi doesn't appear, check systemctl status bluetooth bluealsa and forget any old pairing on the TV.
For dropouts on a Raspberry Pi 3, try Ethernet to reduce interference. To disable the speaker, stop Muter and run
code/disable-speaker.sh bluetooth.
"""
import re

from audio_input import Command
from parts import private_file


def tv_address(value):
    """Checks a Bluetooth address. BlueALSA takes all zeros to mean whoever connected last, so that's refused."""
    address = str(value).strip().upper()
    if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address) or address == "00:00:00:00:00:00":
        raise ValueError("Use the TV's Bluetooth address, such as AA:BB:CC:DD:EE:FF, or run "
                         "./muter pair")
    return address


class Bluetooth(Command):
    name, kind = "Bluetooth", "bluetooth"
    about = "as a Bluetooth speaker, if the TV can keep sending audio when its own speakers are muted"
    speaker = True

    @property
    def hint(self):
        return f"Choose both the TV speakers and {self.muter_name}."

    @classmethod
    def setup(cls, asker, settings):
        asker.note("If Bluetooth headphones keep playing alongside muted TV speakers, run code/setup-bluetooth.sh "
                   "on a dedicated Raspberry Pi. It takes over Bluetooth audio. Log out and back in after installing.")
        return settings

    def __init__(self, address=""):
        self.address = tv_address(address) if address != "" else ""

    @property
    def saved(self):
        return self.data_dir / "bluetooth.address" if self.data_dir else None

    def source(self):
        if self.address:
            return self.address
        if self.saved and self.saved.exists():
            return tv_address(self.saved.read_text())
        raise ValueError("Pair the Bluetooth speaker first with ./muter pair, or set address in "
                         "settings.toml")

    def command(self):
        # This sets the Raspberry Pi's own gain. It can't restore sound that the TV muted before sending it.
        source = f"bluealsa:DEV={self.source()},PROFILE=a2dp,VOL=100+,SOFTVOL=yes"
        return ["arecord", "-q", "-D", source, "-t", "raw", "-f", "S16_LE", "-r", "48000", "-c", "2"]

    def explain(self, problem):
        if problem.startswith("arecord: No such file") or "Unknown PCM" in problem:
            return "run code/setup-bluetooth.sh first"
        if "No such device" in problem or "PCM not found" in problem:
            return ""  # the TV isn't connected
        return problem

    async def pair(self, ask):
        from audio_input import bluetooth_pairing
        if self.saved and self.saved.exists():
            try:
                previous = tv_address(self.saved.read_text())
            except ValueError:
                previous = None
            if previous and (not self.address or self.address == previous):
                answer = await ask(f"Already listening to {previous}. Pair Bluetooth again? (y/N): ")
                if answer.strip().lower() not in ("y", "yes"):
                    return previous
        paired = tv_address(await bluetooth_pairing.pair(self.address, ask))
        if self.saved:
            with private_file(self.saved) as file:
                file.write((paired + "\n").encode())
        print(f"Paired with {paired}. {self.hint}")
        return paired


__all__ = ["Bluetooth"]
