"""Compute the shared features for one second of audio.

YAMNet receives 16 kHz mono. Measure stereo width, high frequencies, and short gaps on the original
48 kHz stereo input. This preserves evidence the model can't hear after downsampling.
"""
import logging
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..yamnet import BOUNCE, MODEL, MUSIC, SPEECH, Yamnet

log = logging.getLogger("muter.detector")

VOICE_WEIGHT = 0.5  # relative scaling of the voice features in the learner
# Auto skips voice analysis on slower Raspberry Pi models. Both auto and high drop it if the first
# SLOW_CHECK seconds take over TOO_SLOW seconds each on average.
SLOW_PIS = ("Raspberry Pi 3", "Raspberry Pi 2", "Raspberry Pi Zero", "Raspberry Pi Model")
TOO_SLOW, SLOW_CHECK = 0.5, 120

BANDS = ((8000, 11000), (11000, 13000), (13000, 15000))  # Hz
SPECTRUM = 4096  # samples in each step of the calculation
FREQUENCIES = np.fft.rfftfreq(SPECTRUM, 1 / 48000)
SOURCE_FLOOR = -80  # dB
HOW_MADE = len(BANDS) + 1  # how many of a second's numbers, the last ones, say how the sound was made
MONO = -35  # dB. A second narrower than this is mono
OWN_LOUD = -50  # dB. A second quieter than this doesn't show whether it's mono
ORDINARY, QUIET = 0.06, 0.001  # a normal loudness, and the quietest level a second is raised from, as amplitudes
# Use the median of recent audible seconds to compensate for consistently quiet feeds.
# Apply the gain to the model input and shift the gap threshold by the same amount.
USUAL, QUIET_SOURCE, MOST, LATELY = -30, -36, 20, 60  # dB, dB, the most dB to raise by, and seconds
NOTHING, ENOUGH = -60, 5  # wait for five seconds above -60 dBFS before estimating the median


@dataclass
class Heard:
    """What one second sounds like."""
    numbers: np.ndarray   # for the learner: YAMNet's numbers, the voices', and how the sound was made
    music: float          # scores for music and, below, speech, from 0 to 1
    speech: float
    bounce: float         # YAMNet's score for a bouncing ball, which also responds to other live sports
    mono: bool            # None if it's too quiet to tell, or the source has one channel
    steps: np.ndarray     # the power of each 25 ms
    quiet_by: float = 0.0  # how many dB quieter than usual this source is, or 0

    @property
    def embedding(self):
        """YAMNet's numbers only, whatever the effort. It's a copy, so nobody can change the learner's array."""
        return tuple(self.numbers[:1024].tolist())

    @property
    def treble_db(self):
        """The last band from how_made. None for digital silence, which has no power to compare."""
        return float(self.numbers[-1]) if any(self.steps) else None


class SoundFeatures:
    """`effort` controls voice features. "low" skips them, "high" starts with them, and "auto"
    checks the hardware first. Both "high" and "auto" can drop them if processing falls behind."""

    def __init__(self, effort="auto"):
        self.voices = None
        if effort == "high" or effort == "auto" and fast_enough():
            from .voices import Voices
            self.voices = Voices()
        self.heard, self.busy = 0, 0.0  # seconds heard, and seconds spent on them, for the first SLOW_CHECK
        self.yamnet = Yamnet()
        self.low = self.level = None  # the last second at 16 kHz, and the result of leveled() for it
        self.lately = deque(maxlen=LATELY)  # how loud the last seconds were, in dB

    def hear(self, second):
        """Turns a Second into a Heard."""
        if self.voices and self.heard == SLOW_CHECK and self.busy / SLOW_CHECK > TOO_SLOW:
            log.warning("Too slow to hear voices (%.1f s a second), so going on without them", self.busy / SLOW_CHECK)
            self.voices = None
        began = time.perf_counter()
        sound = np.asarray(second.samples, dtype=np.float32).reshape(-1, 2) / 32768
        loudness = float(10 * np.log10(np.mean(sound ** 2) + 1e-12))
        quiet_by = self.how_quiet(loudness)
        self.low = low = self.yamnet.downsample(sound.mean(axis=1)) * 10 ** (quiet_by / 20)
        self.level = None
        scores, summed_up = self.yamnet.classify(low)
        voices = [VOICE_WEIGHT * self.voices.hear(low)] if self.voices else []
        made = self.how_made(sound)
        loud = loudness + quiet_by > OWN_LOUD
        heard = Heard(numbers=np.concatenate([summed_up, *voices, made]), music=scores[MUSIC], speech=scores[SPEECH],
                      bounce=scores[BOUNCE],
                      mono=bool(made[0] < MONO) if second.stereo and loud else None,
                      steps=(sound ** 2).reshape(-1, 1200 * 2).mean(axis=1), quiet_by=quiet_by)
        self.heard += 1
        self.busy += time.perf_counter() - began
        return heard

    def how_quiet(self, loudness):
        """How many dB to raise this second by, judging by the recent ones too."""
        if loudness > NOTHING:
            self.lately.append(loudness)
        usual = float(np.median(self.lately)) if len(self.lately) >= ENOUGH else USUAL
        return min(USUAL - usual, MOST) if usual < QUIET_SOURCE else 0.0

    def leveled(self):
        """Scores for music and speech in the last second at a normal loudness."""
        if self.level is None:
            loudness = np.sqrt(np.mean(self.low ** 2))
            scores, _ = self.yamnet.classify(self.low * (ORDINARY / max(loudness, QUIET)))
            self.level = float(scores[MUSIC]), float(scores[SPEECH])
        return self.level

    def pause(self):
        """Clear model input buffers across pauses. Keep the source loudness estimate."""
        self.yamnet.pause()
        if self.voices:
            self.voices.sound.fill(0)

    @staticmethod
    def how_made(sound):
        """How wide a second of sound is, and how much of it is in each of BANDS, in dB."""
        middle, side = sound.mean(axis=1), (sound[:, 0] - sound[:, 1]) / 2
        steps = middle[:len(middle) // SPECTRUM * SPECTRUM].reshape(-1, SPECTRUM) * np.hanning(SPECTRUM)
        power = (np.abs(np.fft.rfft(steps, axis=1)) ** 2).mean(axis=0) + 1e-20
        width = np.mean(side ** 2) / (np.mean(middle ** 2) + 1e-12) + 1e-12
        shares = [power[(FREQUENCIES >= low) & (FREQUENCIES < high)].sum() / power.sum() for low, high in BANDS]
        return np.maximum(10 * np.log10([width, *shares]), SOURCE_FLOOR).astype(np.float32)


def fast_enough():
    """Initial hardware check for auto mode. The runtime measurement happens in hear()."""
    try:
        model = Path("/proc/device-tree/model").read_text()
    except OSError:
        model = ""
    return MODEL.with_name("voices.npz").exists() and not model.startswith(SLOW_PIS)
