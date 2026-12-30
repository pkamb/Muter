"""Vote for the program when recent audio matches a minute of pre-break YAMNet features."""
from collections import deque

import numpy as np

from parts import Verdict, Voter

HISTORY = 60      # seconds of program features to average
SKIP = 5          # leave out the last seconds before the break, since Muter may notice it late
WINDOW = 5        # seconds of new sound to compare
NO_CUE_FOR, LATE = 30, 120  # minimum since_gap or break age in seconds before voting
MATCH = 0.90      # how alike the two average embeddings must be (cosine similarity)


class ShowMemory(Voter):
    kind = "show-memory"
    about = "Listen for the sound of the program before the break"

    def __init__(self):
        self.show = deque(maxlen=HISTORY + SKIP)
        self.recent = deque(maxlen=WINDOW)
        self.reference = None

    def vote(self, now):
        if now is None or not now.embedding:
            self.show.clear()
            self.recent.clear()
            self.reference = None
            return None
        if now.gap:
            self.recent.clear()
            return None

        sound = np.asarray(now.embedding, dtype=np.float32)
        if not now.in_break:
            self.show.append(sound)
            self.reference = None
            self.recent.clear()
            return None

        self.recent.append(sound)
        if len(self.show) < HISTORY + SKIP or len(self.recent) < WINDOW:
            return None
        if now.since_gap < NO_CUE_FOR and now.age < LATE:
            return None

        # Keep the pre-break average fixed. A new scene can sound different, so abstain on a weak match.
        if self.reference is None:
            self.reference = np.mean(list(self.show)[:-SKIP], axis=0)
        current = np.mean(self.recent, axis=0)
        scale = np.linalg.norm(current) * np.linalg.norm(self.reference)
        if current @ self.reference > MATCH * scale:
            return Verdict(False, "sounds like the program before the break")
        return None
