"""Extract 256 voice features from the last 1.6 seconds of audio for the learner.

The network is Resemblyzer (github.com/resemble-ai/Resemblyzer, Apache 2.0, by Resemble AI), which was trained on public
recordings of speech. Its weights are in voices.npz, converted from pretrained.pt. Inference uses only NumPy.
See SoundFeatures for the hardware check and runtime cutoff.

Converting the weights again requires torch.

  python code/detectors/default/voices.py convert PRETRAINED.pt
"""
import sys
from pathlib import Path

import numpy as np

WEIGHTS = Path(__file__).resolve().parents[2] / "voices.npz"
RATE = 16000
STEP, WINDOW = 160, 400   # samples: a 25 ms frame every 10 ms
FRAMES = 160              # 1.6 seconds of frames
MELS = 40
LOUDNESS = -30            # dB. Each 1.6 seconds is brought to this level, as in Resemblyzer


def mel_filters():
    """Mel filters in the Slaney style, librosa's default."""
    def to_mel(f):
        f = np.asarray(f, float)
        return np.where(f >= 1000, 15 + np.log(np.maximum(f, 1e-10) / 1000) / (np.log(6.4) / 27), f / (200 / 3))

    def to_hz(m):
        m = np.asarray(m, float)
        return np.where(m >= 15, 1000 * np.exp(np.log(6.4) / 27 * (m - 15)), m * 200 / 3)

    bins = np.linspace(0, RATE / 2, WINDOW // 2 + 1)
    edges = to_hz(np.linspace(to_mel(0), to_mel(RATE / 2), MELS + 2))
    filters = np.zeros((MELS, len(bins)))
    for i in range(MELS):
        rise = (bins - edges[i]) / (edges[i + 1] - edges[i])
        fall = (edges[i + 2] - bins) / (edges[i + 2] - edges[i + 1])
        filters[i] = np.maximum(0, np.minimum(rise, fall)) * 2 / (edges[i + 2] - edges[i])
    return filters.astype(np.float32)


class Voices:
    def __init__(self, path=WEIGHTS):
        with np.load(path) as saved:
            self.layers = [tuple(saved[f"{name}{layer}"].astype(np.float32) for name in ("wi", "wh", "b"))
                           for layer in range(3)]
            self.out_w, self.out_b = saved["out_w"].astype(np.float32), saved["out_b"].astype(np.float32)
        self.filters = mel_filters()
        self.window = np.hanning(WINDOW + 1)[:-1].astype(np.float32)
        self.sound = np.zeros(FRAMES * STEP + WINDOW // 2, np.float32)  # the last 1.6 seconds, and a little before

    def hear(self, low):
        """Accept one second of 16 kHz audio and return voice features for the rolling window."""
        self.sound = np.concatenate([self.sound, low])[-len(self.sound):]
        sound = np.pad(self.sound, (0, WINDOW // 2), mode="reflect")
        frames = np.lib.stride_tricks.sliding_window_view(sound, WINDOW)[::STEP][-FRAMES:] * self.window
        mels = (np.abs(np.fft.rfft(frames, axis=1)) ** 2) @ self.filters.T
        level = np.sqrt(np.mean(self.sound[-FRAMES * STEP:] ** 2) + 1e-12)
        x = mels * (10 ** (LOUDNESS / 20) / max(level, 1e-4)) ** 2
        for wi, wh, b in self.layers:  # an LSTM like PyTorch's, with its gates in this order: in, forget, cell, out
            inputs = x @ wi.T + b
            h, c, out = np.zeros(wh.shape[1], np.float32), np.zeros(wh.shape[1], np.float32), []
            for step in inputs:
                # exp(88) fits in float32. Below -88, a sigmoid gate is closed and tanh is -1 anyway.
                i, f, g, o = np.split(np.maximum(step + wh @ h, -88.0), 4)
                c = c / (1 + np.exp(-f)) + np.tanh(g) / (1 + np.exp(-i))
                h = np.tanh(c) / (1 + np.exp(-o))
                out.append(h)
            x = np.array(out)
        voice = np.maximum(self.out_w @ h + self.out_b, 0)
        return voice / (np.linalg.norm(voice) + 1e-9)


def convert(pretrained):
    import torch
    state = torch.load(pretrained, map_location="cpu")["model_state"]
    saved = {"out_w": state["linear.weight"], "out_b": state["linear.bias"]}
    for layer in range(3):
        saved[f"wi{layer}"] = state[f"lstm.weight_ih_l{layer}"]
        saved[f"wh{layer}"] = state[f"lstm.weight_hh_l{layer}"]
        saved[f"b{layer}"] = state[f"lstm.bias_ih_l{layer}"] + state[f"lstm.bias_hh_l{layer}"]
    np.savez_compressed(WEIGHTS, **{k: v.numpy().astype(np.float16) for k, v in saved.items()})


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "convert":
        sys.exit(__doc__)
    convert(sys.argv[2])
