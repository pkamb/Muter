"""Test how verdicts, filters, and viewer commands affect State.hide."""
import os
import unittest
from functools import partial
from unittest.mock import Mock, patch

import on_off
import settings
from commands import Commands
from parts import Control, Program, Verdict
from state import MAX_BREAK, SAME_BREAK, State
from sound import Wanted


class StateTests(unittest.TestCase):
    def test_hides_ads_and_shows_the_program(self):
        state = State()
        self.assertFalse(state.hide)
        state.heard(Verdict(True, "gap"))
        self.assertTrue(state.hide)
        self.assertEqual(state.why(True), "Mute applied (gap)")
        state.heard(Verdict(False))
        self.assertFalse(state.hide)
        self.assertEqual(state.why(False), "Restored TV (program resumed)")

    def test_a_stuck_detector_cannot_renew_the_automatic_limit(self):
        state = State()
        with patch("state.time.monotonic") as clock:
            for second in range(2 * MAX_BREAK):
                clock.return_value = second
                state.heard(Verdict(True), until=second + 5)
                self.assertEqual(state.hide, second < MAX_BREAK)
            self.assertIn("time limit", state.why(False))
            state.viewer_hid("a key")
            self.assertTrue(state.hide)
            state.viewer_showed("a key")
            state.heard(Verdict(False))
            clock.return_value += 1
            state.heard(Verdict(True))
            self.assertFalse(state.hide)
            state.heard(Verdict(False))
            clock.return_value += SAME_BREAK
            state.heard(Verdict(False))
            state.heard(Verdict(True))
            self.assertTrue(state.hide)

    def test_losing_the_detector_preserves_viewer_decisions(self):
        state = State()
        state.heard(Verdict(True))
        state.viewer_showed("a key")
        state.until = 0
        state.heard(Verdict(True))
        self.assertFalse(state.hide)
        state.heard(Verdict(False))
        state.viewer_hid("a key")
        state.heard(Verdict(True))
        state.until = 0
        self.assertTrue(state.hide)

    def test_with_only_input_it_works_only_on_a_known_match(self):
        state = State(only_input="hdmi1")
        state.heard(Verdict(True))
        self.assertFalse(state.hide or state.listening)
        self.assertIn("Listening allowed", state.switched("hdmi1"))
        self.assertTrue(state.listening)
        self.assertFalse(state.hide)  # wait for audio from this input
        state.viewer_hid("a key")
        self.assertIn("Waiting for hdmi1", state.switched(""))  # the selected input is unknown
        self.assertFalse(state.hide or state.here)
        state.switched("hdmi1")
        self.assertFalse(state.by_hand)

    def test_a_decision_that_came_too_late_never_counts(self):
        state = State()
        state.heard(Verdict(True), until=0)
        self.assertFalse(state.hide)
        state.heard(Verdict(False))
        self.assertFalse(state.hide)

    def test_unmuting_shows_the_rest_of_this_break_only(self):
        state = State()
        state.heard(Verdict(True))
        self.assertIn("rest of this break", state.viewer_showed("the remote"))
        self.assertFalse(state.hide)
        with patch("state.time.monotonic") as clock:
            for now, ad in ((0, False), (5, True), (30, False), (89, False), (89.5, True)):
                clock.return_value = now
                state.heard(Verdict(ad))  # a quiet ad can prompt a brief program verdict
                self.assertFalse(state.hide, now)
            for now, ad, hide in ((100, False, False), (160, False, False), (161, True, True)):
                clock.return_value = now
                state.heard(Verdict(ad))  # a minute of program verdicts ends the show override
                self.assertIs(state.hide, hide, now)

    def test_a_viewer_who_unmuted_before_muter_did_keeps_the_rest_of_the_break(self):
        state = State()
        state.heard(Verdict(True))
        state.heard(Verdict(False))
        state.viewer_was_first()
        state.heard(Verdict(True))
        self.assertFalse(state.hide)

    def test_muting_the_program_hides_it_until_its_unmuted(self):
        state = State()
        state.viewer_hid("the remote")
        self.assertTrue(state.hide)
        state.heard(Verdict(True))
        state.heard(Verdict(False))
        self.assertTrue(state.hide)
        self.assertEqual(state.why(True), "Mute applied (by hand)")
        state.viewer_showed("the remote")
        self.assertFalse(state.hide)
        state.heard(Verdict(True))
        self.assertTrue(state.hide)  # it was the program that was unmuted, not this break

    def test_rehiding_a_break_restores_remote_control(self):
        state = State()
        state.heard(Verdict(True))
        state.viewer_showed("a key")
        state.viewer_hid("a key")
        self.assertFalse(state.skipping)
        self.assertTrue(state.hide)

    def test_says_when_the_viewer_overrules_the_detector(self):
        state = State()
        for ad, act, overruled in ((True, state.viewer_showed, False), (False, state.viewer_hid, True),
                                   (True, state.viewer_showed, None),  # a manual hide preceded the break
                                   (False, state.viewer_showed, None), (True, state.viewer_hid, None)):
            state.heard(Verdict(ad))
            state.overruled = None
            act("the remote")
            self.assertIs(state.overruled, overruled, (ad, act))

    def test_off_hides_nothing_and_forgets_what_the_viewer_did(self):
        state = State(on_off.OnOff("control"))
        state.heard(Verdict(True))
        self.assertFalse(state.hide)
        state.on_off.press(True)
        self.assertEqual(state.pressed("the key"), "Turned on with the key")
        self.assertFalse(state.hide)
        state.heard(Verdict(True))
        state.viewer_showed("the remote")
        state.on_off.press(False)
        state.pressed("the key")
        self.assertFalse(state.hide)
        self.assertEqual(state.why(False), "Restored TV: Muter is off")
        state.on_off.press(True)
        state.pressed("the key")
        self.assertFalse(state.hide)

    def test_how_turning_on_or_off_is_shown(self):
        state = State()
        for how, playing, cut in (("chosen", True, False), ("morning", True, False), ("quiet", False, None)):
            state.turned(how, playing)
            self.assertIs(state.confirm, cut, how)
        state.pressed("a command")
        self.assertIs(state.confirm, False)
        state.pressed("the key", sound_cue=True)
        self.assertIs(state.confirm, True)

    def test_app_lists_in_the_plan(self):
        apps = ("News", "Sports", "Films")
        self.assertEqual(State(include_apps=apps[:2]).where, "only in News and Sports")
        self.assertEqual(State(include_apps=apps).where, "only in News, Sports, and Films")
        self.assertEqual(State(exclude_apps=apps).where, "in every app but News, Sports, and Films")

    def test_shows_ads_in_an_app_that_isnt_chosen(self):
        state = State(include_apps=["Sports"])
        self.assertEqual(state.where, "only in Sports")
        state.heard(Verdict(True))
        self.assertFalse(state.hide)  # only a positive match allows automatic muting
        state.told(Program(app="Sports"))
        self.assertFalse(state.hide)
        state.heard(Verdict(True))
        self.assertTrue(state.hide)
        self.assertEqual(state.told(Program(app="films")), "App filter leaves ads alone")
        self.assertFalse(state.hide)
        self.assertEqual(state.why(False), "Restored TV: ads are left alone in this app")
        state.viewer_hid("the key")
        self.assertTrue(state.hide)  # unless someone asks
        state = State(exclude_apps=["Films"])
        self.assertEqual(state.where, "in every app but Films")
        state.heard(Verdict(True))
        self.assertTrue(state.hide)  # An unknown app is not excluded.
        state.told(Program(app="Films"))
        self.assertFalse(state.hide)


class CommandTests(unittest.TestCase):
    """The commands that a control can send (commands.py)."""

    def setUp(self):
        self.state = State(on_off.OnOff("control"))
        self.tv = Mock(wanted=Wanted(), notes=[], hidden=False, progress="")
        self.tv.want = lambda wanted, screen: setattr(self.tv, "wanted", wanted)
        self.commands = Commands(self.state, self.tv, partial(settings.change, []))
        self.key = Control()

    def do(self, command):
        return self.commands.do(command, self.key)

    def test_turning_on_and_off(self):
        self.assertEqual(self.do("on"), ("Turned on with the control", "Muter is on."))
        self.assertEqual(self.do("on"), (None, "Muter is on."))
        self.assertEqual(self.do("toggle"), ("Turned off with the control", "Muter is off."))
        self.assertEqual(self.do("status"), (None, "Muter is off."))

    def test_status_reports_pending_restoration_even_when_off(self):
        self.tv.progress = "Restoring the previous settings."
        self.assertIn(self.tv.progress, self.do("status")[1])

    def test_showing_and_hiding_this(self):
        with self.assertRaisesRegex(ValueError, "turn it on first"):
            self.do("hide")
        self.do("on")
        self.do("flip")  # it missed an ad
        self.assertTrue(self.state.hide)
        self.tv.hidden = True
        self.assertEqual(self.do("status"), (None, "Muter is on, and hiding this."))
        self.do("show")
        self.state.heard(Verdict(True))
        self.assertTrue(self.state.hide)
        self.do("flip")  # it isn't an ad
        self.assertFalse(self.state.hide)

    def test_changing_a_setting(self):
        self.enterContext(patch.dict(os.environ, {"MUTER_SETTINGS": "/nowhere/settings.toml"}))
        said, answer = self.do("set sound=lower")
        self.assertIn("sound=lower", answer)
        self.assertEqual(self.tv.wanted.sound, "lower")
        said, answer = self.do("set apps.exclude=Plex, Films")
        self.assertIn("Films", answer)
        self.assertNotIn("Films", said)
        self.assertEqual((self.tv.wanted.sound, self.state.exclude_apps), ("lower", ("Plex", "Films")))
        for wrong, why in (("set sound=loud", "Sound is"), ("set audio_input=line", "restart Muter"), ("set volume=3", "Unknown"),
                           ("set apps.include=MLB", "not both"), ("set", "commands are"), ("dance", "commands are")):
            with self.assertRaisesRegex(ValueError, why):
                self.do(wrong)
        self.assertEqual((self.tv.wanted.sound, self.state.exclude_apps), ("lower", ("Plex", "Films")))  # as before


class ProgramTests(unittest.TestCase):
    def test_fills_in_what_it_doesnt_know(self):
        box = Program(title="The Game", app="Sports", more={"genre": "Football"})
        sound = Program(title="Episode 3", channel="ESPN", more={"genre": "?", "year": 2026})
        self.assertEqual(box | sound, Program(title="The Game", channel="ESPN", app="Sports",
                                              more={"genre": "Football", "year": 2026}))

    def test_says_it_in_words(self):
        for program, words in ((Program(), ""), (Program(app="Sports"), "Sports"), (Program(channel="ESPN"), "ESPN"),
                               (Program(title="The Game", channel="ESPN", app="Sports"), "The Game (ESPN), in Sports")):
            self.assertEqual(str(program), words)
