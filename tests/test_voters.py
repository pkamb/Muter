"""Tests the default detector's decisions on made-up evidence, with no sound files. Only DetectorTests uses a
model."""
import unittest
from dataclasses import replace
from unittest.mock import Mock

import numpy as np

from detectors.default import voters
from detectors.default.detector import Detector
from detectors.default.news import LIMIT, OTHERS, READY, SETTLED, TRUSTED, News
from parts import Evidence, Program, Second, Verdict

BREAK = Evidence(program=Program(), in_break=True, age=123, since_gap=5, gap=False,
                 music=(0.0,) * 10, speech=(0.9,) * 10, scores=(), mono=False)


class VoterTests(unittest.TestCase):
    def test_a_return_needs_three_real_scores(self):
        learned = voters.Learned()
        self.assertIsNone(learned.vote(replace(BREAK, scores=(-2.0, -2.0))))
        self.assertFalse(learned.vote(replace(BREAK, scores=(-2.0,) * 3)).ad)

    def test_latest_second_must_support_the_return(self):
        for scores in ((0.1, -0.4, 0.2), (-0.4, 0.2, 0), (0.3, 0.3, -0.1)):
            self.assertIsNone(voters.Learned().vote(replace(BREAK, scores=scores)))
        self.assertEqual(voters.Learned().vote(replace(BREAK, scores=(0.2, 0, -0.5))),
                         Verdict(False, "sounds like the show"))

    def test_a_recent_ad_peak_can_outweigh_a_short_run_of_dialogue(self):
        learned = voters.Learned()
        scores = (1.0,) + (-1.0,) * 7
        talk = replace(BREAK, age=120, since_gap=8, scores=scores)
        self.assertIsNone(learned.vote(talk))
        # The peak can't start a break either.
        self.assertIsNone(learned.vote(replace(talk, in_break=False)))
        for change in (dict(since_gap=7), dict(scores=scores[1:]), dict(scores=scores + (-1.0,)),
                       dict(since_gap=30), dict(age=121)):
            self.assertFalse(learned.vote(replace(talk, **change)).ad)

    def test_no_gap_start_needs_music_and_sustained_ad_scores(self):
        now = replace(BREAK, in_break=False, scores=(3,) * 8)
        self.assertIsNone(voters.Learned().vote(now))
        now = replace(now, music=(0.6,) * 10)
        self.assertIsNone(voters.Learned().vote(replace(now, scores=(3,) * 7)))
        self.assertEqual(voters.Learned().vote(now), Verdict(True, "sounds like ads"))

    def test_a_new_stream_needs_ad_sound_to_start_a_break_and_less_to_go_on_with_one(self):
        stream = voters.Stream()
        now = replace(BREAK, in_break=False, new_stream=3, since_gap=3, scores=(0.5,) * 3)
        self.assertTrue(stream.vote(now).ad)
        for other in (dict(scores=(0.3,) * 3), dict(scores=(0.5,) * 2), dict(scores=()), dict(new_stream=0),
                      dict(new_stream=11)):
            self.assertIsNone(stream.vote(replace(now, **other)))
        now = replace(now, in_break=True, scores=(0.1,) * 3)
        self.assertIsNone(stream.vote(now))
        for other in (dict(scores=(-0.1,) * 3), dict(scores=())):
            self.assertFalse(stream.vote(replace(now, **other)).ad)
            self.assertIsNone(stream.vote(replace(now, since_gap=1, **other)))

    def test_steady_talk_only_votes_while_learning(self):
        self.assertIsNone(voters.Learned().vote(BREAK))
        self.assertEqual(voters.Speech().vote(BREAK), Verdict(False, "steady talk"))
        for now in (replace(BREAK, since_gap=4), replace(BREAK, scores=(0.2,)), replace(BREAK, in_break=False)):
            self.assertIsNone(voters.Speech().vote(now))

    def test_light_background_music_needs_thirty_seconds_without_ad_evidence(self):
        now = replace(BREAK, since_gap=30, music=(0.15,) * 10)
        self.assertFalse(voters.Speech().vote(now).ad)
        for other in (replace(now, in_break=False), replace(now, scores=(0.1,)), replace(now, since_gap=29),
                      replace(now, music=(0.2,)), replace(now, speech=(0.5,))):
            self.assertIsNone(voters.Speech().vote(other))

    def test_mono_learns_from_the_previous_decision_and_pauses_break_the_run(self):
        mono = voters.Mono()
        mono.vote(replace(BREAK, in_break=False, mono=True))
        mono.vote(replace(BREAK, in_break=False, mono=False))
        mono.vote(replace(BREAK, mono=False))
        mono.vote(replace(BREAK, mono=True))
        self.assertEqual(list(mono.show), [True])
        self.assertIsNone(mono.vote(None))
        mono.vote(replace(BREAK, in_break=False))
        self.assertFalse(mono.show)


class CountTests(unittest.TestCase):
    ad = Verdict(True, "ad")
    show = Verdict(False, "show")

    def test_the_majority_wins_and_a_tie_changes_nothing(self):
        for votes in ([], [self.show, self.ad]):
            self.assertIsNone(voters.count(votes))
        for winner, other in ((self.ad, self.show), (self.show, self.ad)):
            self.assertEqual(voters.count([winner]), winner)
            self.assertEqual(voters.count([other, winner, winner]), winner)

    def test_a_silence_is_a_vote_like_any_other(self):
        voter = voters.Silence()
        vote = voter.vote(replace(BREAK, gap=True))
        self.assertTrue(vote.ad)
        self.assertIsNone(voters.count([vote, self.show]))
        self.assertIsNone(voter.vote(BREAK))
        self.assertIsNone(voter.vote(None))

    def test_the_other_voters_leave_a_fresh_sign_of_ads_alone(self):
        mono = voters.Mono()
        mono.show.extend([True] * voters.OWN_SECONDS)
        mono.recent.extend([True] * voters.SAME_FOR)
        fresh = replace(BREAK, since_gap=0, mono=True)
        for now in (fresh, replace(fresh, scores=(-2.0,) * 10)):
            for voter in (voters.Clock(), voters.Learned(), voters.Speech(), mono):
                self.assertIsNone(voter.vote(now), voter.kind)

    def test_mono_and_learned_ad_can_disagree(self):
        mono = voters.Mono()
        mono.show.extend([True] * voters.OWN_SECONDS)
        now = replace(BREAK, scores=(0.9,) * 10, mono=True)
        for _ in range(3):
            same = mono.vote(now)
        learned = voters.Learned().vote(now)
        self.assertFalse(same.ad)
        self.assertTrue(learned.ad)
        self.assertIsNone(voters.count([learned, same]))

    def test_mono_abstains_when_a_full_window_after_the_gap_favors_ads(self):
        mono = voters.Mono()
        mono.show.extend([True] * voters.OWN_SECONDS)
        now = replace(BREAK, mono=True, since_gap=10, scores=(0.1,) * 10)
        for _ in range(3):
            self.assertIsNone(mono.vote(now))
        self.assertIsNone(voters.Learned().vote(now))
        for change in (dict(since_gap=9), dict(scores=now.scores[1:]),
                       dict(scores=(0.0,) + now.scores[1:])):
            self.assertFalse(mono.vote(replace(now, **change)).ad)

    def test_stereo_talk_does_not_end_a_break_in_an_established_mono_show(self):
        mono = voters.Mono()
        self.assertIsNone(mono.vote(BREAK))
        mono.show.extend([True] * voters.OWN_SECONDS)
        speech = voters.Speech().vote(BREAK)
        self.assertFalse(speech.ad)
        self.assertIsNone(voters.count([speech, mono.vote(BREAK)]))
        for now in (replace(BREAK, mono=None), replace(BREAK, in_break=False),
                    replace(BREAK, scores=(-1.0,))):
            self.assertIsNone(mono.vote(now))
        mono.show.extend([False] * voters.OWN_SECONDS)
        self.assertIsNone(mono.vote(BREAK))

    def test_the_clock_ends_a_break_once_there_is_nothing_new(self):
        clock = voters.Clock()
        self.assertIsNone(clock.vote(replace(BREAK, since_gap=64)))
        late = clock.vote(replace(BREAK, since_gap=65))
        self.assertFalse(late.ad)
        self.assertIsNone(clock.vote(replace(BREAK, since_gap=65, in_break=False)))
        # A voter that hears ads can hold a break only as long as it goes on voting.
        self.assertIsNone(voters.count([late, self.ad]))

    def test_a_strong_ad_score_outlasts_the_clock_but_not_forever(self):
        learned = voters.Learned()
        now = replace(BREAK, since_gap=65, scores=(0.9,) * 10)
        self.assertTrue(learned.vote(now).ad)
        self.assertIsNone(learned.vote(replace(now, since_gap=120)))

    def test_music_can_support_a_weak_ad_score_but_never_hold_on_its_own(self):
        now = replace(BREAK, since_gap=65, scores=(0.3,) * 10, music=(0.7,) * 10)
        self.assertTrue(voters.Learned().vote(now).ad)
        for other in (replace(now, scores=()), replace(now, music=(0.1,) * 10), replace(now, since_gap=120)):
            self.assertIsNone(voters.Learned().vote(other))

    def test_stereo_alone_does_not_outlast_the_clock(self):
        mono = voters.Mono()
        mono.show.extend([True] * voters.OWN_SECONDS)
        self.assertTrue(mono.vote(replace(BREAK, since_gap=64)).ad)
        self.assertIsNone(mono.vote(replace(BREAK, since_gap=65)))


class MonoDialogueTests(unittest.TestCase):
    talk = replace(BREAK, mono=True, music=(0.9,) * 5 + (0.0,) * 5)

    def setUp(self):
        import plugins
        self.dialogue = plugins.make("voter", {"kind": "mono-dialogue"})

    def test_clear_mono_speech_returns_before_the_music_leaves_the_ten_second_window(self):
        self.assertIsNone(voters.Speech().vote(self.talk))
        self.assertIsNone(self.dialogue.vote(self.talk))
        self.assertIsNone(self.dialogue.vote(self.talk))
        self.assertFalse(self.dialogue.vote(self.talk).ad)
        for other in (replace(self.talk, since_gap=4), replace(self.talk, scores=(1.0,)),
                      replace(self.talk, music=(0.5,) * 10), replace(self.talk, speech=(0.6,) * 10),
                      replace(self.talk, in_break=False)):
            self.assertIsNone(self.dialogue.vote(other))

    def test_pause_stereo_and_unknown_audio_break_the_run(self):
        for reset in (None, replace(self.talk, mono=False), replace(self.talk, mono=None)):
            self.dialogue.vote(self.talk)
            self.dialogue.vote(self.talk)
            self.assertIsNone(self.dialogue.vote(reset))
            self.assertIsNone(self.dialogue.vote(self.talk))


class ShowMemoryTests(unittest.TestCase):
    show = replace(BREAK, in_break=False, age=0, embedding=(1., 0.))
    back = replace(BREAK, embedding=(2., 0.))
    spot = replace(BREAK, embedding=(0., 1.))

    def setUp(self):
        import plugins
        self.memory = plugins.make("voter", {"kind": "show-memory"})

    def feed(self, second, count):
        for _ in range(count):
            self.assertIsNone(self.memory.vote(second))

    def test_uses_the_minute_before_the_lead_in_and_never_learns_from_ads(self):
        self.feed(self.show, 60)
        self.feed(replace(self.show, embedding=(0., 50.)), 5)
        self.feed(self.spot, 180)
        self.feed(replace(self.spot, gap=True), 1)
        self.feed(self.back, 4)
        self.assertFalse(self.memory.vote(self.back).ad)

    def test_waits_for_a_long_break_or_thirty_seconds_without_a_cue(self):
        self.feed(self.show, 65)
        early = replace(self.back, age=60, since_gap=29)
        self.feed(early, 5)
        self.assertFalse(self.memory.vote(replace(early, since_gap=30)).ad)
        self.feed(replace(self.back, since_gap=0, gap=True), 1)
        self.feed(self.back, 4)
        self.assertFalse(self.memory.vote(replace(self.back, age=120)).ad)

    def test_missing_history_or_reset_cannot_vote(self):
        self.feed(self.show, 64)
        self.feed(self.back, 10)
        self.feed(self.show, 1)
        self.feed(self.back, 4)
        self.assertFalse(self.memory.vote(self.back).ad)
        self.assertIsNone(self.memory.vote(None))
        self.feed(self.back, 10)

    def test_a_weak_match_or_empty_vector_abstains(self):
        self.feed(self.show, 65)
        self.feed(replace(self.back, embedding=(2., 1.)), 10)  # cosine just below 0.90
        self.feed(replace(self.back, embedding=(0., 0.)), 5)
        self.feed(BREAK, 1)
        self.feed(self.back, 10)

    def test_each_break_uses_the_sound_that_led_up_to_it(self):
        self.feed(self.show, 65)
        self.feed(self.back, 4)
        self.assertFalse(self.memory.vote(self.back).ad)
        new_scene = replace(self.show, embedding=(0., 1.))
        returns = replace(self.back, embedding=new_scene.embedding)
        self.feed(new_scene, 65)
        self.feed(self.back, 5)
        self.feed(returns, 4)
        self.assertFalse(self.memory.vote(returns).ad)


class TrebleTests(unittest.TestCase):
    show = replace(BREAK, in_break=False, age=0, since_gap=100, treble_db=-50)
    ad = replace(show, in_break=True, age=10, since_gap=10, treble_db=-46)

    def setUp(self):
        import plugins
        self.vote = plugins.make("voter", {"kind": "treble"}).vote

    def feed(self, now, count):
        for _ in range(count):
            result = self.vote(now)
        return result

    def test_cannot_start_a_break_and_needs_a_program_reference(self):
        self.assertIsNone(self.feed(self.show, 29))
        self.assertIsNone(self.feed(self.ad, 10))
        self.assertIsNone(self.vote(self.show))
        self.assertTrue(self.feed(self.ad, 5).ad)
        self.assertIsNone(self.feed(replace(self.show, treble_db=-20), 5))

    def test_each_cut_and_source_change_discards_old_evidence(self):
        self.feed(self.show, 30)
        self.assertTrue(self.feed(self.ad, 5).ad)
        self.assertIsNone(self.vote(replace(self.ad, gap=True)))
        self.assertIsNone(self.feed(self.ad, 3))
        self.assertTrue(self.vote(self.ad).ad)
        self.vote(None)
        self.assertIsNone(self.feed(self.ad, 10))

    def test_late_vote_needs_a_clear_difference_or_a_recent_cut(self):
        self.feed(self.show, 30)
        late = replace(self.ad, age=voters.LONGEST_AD)
        self.assertIsNone(self.feed(late, 5))
        self.assertTrue(self.feed(replace(late, treble_db=-40), 5).ad)
        quiet = replace(late, treble_db=-55)
        self.assertFalse(self.feed(quiet, 5).ad)
        self.assertIsNone(self.vote(replace(quiet, since_gap=30)))
        self.assertIsNone(self.vote(replace(late, treble_db=None)))
        self.assertIsNone(self.feed(quiet, 4))
        self.assertFalse(self.vote(quiet).ad)

    def test_no_band_information_is_not_a_return(self):
        self.feed(replace(self.show, treble_db=-80), 30)
        late = replace(self.ad, age=voters.LONGEST_AD, treble_db=-80)
        self.assertIsNone(self.feed(late, 5))

    def test_it_does_not_outlast_the_clock(self):
        self.feed(self.show, 30)
        self.assertTrue(self.feed(replace(self.ad, since_gap=64, treble_db=-30), 5).ad)
        self.assertIsNone(self.vote(replace(self.ad, since_gap=65, treble_db=-30)))

    def test_digital_silence_has_no_treble_measurement(self):
        from detectors.default.sound_features import Heard
        heard = Heard(numbers=[-12.], music=0., speech=0., bounce=0., mono=None, steps=[0.] * 40)
        self.assertIsNone(heard.treble_db)
        self.assertEqual(replace(heard, steps=[0.1] * 40).treble_db, -12.)


class SportsTests(unittest.TestCase):
    game = replace(BREAK, program=Program(title="Game"), in_break=False, since_gap=90, bounce=0.05)
    ad = replace(game, bounce=0.0, scores=(1.6,) * 5, music=(0.7,) * 5)
    talk = replace(BREAK, age=40, since_gap=10)

    def setUp(self):
        import plugins
        self.sports = plugins.make("voter", {"kind": "sports"})

    def establish_game(self):
        for _ in range(30):
            self.assertIsNone(self.sports.vote(self.game))

    def test_music_and_ad_scores_need_a_game_and_a_full_window(self):
        self.assertIsNone(self.sports.vote(self.ad))
        self.establish_game()
        for other in (replace(self.ad, since_gap=4), replace(self.ad, scores=(2.0,) * 4),
                      replace(self.ad, scores=(0.1,) * 5), replace(self.ad, music=(0.1,) * 5),
                      replace(self.ad, in_break=True)):
            self.assertIsNone(self.sports.vote(other))
        self.assertTrue(self.sports.vote(self.ad).ad)

    def test_promo_does_not_establish_a_game_during_a_break(self):
        for _ in range(60):
            self.assertIsNone(self.sports.vote(replace(self.game, in_break=True)))
        self.assertIsNone(self.sports.vote(self.ad))

    def test_quiet_cut_needs_a_game_recent_music_and_a_lull_in_play(self):
        cut = replace(self.game, bounce=0, quietest_db=-57, music=(0.8, 0, 0, 0, 0))
        self.assertIsNone(self.sports.vote(cut))
        self.establish_game()
        for _ in range(4):
            self.assertIsNone(self.sports.vote(cut))
        self.assertTrue(self.sports.vote(cut).ad)
        for other in (replace(cut, quietest_db=-55), replace(cut, quietest_db=-61),
                      replace(cut, music=()), replace(cut, music=cut.music + (0,)),
                      replace(cut, bounce=0.05), replace(cut, in_break=True)):
            self.assertIsNone(self.sports.vote(other))
        self.sports.vote(None)
        self.assertIsNone(self.sports.vote(cut))

    def test_early_speech_alone_does_not_end_a_break_in_an_established_game(self):
        speech = voters.Speech().vote(self.talk)
        self.assertFalse(speech.ad)
        self.assertIsNone(self.sports.vote(self.talk))
        self.establish_game()
        hold = self.sports.vote(self.talk)
        self.assertTrue(hold.ad)
        self.assertIsNone(voters.count([speech, hold]))
        # One more vote for the program still wins.
        self.assertFalse(voters.count([hold, speech, Verdict(False)]).ad)
        for change in (dict(since_gap=30), dict(age=121), dict(speech=(0.1,) * 10)):
            self.assertIsNone(self.sports.vote(replace(self.talk, **change)))

    def test_play_before_speech_or_sustained_play_after_it_allows_a_return(self):
        self.establish_game()
        playing = replace(self.talk, bounce=0.05)
        self.assertIsNone(self.sports.vote(replace(playing, since_gap=1)))
        self.assertIsNone(self.sports.vote(self.talk))
        self.sports.vote(replace(self.talk, gap=True, since_gap=0))
        self.assertTrue(self.sports.vote(self.talk).ad)
        for elapsed in (11, 12):
            self.assertTrue(self.sports.vote(replace(playing, since_gap=elapsed)).ad)
        self.assertIsNone(self.sports.vote(replace(playing, since_gap=13)))

    def test_only_nearly_music_free_speech_can_counter_a_trained_return(self):
        self.establish_game()
        # The voice-over starts before a few game-like seconds fool the learner.
        intro = replace(self.talk, scores=(1.0,) * 10, music=(0.005,) * 10)
        self.assertTrue(self.sports.vote(intro).ad)
        back = replace(intro, since_gap=12, bounce=0.3, scores=(-1.0,) * 10)
        learned = voters.Learned().vote(back)
        self.assertFalse(learned.ad)
        self.assertIsNone(voters.count([learned, self.sports.vote(back)]))
        # A music bed lets the learned return through immediately.
        music = replace(back, since_gap=13, music=(0.03,) * 10)
        self.assertIsNone(self.sports.vote(music))
        self.assertFalse(voters.Learned().vote(music).ad)

    def test_voice_over_cannot_carry_across_a_cut_or_begin_late(self):
        self.establish_game()
        late = replace(self.talk, since_gap=16)
        for reset in (replace(self.talk, gap=True, since_gap=0), self.game, None):
            self.assertIsNone(self.sports.vote(late))
            self.assertTrue(self.sports.vote(replace(self.talk, since_gap=15)).ad)
            self.assertTrue(self.sports.vote(late).ad)
            self.assertIsNone(self.sports.vote(reset))
            self.assertIsNone(self.sports.vote(late))
        self.assertIsNone(self.sports.vote(self.talk))

    def test_game_history_expires_on_reset_and_quiet_play(self):
        self.establish_game()
        self.assertIsNone(self.sports.vote(None))
        self.assertIsNone(self.sports.vote(self.ad))
        self.establish_game()
        for _ in range(300):
            self.sports.vote(replace(self.game, bounce=0.0))
        self.assertIsNone(self.sports.vote(self.ad))


TALK, MUSIC = (0.0, 0.9), (0.6, 0.1)  # scores for music and speech


def second(sound=TALK, **more):
    music, speech = sound
    return Evidence(**dict(program=Program(), in_break=False, age=0, since_gap=90, gap=False, music=(music,),
                           speech=(speech,), scores=(), mono=None, quietest_db=-40.0) | more)


class NewsTests(unittest.TestCase):
    pause = second(gap=True, quietest_db=-70.0)
    silence = second(gap=True, quietest_db=-120.0)

    def setUp(self):
        self.news = News()

    def feed(self, now, count):
        return [self.news.vote(now) for _ in range(count)]

    def watch(self, sound, count, age=1):
        """Plays a break one second at a time. Returns each vote: True for ads, False for the show, or None."""
        votes = [self.news.vote(second(sound, in_break=True, age=age + n)) for n in range(count)]
        return [vote and vote.ad for vote in votes]

    def settle(self):
        self.assertEqual(set(self.feed(second(), READY)), {None})

    def begin(self):
        """A break that began with music."""
        self.settle()
        votes = self.feed(second(MUSIC), 8)
        self.assertEqual(votes[:7], [None] * 7)
        self.assertEqual(votes[7], Verdict(True, "music in a talk show"))

    def test_a_pause_in_the_talk_is_not_a_cut_but_a_true_silence_is(self):
        self.assertIsNone(self.news.vote(self.pause))  # it doesn't know the show yet
        self.settle()
        self.assertFalse(self.news.vote(self.pause).ad)
        self.assertIsNone(self.news.vote(self.silence))

    def test_music_that_lasts_begins_a_break_and_talk_ends_it(self):
        self.begin()
        self.assertEqual(self.watch(MUSIC, 20), [True] * 20)
        self.assertEqual(self.watch((0.1, 0.9), 20), [True] * 20)  # talking over quiet music is still an ad
        self.assertEqual(self.watch(TALK, 13), [True] * 11 + [False] * 2)

    def test_a_break_that_music_began_ends_when_the_music_does(self):
        self.begin()
        self.assertEqual(self.watch((0.0, 0.0), 15), [True] * 14 + [False])

    def test_music_cannot_hold_a_break_forever(self):
        self.begin()
        self.assertEqual(self.watch(MUSIC, LIMIT + 5), [True] * (LIMIT - 1) + [False] * 6)

    def test_it_also_ends_breaks_that_a_silence_began(self):
        self.settle()
        self.assertEqual(self.watch(TALK, 12), [None] * 11 + [False])  # the talk before it doesn't count

    def test_other_shows_are_left_to_the_other_voters(self):
        play = second(bounce=0.05)
        for show in (second((0.1, 0.9)), second((0.0, 0.2)), play):
            self.news.vote(None)
            self.feed(show, 100)
            self.assertIsNone(self.news.vote(self.pause))
            self.assertEqual(set(self.feed(second(MUSIC), 10)), {None})
            self.assertEqual(self.news.stands_in_for, ())

    def test_once_a_break_has_a_true_silence_silences_are_trusted_over_music(self):
        self.settle()
        self.assertEqual(self.news.stands_in_for, OTHERS)
        cut = replace(self.silence, in_break=True)
        self.news.vote(replace(cut, age=SETTLED - 1))
        self.assertEqual(self.news.stands_in_for, OTHERS)
        self.news.vote(replace(cut, age=SETTLED))
        self.assertEqual(self.news.stands_in_for, ())
        self.feed(second(), 1)
        self.assertFalse(self.news.vote(self.pause).ad)  # a shallow one is still a pause
        self.assertEqual(set(self.feed(second(MUSIC), 10)), {None})
        self.feed(second(), TRUSTED)
        self.assertEqual(self.news.stands_in_for, OTHERS)

    def test_a_pause_or_another_program_starts_afresh(self):
        self.settle()
        self.assertIsNone(self.news.vote(None))
        self.assertEqual(self.news.stands_in_for, ())
        self.assertIsNone(self.news.vote(self.pause))

    def test_it_listens_again_only_during_a_talk_show(self):
        again = Mock(return_value=TALK)
        self.feed(replace(second((0.3, 0.9)), _again=again), READY + 5)
        again.assert_not_called()
        self.news.vote(None)
        self.feed(replace(second(), _again=again), READY + 5)
        self.assertEqual(again.call_count, 5)


class DetectorTests(unittest.TestCase):
    sound = np.full(96000, 2000, np.int16)

    def test_voters_sit_out_while_another_stands_in_for_them(self):
        detector = Detector(effort="low")
        wrong, right = (Mock(kind=kind, stands_in_for=()) for kind in ("wrong", "right"))
        wrong.vote.return_value, right.vote.return_value = Verdict(True, "wrong"), None
        detector.voters = [wrong, right]
        self.assertTrue(detector.hear(Second(self.sound)).ad)
        right.vote.return_value, right.stands_in_for = Verdict(False, "right"), ("wrong",)
        self.assertEqual(detector.hear(Second(self.sound)), Verdict(False, "right"))
        self.assertEqual(wrong.vote.call_count, 2)  # it still hears everything, to keep up

    def test_a_quiet_second_is_heard_again_at_an_ordinary_loudness_once(self):
        features = Detector(effort="low").features
        features.hear(Second((np.random.default_rng(0).normal(0, 300, 96000)).astype(np.int16)))
        classify = features.yamnet.classify
        features.yamnet.classify = Mock(side_effect=classify)
        self.assertEqual(features.leveled(), features.leveled())
        heard, = features.yamnet.classify.call_args.args
        features.yamnet.classify.assert_called_once()
        self.assertAlmostEqual(float(np.sqrt(np.mean(heard ** 2))), 0.06, places=3)
