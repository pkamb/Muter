"""Learn local averages of the sound of ads and programs.

Short stretches between gaps supply likely ads. Long stretches supply likely program audio.
The first two-minute chunk of program features starts a group. Later chunks must match
an existing group or two consecutive chunks must agree before creating a new group. All groups share
one ad average. A title or channel can speed up a match within this run. Only the sound
statistics and group bookkeeping survive a restart. After one, no group is in use until a title or
the sound matches, since a different program may be on.

The score is -1 at the program average and +1 at the ad average.
"""
import logging
from collections import deque
from pathlib import Path

import numpy as np

from parts import private_file

KEEP = 3600, 900          # seconds before the program and ad averages start to favor recent data
READY = 300, 60           # seconds of program and ad audio required before scoring
ADS_BETWEEN = 8, 65       # seconds between gaps for a likely ad
SHOW_AFTER = 180          # seconds without a gap before learning from the program
SKIP, TRIM = 89, 15       # exclude the edges of that stretch in case they contain ads
CHUNK = 120               # seconds of features per comparison with program groups
SAME_SHOW = 0.25          # maximum normalized distance for matching a group
SHOWS = 30                # evict the least recently matched group first
TITLES = 30               # recent titles per group, in memory only
FLOOR = 0.05              # limit the influence of features with very little variation

# A change in stereo width or high frequencies can distinguish an older program from newer ads.
# Give these few features extra weight only when their averages differ by over APART standard deviations.
APART, GAIN = 1.0, 4

log = logging.getLogger("muter")


class Learner:
    """Learn from per-second feature vectors. Call ready() before using score()."""

    def __init__(self, path=None, extra=0):
        self.path, self.extra = path, extra
        self.shows = []       # one entry per group [average, seconds learned, last matching chunk number, titles]
        self.on = None        # index in shows, or None until a group matches
        self.title = ""       # latest known title or channel, in memory only
        self.ads, self.ads_count = None, 0
        self.spread, self.counted = None, 0
        self.chunks = 0
        self.waiting = deque(maxlen=SHOW_AFTER)  # seconds since the last gap, until it's clear what they were
        self.length = 0
        self.opened = False  # a partial segment after startup or a pause is not evidence of an ad
        self.chunk = []                          # program features awaiting comparison with groups
        self.unmatched = None                    # previous chunk if no group matched
        if path and Path(path).exists():
            try:
                self.load(path)
            except Exception as error:  # a damaged file can fail in many ways, and Muter can learn it all again
                log.warning("Can't read what Muter learned before, so it starts afresh: %s", error)
                self.start_afresh()

    def start_afresh(self):
        path = self.path
        self.__init__(None, self.extra)
        self.path = path

    def fit(self, x):
        """Forgets what it learned if it came from a different number of features, which can't be compared."""
        if self.spread is not None and len(x) != len(self.spread):
            self.start_afresh()

    def ready(self):
        return self.on is not None and self.shows[self.on][1] >= READY[0] and self.ads_count >= READY[1]

    def score(self, x):
        return float((x @ self.weight - self.middle) / self.half)

    def hear(self, x, gap):
        if gap:
            if self.opened and ADS_BETWEEN[0] <= self.length <= ADS_BETWEEN[1]:
                self.add_ads(list(self.waiting)[1:-1])
            self.opened = True
            self.waiting.clear()
            self.length = 0
            self.save()
            return
        self.waiting.append(x)
        self.length += 1
        if self.length >= SHOW_AFTER:  # learn likely program audio, excluding both edges
            while len(self.waiting) > TRIM:
                old = self.waiting.popleft()
                if self.length - len(self.waiting) - 1 >= SKIP:
                    self.chunk.append(old)
            if len(self.chunk) >= CHUNK:
                self.add_show(self.chunk)
                self.chunk = []

    def turn_to(self, title):
        """Use a live title or channel to look up a group matched during this run."""
        self.title, self.chunk, self.unmatched = title, [], None
        self.pause()
        self.on = next((i for i, show in enumerate(self.shows) if title in show[3]), None)
        self.weigh()

    def pause(self):
        """The sound before a pause and the sound after it aren't one stretch."""
        self.waiting.clear()
        self.opened = False
        self.length = 0

    def add_ads(self, rows):
        if not len(rows):
            return
        self.start(rows[0])
        for x in rows:
            self.ads_count += 1
            change = x - self.ads
            self.ads += change / min(self.ads_count, KEEP[1])
            self.learn_spread(change, x - self.ads)
        self.weigh()

    def add_show(self, rows):
        """Update the closest matching group. After the first group, a new one requires two
        consecutive unmatched chunks with similar feature averages."""
        self.start(rows[0])
        middle = np.mean(rows, axis=0)
        near = [self.distance(middle, mean) for mean, *_ in self.shows]
        if near and min(near) < SAME_SHOW:
            self.on, self.unmatched = int(np.argmin(near)), None
        elif not self.shows or (self.unmatched is not None
                                and self.distance(middle, np.mean(self.unmatched, axis=0)) < SAME_SHOW):
            if len(self.shows) >= SHOWS:
                del self.shows[min(range(len(self.shows)), key=lambda i: self.shows[i][2])]
            rows = (self.unmatched or []) + list(rows)
            self.shows.append([np.mean(rows, axis=0), 0, 0, []])
            self.on, self.unmatched = len(self.shows) - 1, None
        else:
            self.on, self.unmatched = None, list(rows)
            return
        show = self.shows[self.on]
        for x in rows:
            show[1] += 1
            change = x - show[0]
            show[0] += change / min(show[1], KEEP[0])
            self.learn_spread(change, x - show[0])
        self.chunks += 1
        show[2] = self.chunks
        if self.title:
            for other in self.shows:
                other[3] = [title for title in other[3] if title != self.title]
            show[3] = [*show[3], self.title][-TITLES:]
        self.weigh()

    def start(self, x):
        if self.spread is None:
            self.ads = np.zeros(len(x))
            self.spread = np.ones(len(x))

    def learn_spread(self, before, after):
        self.counted += 1
        self.spread += (before * after - self.spread) / min(self.counted, sum(KEEP))

    def distance(self, a, b):
        return float(np.sqrt(np.mean(((a - b) / (np.sqrt(self.spread) + FLOOR)) ** 2)))

    def weigh(self):
        """Weight the difference between program and ad averages by inverse feature variance.
        Center at the midpoint so a positive score favors ads and a negative score favors the program."""
        if self.on is None:
            return
        show = self.shows[self.on][0]
        self.weight = (self.ads - show) / (self.spread + 1e-3)
        if self.extra:
            own = slice(-self.extra, None)
            apart = np.abs(self.ads[own] - show[own]) / np.sqrt(self.spread[own] + 1e-6)
            self.weight[own] *= np.where(apart > APART, GAIN, 0)
        low, high = show @ self.weight, self.ads @ self.weight
        self.middle, self.half = (low + high) / 2, max((high - low) / 2, 1e-6)

    def save(self):
        if not self.path or self.spread is None or not self.shows:
            return
        try:
            with private_file(self.path) as file:
                np.savez(file, shows=np.array([s[0] for s in self.shows]), counts=[s[1] for s in self.shows],
                         used=[s[2] for s in self.shows], ads=self.ads, ads_count=self.ads_count,
                         spread=self.spread, counted=self.counted, chunks=self.chunks)
        except OSError as error:  # such as a full or worn-out SD card
            log.warning("Can't save what Muter learns, so it will forget it when it stops: %s", error)
            self.path = None

    def load(self, path):
        with open(path, "rb") as file, np.load(file) as saved:
            # The file stores only group statistics. Each group's list of titles starts empty.
            self.shows = [[m, int(c), int(u), []] for m, c, u in zip(saved["shows"], saved["counts"], saved["used"])]
            self.ads, self.ads_count = saved["ads"], int(saved["ads_count"])
            self.spread, self.counted, self.chunks = saved["spread"], int(saved["counted"]), int(saved["chunks"])
