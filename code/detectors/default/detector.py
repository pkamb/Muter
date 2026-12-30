"""Run the default detector. Each voter sees the same Evidence, including the previous break state.
Apply the decision after all voters have had a turn. Ties leave the break state unchanged.
"""
import logging
import math
from collections import deque

import parts
import plugins
from . import voters
from .sound_features import HOW_MADE, SoundFeatures
from .learner import Learner
from .silences import Silences

log = logging.getLogger("muter.detector")

BEGAN_WITHIN = 30  # if something else starts the break within this many seconds of a gap, the break began at the gap
CUT = 20  # minimum break length before learning that this source changes streams for ads
SPLITS = 1800  # how long to treat later stream changes as possible ad starts, in seconds


class Detector(parts.Detector):
    """With a data_dir, the learner can match similar programs across runs."""

    kind = "default"
    about = "compares program and ad sounds using local averages"
    status = "tested"
    requires = ("ai-edge-litert",)
    # Default voter kinds before applying extra_voters and without_voters.
    VOTERS = ("silence", "clock", "learned", "speech", "mono", "stream", "sports", "news")

    def __init__(self, *, data_dir=None, effort="auto", extra_voters=(), without_voters=()):
        if effort not in ("auto", "low", "high"):
            raise ValueError("effort must be auto, low, or high")
        super().__init__(data_dir=data_dir)
        self.features, self.silences = SoundFeatures(effort), Silences()
        self.new_learner()
        self.learned = deque(maxlen=max(voters.SURE, voters.STILL_FOR, voters.NO_GAP_FOR))
        self.ad = False
        self.app = ""  # the latest known app, in memory only
        self.second = self.began = 0  # seconds heard, and when this break began
        self.streamed = None  # the last second before a new stream that may start a break
        self.split = -SPLITS  # when a new stream last ended a break
        self.music, self.speech = deque(maxlen=voters.WINDOW), deque(maxlen=voters.WINDOW)
        self.since_gap = BEGAN_WITHIN + 1
        self.voters = self.team(extra_voters, without_voters)
        self.why = ""  # the reason for the last change, for the log
        self.ago = 0  # how many seconds ago the break seems to have begun, when it was noticed

    def team(self, extra, without):
        """Load built-ins first, then additions in settings order. Exclusions take precedence."""
        extra, without = ([kind.strip() for kind in kinds.split(",")] if isinstance(kinds, str) else kinds
                          for kinds in (extra, without))
        for kind in (*extra, *without):
            plugins.find("voter", str(kind))  # raises ValueError if there's no such voter
        return [plugins.make("voter", {"kind": kind}) for kind in dict.fromkeys((*self.VOTERS, *extra))
                if kind not in without]

    def new_learner(self):
        """What's learned with voices is kept in a separate file from what's learned without them."""
        self.voices = bool(self.features.voices)
        name = "learned-voices.npz" if self.voices else "learned.npz"
        self.learner = Learner(self.data_dir / name if self.data_dir else None, extra=HOW_MADE)

    def hear(self, second):
        if second is None:  # a pause or a filter can interrupt detection
            self.pause()
        else:
            self.decide(second)
        return parts.Verdict(self.ad, self.why, self.ago if self.ad else 0)

    def decide(self, now):
        title, app = now.program.title or now.program.channel, now.program.app
        new_app = app and self.app and app != self.app
        if new_app:
            self.reset_source()
        self.app = app or self.app
        if now.overruled is not None:
            self.silences.overruled(showed=self.ad and not now.overruled)
        self.second += 1
        heard = self.features.hear(now)
        if self.voices != bool(self.features.voices):  # this computer is too slow for voices
            self.new_learner()
            self.learned.clear()
        self.learner.fit(heard.numbers)
        if new_app or title and title != self.learner.title:
            self.learner.turn_to(title)  # without a title, a new app still means that the last show is over
            if self.music:
                self.clear_history()
        self.music.append(heard.music)
        self.speech.append(heard.speech)
        if self.learner.ready():
            self.learned.append(self.learner.score(heard.numbers))
        else:
            self.learned.clear()
        gap = self.silences.hear(heard.steps, self.ad, now.hiss, heard.quiet_by)
        if self.silences.paused:
            self.pause()
            return
        self.learner.hear(heard.numbers, gap)
        evidence = parts.Evidence(
            program=now.program, in_break=self.ad, age=self.second - self.began if self.ad else 0,
            since_gap=0 if gap else self.since_gap + 1, gap=gap,
            music=tuple(self.music), speech=tuple(self.speech), scores=tuple(self.learned),
            mono=heard.mono, bounce=heard.bounce, embedding=heard.embedding,
            quietest_db=10 * math.log10(max(float(min(heard.steps)), 1e-12)),
            quiet_by=heard.quiet_by, treble_db=heard.treble_db,
            new_stream=self.second - self.streamed if self.streamed is not None else 0, _again=self.features.leveled)
        self.track(evidence, voters.count(self.votes(evidence)))

    def votes(self, evidence):
        """Exclude votes by kind using stands_in_for. A failing voter is disabled for this run."""
        cast, sitting_out = [], set()
        for voter in self.voters.copy():
            try:
                vote = voter.vote(evidence)
                if vote is not None:
                    if not isinstance(vote, parts.Verdict) or type(vote.ad) is not bool or not isinstance(vote.why, str):
                        raise TypeError("expected a Verdict or None")
                    cast.append((voter.kind, vote))
                sitting_out.update(voter.stands_in_for)
            except Exception:
                log.exception("Disabling voter %s", voter.kind)
                self.voters.remove(voter)
        return [vote for kind, vote in cast if kind not in sitting_out]

    def track(self, now, decision):
        """Update the verdict and since_gap. Only a new break or a qualifying gap resets the counter here."""
        starts = not self.ad and decision is not None and decision.ad
        if now.gap or starts:
            self.silences.ads(begins=starts, gap=now.gap)
            if starts:
                self.began = self.second
                self.ago = self.since_gap if not now.gap and self.since_gap <= BEGAN_WITHIN else 0
            self.since_gap = 0
        else:
            self.since_gap += 1
            self.silences.no_ads()
        if decision is not None and decision.ad != self.ad:
            if not decision.ad and 0 < now.new_stream <= voters.STREAM_FOR and now.age >= CUT:
                self.split, self.streamed = self.second, None
            self.ad, self.why = decision.ad, decision.why

    def clear_history(self):
        """Clear recent scores and reset the voters. Keep the elapsed break time."""
        for scores in (self.learned, self.music, self.speech):
            scores.clear()
        self.votes(None)

    def restarted(self):
        """A stream change may be the next ad. Let the voters hear it before restoring sound."""
        self.start_afresh()
        self.silences.restarted()
        if self.ad:
            self.since_gap = 0
        self.streamed = self.second if self.ad or self.second - self.split < SPLITS else None
        return parts.Verdict(self.ad, self.why, self.ago if self.ad else 0)

    def reset_source(self):
        self.pause()
        self.app, self.split, self.streamed = "", -SPLITS, None
        self.silences = Silences()

    def turned_on(self):
        self.reset_source()
        self.learner.turn_to("")  # the last show may be over, so wait for a title or the sound to match one

    def pause(self):
        """End the break on a pause, prolonged silence, or interruption of the audio input."""
        if self.ad:
            self.ad, self.why = False, "paused"
        self.streamed = None
        self.start_afresh()

    def start_afresh(self):
        """Clear short-term evidence without losing learned averages."""
        self.since_gap = BEGAN_WITHIN + 1
        self.clear_history()
        for part in (self.features, self.silences, self.learner):
            part.pause()
