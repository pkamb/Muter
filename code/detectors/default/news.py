"""For sustained talk with little evidence of play, use music and speech to judge breaks.
Pauses between sentences can trigger the silence voter. This voter can counter those gaps and
temporarily exclude conflicting votes. A digital cut during a break can restore normal voting.
"""
from collections import deque

from parts import Verdict, Voter
from .silences import ZERO
from .sports import PLAY_SCORE

# Measure the share of clear speech and signs of play in recent program audio.
HISTORY, READY, TALK, PLAY = 300, 30, 0.7, 0.05
MUSIC, NO_MUSIC, SPEECH = 0.2, 0.05, 0.6  # scores for a second of music, and for clear talk, with no music under it
STARTS = 8, 10  # a break starts when 8 of the last 10 seconds had music
RETURNS = 12, 15  # a break ends when 12 of the last 15 seconds were clear talk
LIMIT = 360  # treat sustained music this long as part of the program
SETTLED, TRUSTED = 30, 2700  # how many seconds into a break a true silence counts, and for how many seconds it's remembered

# While this voter leads, stands_in_for excludes voters that may mistake ad speech for program audio.
OTHERS = ("learned", "speech", "mono", "mono-dialogue", "show-memory")


class News(Voter):
    kind = "news"
    about = "Use music and speech to judge breaks in talk-heavy programs"

    def __init__(self):
        self.second = 0
        self.forget()

    def forget(self):
        self.show = deque(maxlen=HISTORY)  # clear speech and signs of play for each second outside breaks
        self.recent = deque(maxlen=RETURNS[1])  # scores of the last seconds for music and speech
        self.quietest = deque(maxlen=2)
        self.all_talk = self.began_it = False  # mostly speech, and whether this voter started the break
        self.music = 0  # seconds since lasting music began, or 0
        self.silent = None  # last qualifying digital silence during a break

    @property
    def leads(self):
        return self.all_talk and (self.silent is None or self.second - self.silent >= TRUSTED)

    @property
    def stands_in_for(self):
        return OTHERS if self.leads else ()

    def vote(self, now):
        if now is None:
            self.forget()
            return None
        self.second += 1
        heard = now.music[-1], now.speech[-1]
        # Music under a voice is easier to hear at a normal loudness.
        self.recent.append(now.leveled() if self.all_talk else heard)
        starts = self.follow_music()
        self.quietest.append(now.quietest_db)
        silent = now.gap and min(self.quietest) < ZERO
        if now.in_break:
            return self.during_break(now, silent)

        self.began_it = False
        self.show.append((clear_talk(heard), now.bounce >= PLAY_SCORE))
        if len(self.show) >= READY:
            talk, play = (sum(kind) / len(self.show) for kind in zip(*self.show))
            self.all_talk = talk >= TALK and play < PLAY
        if not self.all_talk or silent:
            return None
        if starts and self.leads:
            self.began_it = True
            return Verdict(True, "music in a talk show")
        return Verdict(False, "a pause in the talk") if now.gap else None

    def during_break(self, now, silent):
        """Music keeps a break going, and clear talk ends it. If music began the break, it also ends when the music
        does."""
        if silent and now.age >= SETTLED and not self.began_it:
            self.silent = self.second
        if not self.leads:
            return None
        if 0 < self.music <= LIMIT:
            return Verdict(True, "music in a talk show")
        over = self.began_it or now.age >= RETURNS[0] and self.talking()
        return Verdict(False, "talk again") if over else None

    def talking(self):
        return len(self.recent) == RETURNS[1] and sum(map(clear_talk, self.recent)) >= RETURNS[0]

    def follow_music(self):
        """Whether lasting music has just begun."""
        if self.music:
            quiet = all(music < NO_MUSIC for music, _ in self.recent)
            self.music = 0 if quiet or self.talking() else self.music + 1
            return False
        need, window = STARTS
        recent = list(self.recent)[-window:]
        self.music = int(len(recent) == window and sum(music >= MUSIC for music, _ in recent) >= need)
        return self.music > 0


def clear_talk(second):
    music, speech = second
    return music < NO_MUSIC and speech > SPEECH
