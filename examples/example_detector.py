"""Demonstrate Detector.hear with a loudness threshold. This has no memory across seconds."""
import numpy as np

from parts import Detector, Verdict


class Loud(Detector):
    kind = "example-loud"
    about = "Demonstration using an RMS volume threshold"

    def __init__(self, *, data_dir, threshold=12000):
        super().__init__(data_dir=data_dir)
        if not 0 < threshold <= 32768:
            raise ValueError("threshold must be between 1 and 32768")
        self.threshold = threshold

    def hear(self, second):
        if second is None:
            return Verdict(False, "stopped")
        rms = np.sqrt(np.mean(np.asarray(second.samples, dtype=float) ** 2))
        return Verdict(bool(rms >= self.threshold), f"RMS {rms:.0f}")
