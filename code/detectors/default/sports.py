"""Use recent signs of play to recognize ads with music or voice-overs during a game."""
from collections import deque
from statistics import fmean

from parts import Verdict, Voter
from . import voters
from .silences import SILENCE

# YAMNet's score for a bouncing ball also rises in football and baseball. One hit could be a promo, so this looks for
# repeated hits in the last five minutes of program audio.
PLAY_SCORE, PLAY_SECONDS, HISTORY = 0.02, 30, 300
WINDOW, AD_SCORE, MUSIC = 5, 1.5, 0.5
DIP = -55  # dBFS. Some broadcasts dip to this at the start of a break without going silent
VOICE_BY, PLAY_BACK = 15, 3  # seconds in which to hear a voice-over, and seconds of play that outweigh it
VOICE_ONLY = 0.01  # the most music on average, when disagreeing with the learner


class Sports(Voter):
    kind = "sports"
    about = "Catch musical ads and keep voice-overs muted during a game"

    def __init__(self):
        self.play = deque(maxlen=HISTORY)
        self.reset_spot()

    def reset_spot(self):
        self.voiceover = False
        self.play_in_spot = 0

    def vote(self, evidence):
        if evidence is None:
            self.play.clear()
            self.reset_spot()
            return None
        if evidence.in_break:
            return self.during_break(evidence)

        self.reset_spot()
        self.play.append(bool(evidence.bounce >= PLAY_SCORE))
        if sum(self.play) < PLAY_SECONDS:
            return None
        # Music right after a dip can start a break. But the learner and the clock don't use these weaker dips, above
        # all while an ad is playing.
        if (SILENCE <= evidence.quietest_db + evidence.quiet_by < DIP and not any(list(self.play)[-WINDOW:])
                and max(evidence.music[-WINDOW:], default=0) > MUSIC):
            return Verdict(True, "music and a quiet cut during a game")
        # Ignore music from the last ad just as play resumes.
        if (evidence.since_gap >= WINDOW and len(evidence.scores) >= WINDOW
                and fmean(evidence.scores[-WINDOW:]) > AD_SCORE
                and fmean(evidence.music[-WINDOW:]) > MUSIC):
            return Verdict(True, "music and ad sound during a game")
        return None

    def during_break(self, now):
        if now.gap:
            self.reset_spot()
            return None
        if now.age > voters.EARLY or now.since_gap >= voters.RELAX_AFTER or sum(self.play) < PLAY_SECONDS:
            return None
        # Count play inside this spot separately. A sports promo mustn't establish a game for the next break.
        self.play_in_spot += bool(now.bounce >= PLAY_SCORE)
        # Once the learner is ready, disagree with it only if the speech has almost no music under it.
        music_limit = VOICE_ONLY if now.scores else voters.MAX_MUSIC
        if not voters.steady_talk(now, music_limit):
            return None
        if now.since_gap <= VOICE_BY and not self.play_in_spot:
            self.voiceover = True
        if self.voiceover and self.play_in_spot < PLAY_BACK:
            return Verdict(True, "voice-over during a game")
        return None
