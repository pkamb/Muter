"""Decide whether to apply the configured sound and screen changes. State has no device, audio, or file I/O.

The detector can still report ads after the viewer asks to hear a break. Keep its verdict and
the viewer's override separate so the next update can't immediately mute the same break again.
loop.py reads hide and applies the decision.
"""
import time
from math import inf

from parts import Program, Status, Verdict, word_list
from on_off import OnOff

MAX_BREAK = 15 * 60  # seconds one automatic break can keep the program hidden
SAME_BREAK = 60  # seconds without an ad verdict before treating the next ad as a new break

# Log messages for automatic changes to detection (OnOff).
TURNED = {"chosen": "Turned on: it was chosen as a speaker",
          "back": "Turned back on by itself", "quiet": "Turned off by itself, as nothing had played for a while",
          "morning": "Turned off by itself, at the time in the settings"}


class State:
    def __init__(self, on_off=None, include_apps=(), exclude_apps=(), only_input=""):
        """Passing no OnOff object here selects "always". Settings.make_on_off() chooses the
        default for settings.toml based on the audio input."""
        self.on_off, self.include_apps, self.exclude_apps = on_off or OnOff("always"), include_apps, exclude_apps
        self.only_input = only_input
        self.input = ""        # selected device input, or "" if unknown
        self.program = Program()  # what's on, if known
        self.session = 0  # a result from an earlier input, app, or activation must be discarded
        self.verdict = Verdict(False)  # the detector's latest verdict. During a break, the one that began it
        self.until = 0  # when that verdict is too old to use, if no newer one arrives
        self.limit = None  # absolute deadline, independent of fresh ad verdicts
        self.skipping = False  # the viewer asked to leave the rest of this break alone
        self.back_since = None  # start of consecutive program verdicts, or None during ads
        self.by_hand = False   # manual hide, independent of the detector's verdict
        self.overruled = None  # whether the viewer just hid (True) or showed (False) it against the detector's verdict
        self.confirm = None    # True allows a sound cue, False allows only a visual cue, None skips confirmation

    @property
    def on(self):
        return self.on_off.on

    @property
    def hide(self):
        """Whether Muter should apply the break settings. Manual hide bypasses the app filter."""
        return self.on and self.at_input and (self.by_hand or self.ad and not self.skipping and self.in_app)

    @property
    def listening(self):
        return self.on and self.here

    @property
    def here(self):
        """Whether the selected input and app pass their filters."""
        return self.at_input and self.in_app

    @property
    def at_input(self):
        """With only_input set, require a known match. Muter stops checking when detection is off."""
        return not self.only_input or self.on and self.input == self.only_input

    @property
    def in_app(self):
        """Whether to hide ads in the current app. With `include_apps`, the app must be known and listed."""
        def among(names):
            return self.program.app.lower() in map(str.lower, names)
        return among(self.include_apps) if self.include_apps else not among(self.exclude_apps)

    @property
    def unknown_app(self):
        return ("Waiting for a matching app before hiding ads" if self.include_apps else
                "Ads can still be hidden when the app is unknown")

    @property
    def where(self):
        """Which apps Muter hides ads in, in words."""
        if self.include_apps:
            return f"only in {word_list(self.include_apps)}"
        if self.exclude_apps:
            return f"in every app but {word_list(self.exclude_apps)}"
        return "in every app"

    def status(self, hidden):
        """Report actual device state (`hidden`), which can lag behind the requested state (`hide`)."""
        return Status(self.on, hidden, self.program, self.here, self.verdict.ago if hidden else 0)

    def reset_detection(self):
        self.session += 1
        self.verdict, self.until, self.limit = Verdict(False), 0, None
        self.skipping, self.overruled, self.back_since = False, None, None
        self.on_off.fresh = True

    def switched(self, input):
        """The device with only_input reported its selected input, or "" if unknown."""
        self.reset_detection()
        self.input = input
        if self.on:
            if not self.at_input:
                self.by_hand, self.overruled = False, None
            return (f"Selected input: {input or 'unknown'}. "
                    + ("Listening allowed." if self.at_input else f"Waiting for {self.only_input}."))

    def told(self, program):
        """A device or the audio input reported what's on."""
        allowed, previous = self.in_app, self.program.app
        self.program = program
        if allowed != self.in_app or previous and program.app and previous != program.app:
            self.reset_detection()
        if self.on and allowed != self.in_app:
            return "App filter allows ads to be hidden" if self.in_app else "App filter leaves ads alone"

    @property
    def ad(self):
        """Whether the detector's ad verdict is still valid."""
        return self.verdict.ad and time.monotonic() < self.until

    def heard(self, verdict, until=inf):
        """The detector's verdict on the latest second, and when it expires."""
        if not (verdict.ad and self.ad):  # an ongoing break keeps its first reason and start time
            self.verdict = verdict
        now = time.monotonic()
        if verdict.ad:
            if self.limit is None:
                self.limit = now + MAX_BREAK
            self.until = min(until, self.limit)
            self.back_since = None
        else:
            if self.back_since is None:
                self.back_since = now
            if now - self.back_since >= SAME_BREAK:
                self.skipping, self.limit = False, None  # the next ad starts a new break

    def viewer_showed(self, by):
        if self.ad and not self.by_hand:
            self.overruled = False
        self.skipping, self.by_hand = self.ad, False
        return f"Shown with {by}" + (": showing the rest of this break" if self.ad else "")

    def viewer_was_first(self):
        """Muter tried to bring the sound back, and the viewer already had. If the ads continue after all, leave them
        showing."""
        if self.on and not self.ad:
            self.skipping = True

    def viewer_hid(self, by):
        self.skipping, self.by_hand = False, True
        if not self.ad:
            self.overruled = True
        return f"Hidden with {by}, until it's shown again"

    def turned(self, how, playing=True):
        """Detection changed automatically. Allow a visual cue if someone may be watching."""
        self.reset_detection()
        self.by_hand = False
        self.confirm = False if playing else None
        return TURNED[how]

    def pressed(self, by, sound_cue=False):
        """The viewer turned detection on or off."""
        self.reset_detection()
        self.by_hand = False
        self.confirm = sound_cue
        return f"Turned {'on' if self.on else 'off'} with {by}"

    def why(self, hidden):
        """Explain why Muter applied or restored the break settings."""
        if hidden:
            return f"Mute applied ({'by hand' if self.by_hand else self.verdict.why or 'detector'})"
        if not self.on:
            return "Restored TV: Muter is off"
        if not self.at_input:
            return "Restored TV: waiting for the selected input"
        if not self.in_app:
            return "Restored TV: ads are left alone in this app"
        if self.skipping:
            return "Restored TV by hand"
        if self.limit is not None and time.monotonic() >= self.limit:
            return "Restored TV: automatic break reached its time limit"
        return f"Restored TV ({'detector stopped responding' if self.verdict.ad else self.verdict.why or 'program resumed'})"
