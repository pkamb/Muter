"""Look for short gaps between clips.

A quiet interval counts only after sound resumes. A pause in dialogue can look like an ad boundary,
so track how often each depth occurs during the program. Repeated gaps at that depth lose their vote.
Digital silence below ZERO bypasses this filter. A long pause releases the break instead.
"""
from collections import deque

# dBFS. The initial threshold shifts down for quiet feeds. Depth uses the unadjusted floor.
SILENCE = -60
DEEP = -80

# Count program gaps over a rolling ten minutes. A noisy input can mask digital silence,
# so allow more deep gaps before treating them as part of the program.
SHALLOW_MAX, SHALLOW_WINDOW = 2, 600
ZERO = -100         # dBFS. Accept digital silence regardless of the recent gap counts.
DEEP_MAX = 4
HISS_MAX = 9

# Durations in 25 ms steps. Short clicks inside a quiet interval don't split it into two gaps.
LONGEST_GAP = 80    # up to two seconds can mark a cut
BLIP = 8            # require 200 ms of sound to confirm the cut
PAUSE = 200         # over five seconds of silence ends an automatic break

LONGEST_AD = 65     # seconds without a gap before the clock votes for a return

class Silences:
    """Give it the loudness of each second in 25 ms steps, and whether it's in a break. `hear` returns whether a gap,
    like the ones between ads, ended in that second."""

    def __init__(self):
        self.second = 0  # seconds heard
        self.quiet = LONGEST_GAP + 1  # how long the current silence has lasted. It starts as a pause
        self.floor = 0.0  # the power of its quietest step
        self.run = 0  # how long the sound since then has lasted
        self.own = {False: deque(), True: deque()}  # end times of shallow and deep program gaps
        self.deep = self.opened = None  # whether the last silence, and the one that began this break, were deep, or None
        self.shown = None  # time of a show override that may indicate a false start

    def hear(self, steps, ad, hiss=False, quiet_by=0.0):
        """Return True if sustained audio confirmed a qualifying gap in this second."""
        silence = 10 ** ((SILENCE - quiet_by) / 10)
        self.second += 1
        found, self.deep = False, None
        for level in steps:
            if level >= silence:
                self.run += 1
                if self.run == BLIP:
                    if 0 < self.quiet <= LONGEST_GAP:
                        found |= self.floor < 10 ** (ZERO / 10) or self.own_gap(ad, HISS_MAX if hiss else DEEP_MAX)
                    self.quiet = 0
            else:
                if self.quiet and self.run < BLIP:  # a blip inside the silence
                    self.quiet += self.run
                elif not self.quiet:
                    self.floor = level  # a new silence
                self.floor = min(self.floor, level)
                self.run = 0
                self.quiet += 1
        return found

    def own_gap(self, ad, deep_max):
        """Only learn gap frequency outside breaks. Otherwise each new ad could suppress the next cut."""
        deep = self.floor < 10 ** (DEEP / 10)
        own = self.own[deep]
        while own and own[0] <= self.second - SHALLOW_WINDOW:
            own.popleft()
        if not ad:
            own.append(self.second)
            self.deep = deep
        return len(own) <= (deep_max if deep else SHALLOW_MAX)

    @property
    def paused(self):
        return self.quiet > PAUSE

    def pause(self):
        """The sound stopped, so the next gap needs a new silence."""
        self.quiet, self.run, self.shown = max(self.quiet, PAUSE + 1), 0, None

    def restarted(self):
        """After pause(), if it's a new stream: a moment of silence at its start isn't a pause unless it lasts."""
        self.quiet = LONGEST_GAP + 1

    def ads(self, begins, gap):
        """Called for a qualifying gap or a new break. Remember the opening gap's depth if known."""
        if begins:
            self.opened = self.deep if gap else None
        self.shown = None

    def overruled(self, showed):
        """A show override during a break can flag its opening gap as a possible false start."""
        self.shown = self.second if showed and self.opened is not None else None

    def no_ads(self):
        """A viewer may simply want to hear an ad. Count a possible false start only if no further
        gap or new break followed their override for LONGEST_AD seconds."""
        if self.shown is not None and self.second - self.shown >= LONGEST_AD:
            self.own[self.opened].append(self.second)
            self.shown = None
