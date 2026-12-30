"""Compare high-frequency energy with the program baseline. Newer ads can have more treble than older shows."""
from collections import deque
from statistics import fmean

from parts import Verdict, Voter
from .silences import LONGEST_AD

HISTORY, READY, WINDOW = 120, 30, 5  # program history, minimum history, and comparison window in seconds
EXTRA = 6  # dB more in the top band, compared with the whole sound, once a break has lasted a while
RETURN_WINDOW = 15  # seconds after a gap to check for a return to the program baseline


class Treble(Voter):
    kind = "treble"
    about = "Tell an older show from its ads by their treble, on free streaming channels"

    def __init__(self):
        self.show = deque(maxlen=HISTORY)
        self.recent = deque(maxlen=WINDOW)

    def vote(self, now):
        if now is None:
            self.show.clear()
        if now is None or now.treble_db is None:
            self.recent.clear()
            return None
        if now.gap:
            self.recent.clear()
        elif not now.in_break:
            self.show.append(now.treble_db)
        self.recent.append(now.treble_db)
        if not now.in_break or len(self.show) < READY or len(self.recent) < WINDOW:
            return None

        difference = fmean(self.recent) - fmean(self.show)
        # Early in a break, a small increase is enough to outvote speech in an ad. Later, it takes a clearer one, and
        # this also checks for a return to the program baseline after a gap.
        late = now.age >= LONGEST_AD
        if difference > (EXTRA if late else 0) and now.since_gap < LONGEST_AD:
            return Verdict(True, "more treble than the show")
        if late and now.since_gap < RETURN_WINDOW and difference < 0:
            return Verdict(False, "the show's treble returned after a cut")
        return None
