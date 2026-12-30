"""Test a plug-in with generated audio. Read a raw 16-bit, 48 kHz stereo PCM file at normal speed."""
import time

import numpy as np

from parts import AudioInput


class FileInput(AudioInput):
    kind = "example-file"
    about = "from a local stereo PCM file"
    setup_fields = {"path": "Path to the 48 kHz PCM file?"}

    def __init__(self, path):
        self.path = path

    def seconds(self):
        with open(self.path, "rb") as audio:
            while len(chunk := audio.read(192000)) == 192000:
                yield np.frombuffer(chunk, dtype="<i2")
                time.sleep(1)
        yield None
