"""Built-in voters and the vote count for the default detector. Each voter can vote for ads,
vote for the program, or abstain. After exclusions, all votes carry equal weight.
"""
from collections import deque
from statistics import fmean

from parts import Verdict, Voter
from .silences import LONGEST_AD

BACK_AFTER = 2      # seconds after a gap before the learner or mono can end a break
WAIT = 5            # seconds after the last gap before steady talk counts
WINDOW = 10         # seconds of speech and music to average
MAX_MUSIC, MIN_SPEECH = 0.1, 0.6
LIGHT_MUSIC, RELAX_AFTER = 0.2, 30

# Learner scores center on -1 for program audio and +1 for ads. Early in a break, require
# a stronger match to the program because ads can contain sustained speech.
SURE, EARLY = 3, 120
SHOW_BELOW, EARLY_BELOW = 0, -0.8
AD_PEAK = 1.0       # the average score of ads
# To start a break without a gap, it takes music as well as a very strong score that lasts.
NO_GAP_FOR, NO_GAP_ADS, AD_MUSIC = 8, 2.0, 0.3
# An infomercial can last over a minute, while the learner keeps hearing ads.
LEARNED_LONGEST, STILL_FOR, STILL_ADS = 120, 10, 0.5

# How many seconds after a new stream it can start a break, and how much it must sound like ads.
STREAM_FOR, STREAM_ADS = 10, 0.4

# Most ads are stereo. Some older shows are almost entirely mono.
OWN, OWN_SECONDS, SAME_FOR = 0.9, 600, 3


class Silence(Voter):
    """Vote for ads on a gap that passed the filters in silences.py."""
    kind = "silence"
    about = "Take a brief silence for the start of an ad"

    def vote(self, now):
        return Verdict(True, "a brief silence") if now is not None and now.gap else None


class Clock(Voter):
    """Vote for the program after LONGEST_AD seconds without a gap. A single ad vote can tie it."""
    kind = "clock"
    about = "Vote for the program after a long stretch without a gap"

    def vote(self, now):
        late = now is not None and now.in_break and now.since_gap >= LONGEST_AD
        return Verdict(False, "ad evidence timed out") if late else None


def still_ads(now):
    """Whether to outlast the clock: yes for a strong score for ads, or a positive one with music, but not forever."""
    if now.since_gap >= LEARNED_LONGEST:
        return False
    score = fmean(now.scores[-STILL_FOR:])
    return score > STILL_ADS or (score > 0 and fmean(now.music[-STILL_FOR:]) > AD_MUSIC)


class Learned(Voter):
    kind = "learned"
    about = "Compare the sound with the current program average and the shared ad average"

    def vote(self, now):
        if now is None or not now.scores:
            return None
        if not now.in_break:
            if (len(now.scores) >= NO_GAP_FOR and fmean(now.scores[-NO_GAP_FOR:]) > NO_GAP_ADS
                    and fmean(now.music[-NO_GAP_FOR:]) > AD_MUSIC):
                return Verdict(True, "sounds like ads")
            return None
        if now.since_gap < BACK_AFTER or len(now.scores) < SURE:
            return None
        threshold = EARLY_BELOW if now.age <= EARLY else SHOW_BELOW
        # One second of speech can lower the average even after the ad score rises again.
        recent = fmean(now.scores[-SURE:])
        if now.scores[-1] < 0 and recent < threshold:
            # A voice-over can sound like the program halfway through an ad. Look back only if the whole window comes
            # after the last gap.
            if (now.age <= EARLY and NO_GAP_FOR <= now.since_gap < RELAX_AFTER
                    and len(now.scores) >= NO_GAP_FOR and max(now.scores[-NO_GAP_FOR:]) >= AD_PEAK):
                return None
            return Verdict(False, "sounds like the show")
        still = recent > STILL_ADS if now.since_gap < LONGEST_AD else still_ads(now)
        return Verdict(True, "sounds like ads") if still else None


def steady_talk(now, music_limit):
    return (now.since_gap >= WAIT and len(now.music) >= WAIT
            and fmean(now.music) < music_limit and fmean(now.speech) > MIN_SPEECH)


class Speech(Voter):
    kind = "speech"
    about = "Vote for the program on steady speech until the learner is ready"

    def vote(self, now):
        """Used until the learner is ready. After that, an ad with talk shouldn't outvote the learner."""
        if now is None or not now.in_break or now.scores:
            return None
        limit = LIGHT_MUSIC if now.since_gap >= RELAX_AFTER else MAX_MUSIC
        if steady_talk(now, limit):
            return Verdict(False, "steady talk")
        return None


class Mono(Voter):
    kind = "mono"
    about = "Tell a mono show from its stereo ads"

    def __init__(self):
        self.show = deque(maxlen=OWN_SECONDS)
        self.recent = deque(maxlen=SAME_FOR)

    def vote(self, now):
        if now is None:
            self.recent.clear()
            self.show.clear()
            return None
        # in_break describes the previous second. Use that second's mono flag for the program baseline.
        if not now.in_break and self.recent and self.recent[-1] is not None:
            self.show.append(self.recent[-1])
        self.recent.append(now.mono)
        if (not now.in_break or now.since_gap < BACK_AFTER or now.mono is None
                or len(self.show) < OWN_SECONDS / 4 or fmean(self.show) < OWN):
            return None
        # A stereo voice-over can fool the speech voter. Once the learner is ready, it already considers the width of
        # the sound, so don't count that twice.
        if not now.scores and not now.mono:
            return Verdict(True, "still stereo during a mono show") if now.since_gap < LONGEST_AD else None
        if len(self.recent) == SAME_FOR and all(self.recent):
            # Mono ads can fool this voter. Abstain if every score in a full window after the last gap points to ads.
            if (now.since_gap >= STILL_FOR and len(now.scores) >= STILL_FOR
                    and min(now.scores[-STILL_FOR:]) > 0):
                return None
            return Verdict(False, "still sounds like the show")
        return None


class MonoDialogue(Voter):
    """Vote for the program on clear mono dialogue while the learner has no scores."""
    kind = "mono-dialogue"
    about = "Bring speech back sooner on mono programs carried in stereo"

    def __init__(self):
        self.consecutive = 0

    def vote(self, now):
        if now is None or not now.mono:
            self.consecutive = 0
            return None
        self.consecutive += 1
        # The speech voter averages ten seconds, which can still include the ad.
        if (now.in_break and not now.scores and now.since_gap >= WAIT and len(now.music) >= WAIT
                and self.consecutive >= SAME_FOR
                and fmean(now.speech[-WAIT:]) > 0.8 and fmean(now.music[-WAIT:]) < MAX_MUSIC):
            return Verdict(False, "clear mono dialogue")
        return None


class Stream(Voter):
    """Some apps play their ads as a separate stream, with no silence before it. But a new stream also starts when
    someone changes channels."""
    kind = "stream"
    about = "Listen for ads when an app starts a new stream by itself"

    def vote(self, now):
        if now is None or not 0 < now.new_stream <= STREAM_FOR:
            return None
        score = fmean(now.scores[-SURE:]) if len(now.scores) >= SURE else None
        if not now.in_break:
            return Verdict(True, "a new stream that sounds like ads") if score is not None and score > STREAM_ADS else None
        # If the break began just before the new stream, or there was a gap since, it takes less to continue it.
        if now.new_stream >= SURE and now.since_gap >= now.new_stream and (score is None or score <= 0):
            return Verdict(False, "a new stream that doesn't sound like ads")
        return None


def count(votes):
    """The side with more votes, and the reason its first voter gave. None for a tie or no votes, which changes
    nothing."""
    ads = sum(vote.ad for vote in votes)
    if 2 * ads == len(votes):
        return None
    return next(vote for vote in votes if vote.ad == (2 * ads > len(votes)))
