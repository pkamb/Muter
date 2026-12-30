"""Runs YAMNet, and converts sound for it. Each detector makes its own copy."""
import warnings
from pathlib import Path

import numpy as np

MODEL = Path(__file__).resolve().parents[1] / "yamnet.tflite"
SPEECH, MUSIC, BOUNCE = 0, 132, 459  # their places in YAMNet's list of sounds
EMBEDDING = "layer28/reduce_mean"  # inside YAMNet: the 1,024 numbers that its 521 scores are made from

# The low-pass filter for converting 48 kHz to the 16 kHz that YAMNet needs.
TAPS = np.sinc(np.arange(-48, 49) / 3) * np.hamming(97)
TAPS /= TAPS.sum()


class Yamnet:
    def __init__(self):
        from ai_edge_litert.interpreter import Interpreter
        self.tail = np.zeros(len(TAPS) - 1)
        with warnings.catch_warnings():  # keeping YAMNet's inner numbers is meant for debugging, but costs little
            warnings.simplefilter("ignore")
            self.model = Interpreter(str(MODEL), experimental_preserve_all_tensors=True)
        self.model.allocate_tensors()
        self.input, self.output = self.model.get_input_details()[0], self.model.get_output_details()[0]
        inner = next(t for t in self.model.get_tensor_details() if t["name"].endswith(EMBEDDING))
        self.inner, (self.scale, self.zero) = inner["index"], inner["quantization"]

    def pause(self):
        self.tail.fill(0)

    def downsample(self, mono):
        """Converts 48 kHz to 16 kHz."""
        joined = np.concatenate([self.tail, mono])
        self.tail = joined[-len(self.tail):]
        return np.convolve(joined, TAPS, "valid")[::3].astype(np.float32)

    def classify(self, low):
        """YAMNet's scores for its 521 sounds, and the 1,024 numbers they're made from."""
        size = self.input["shape"][-1]  # just under a second
        self.model.set_tensor(self.input["index"], low[:size].reshape(self.input["shape"]))
        self.model.invoke()
        inner = self.model.get_tensor(self.inner).reshape(-1).astype(np.float32)
        return self.model.get_tensor(self.output["index"]).reshape(-1), self.scale * (inner - self.zero)
