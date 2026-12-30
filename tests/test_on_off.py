"""Test automatic changes to detection."""
import datetime
import unittest
from unittest.mock import patch

import on_off


class OnOffTests(unittest.TestCase):
    """Test detection timers and speaker connections starting at noon."""

    def setUp(self):
        self.now = self.jumped = 0.0
        noon = datetime.datetime(2026, 12, 20, 12).timestamp()
        for name, clock in (("monotonic", lambda: 1000 + self.now), ("time", lambda: noon + self.now + self.jumped)):
            self.enterContext(patch.object(on_off.time, name, side_effect=clock))

    def play(self, state, hours, connection=0, hidden=False):
        """Simulate playback and return each change in detection as (time, reason)."""
        turned = []
        for _ in range(round(hours * 60)):
            self.now += 60
            for why in filter(None, (state.check(hidden), state.hear(connection))):
                turned.append((datetime.datetime.fromtimestamp(on_off.time.time()).strftime("%H:%M"), why))
        return turned

    def test_a_whole_day_of_football_isnt_cut_short(self):
        state = on_off.OnOff()
        self.assertFalse(state.on)
        self.assertEqual(self.play(state, 12, 1), [("12:01", "chosen")])
        self.assertTrue(state.on)

    def test_off_at_works_even_if_something_plays_all_night(self):
        state = on_off.OnOff("control")
        state.press()
        self.assertEqual(self.play(state, 40), [])  # no time is set by default
        self.now = 0.0
        state = on_off.OnOff("control", off_at="6:00")
        state.press()
        self.assertEqual(self.play(state, 40), [("06:00", "morning")])
        state.press()
        self.assertEqual(self.play(state, 1), [])
        self.assertTrue(state.on)

    def test_at_that_time_it_waits_for_an_ad_to_end(self):
        state = on_off.OnOff("control", off_at="6:00")
        state.press()
        self.play(state, 17.9)
        self.assertEqual(self.play(state, 0.2, hidden=True), [])
        self.assertEqual(self.play(state, 0.1), [("06:07", "morning")])

    def test_silence_turns_it_off_but_a_pause_doesnt(self):
        state = on_off.OnOff("control")
        state.press()
        self.play(state, 1)
        self.now += 1.5 * 3600
        self.assertEqual(self.play(state, 1), [])
        self.now += 2.5 * 3600
        self.assertEqual(self.play(state, 1), [("18:01", "quiet")])

    def test_the_first_press_of_the_day_turns_it_on(self):
        for left_on in (True, False):
            state = on_off.OnOff("control")
            state.press(left_on)
            self.play(state, 1)
            self.now += 20 * 3600
            self.assertEqual((state.check(), state.on), ("quiet" if left_on else None, False))  # before anything plays
            self.assertTrue(state.press())
            self.assertEqual((state.on, self.play(state, 1)), (True, []))

    def test_setting_the_clock_isnt_a_new_day(self):
        state = on_off.OnOff("control", off_at="6:00")
        state.press()
        self.play(state, 0.1)
        self.jumped = 30 * 3600  # a Raspberry Pi has no clock, so its time is wrong until the network corrects it
        self.assertEqual(self.play(state, 1), [])
        self.assertTrue(state.on)

    def test_turned_off_with_the_button_it_stays_off_when_the_app_changes(self):
        state = on_off.OnOff()
        self.play(state, 1, 1)
        self.assertTrue(state.press())
        self.assertEqual(self.play(state, 1, 2), [])
        self.now += 20 * 60
        self.assertEqual(self.play(state, 0.1, 3), [("14:21", "chosen")])

    def test_with_a_cable_sound_alone_never_turns_it_on(self):
        self.assertEqual(self.play(on_off.OnOff("control"), 48), [])

    def test_always_on_comes_back_after_silence_or_at_that_time(self):
        for quiet, back in ((0, "06:00"), (3 * 3600, "16:01")):
            self.now = 0.0
            state = on_off.OnOff("always", off_at="6:00")
            self.assertEqual((state.on, self.play(state, 1)), (True, []))
            state.press()
            self.now += quiet
            self.assertEqual((self.play(state, 20), state.on), ([(back, "back")], True))

    def test_never(self):
        state = on_off.OnOff("control", off_when_quiet=0)
        state.press()
        self.now += 100 * 3600
        self.assertEqual((self.play(state, 1), state.on), ([], True))

    def test_what_check_says(self):
        self.assertEqual(on_off.OnOff().describe(["press the key", "press the key"]),
                         "Detection is off until you choose Muter as a speaker or press the key. It turns itself off once "
                         "nothing has played for 2 hours.")
        self.assertIn("until you run ./muter on.", on_off.OnOff("control").describe())
        self.assertIn("Detection starts on. To turn it off, press the key or run ./muter off",
                      on_off.OnOff("always").describe(["press the key"]))
