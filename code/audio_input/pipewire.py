"""Run Muter in the same PipeWire session as the player. The monitor supplies the program audio.
Control the TV or receiver separately so the player's output stays audible to Muter.

  1. Install pw-record: sudo apt install pipewire-bin
  2. Run wpctl status -n, and find the TV under Sinks. Its name starts with alsa_output.
  3. Under [audio_input], set kind = "pipewire" and output = "alsa_output.pci-0000_00_1f.3.hdmi-stereo", with that name.

Muter hears everything sent to that output, so keep other sounds off it. A player that bypasses PipeWire, or passes
surround sound straight to a receiver, can't be heard this way.
"""
import re
import subprocess

from audio_input import Command


class PipeWire(Command):
    kind, name = "pipewire", "the Linux player"
    about = "from a Linux media player on this computer, through its PipeWire output"
    setup_fields = {"output": "Which alsa_output name under Sinks in wpctl status -n plays the TV?"}

    def __init__(self, output):
        if not isinstance(output, str) or not re.fullmatch(r"alsa_output\.[A-Za-z0-9_.:-]+", output):
            raise ValueError("Give output the full alsa_output name of the TV sink in wpctl status -n")
        self.output = output
        self.hint = f"Play stereo PCM through {output}. Mute the TV or receiver, leaving the player audible."

    def command(self):
        # Older versions of pw-record always write raw samples. Newer ones need --raw.
        try:
            help_text = subprocess.run(["pw-record", "--help"], stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, timeout=3).stdout
        except (OSError, subprocess.TimeoutExpired):
            help_text = b""  # Command reports the missing executable and retries
        raw = ["--raw"] if b"--raw" in help_text else []
        props = "{ stream.capture.sink=true node.dont-fallback=true node.dont-reconnect=true node.dont-move=true }"
        return ["pw-record", *raw, "--target=" + self.output, "-P", props,
                "--rate=48000", "--channels=2", "--format=s16", "-"]

    def explain(self, problem):
        if problem.startswith("pw-record: No such file"):
            return "install pipewire-bin and run Muter in the player's PipeWire session"
        return problem
