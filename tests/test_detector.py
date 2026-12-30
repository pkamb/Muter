"""Tests the default detector on generated sound: what it learns, and what it does with each kind of sound."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import numpy as np

import plugins
from detectors.default import voters
from detectors.default.detector import Detector
from detectors.default.learner import Learner
from parts import Program, Second, Verdict


class DetectorTests(unittest.TestCase):
    def test_titles_help_only_during_this_run_but_averages_survive_a_restart(self):
        rng = np.random.default_rng(0)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "learned.npz"
            learner = Learner(path)

            def show(sounds_like, title="", minutes=12):
                if title:
                    learner.turn_to(title)
                for _ in range(minutes * 60):
                    learner.hear(rng.normal(sounds_like, 1, 50), False)
            learner.add_ads(list(rng.normal(-5, 1, (70, 50))))
            show(0, "A")
            self.assertTrue(learner.ready())
            learner.turn_to("B")
            self.assertFalse(learner.ready())
            show(5)
            self.assertEqual([show[3] for show in learner.shows], [["A"], ["B"]])
            show(0, "C")  # same sound as A
            self.assertEqual([show[3] for show in learner.shows], [["A", "C"], ["B"]])
            learner.turn_to("B")
            self.assertEqual((learner.on, learner.ready()), (1, True))
            show(0)  # audio can override an incorrect title
            self.assertEqual((learner.on, learner.shows[0][3][-1]), (0, "B"))
            learner.hear(np.zeros(50), True)
            with np.load(path) as saved:
                stats = dict(saved)
            self.assertEqual(set(stats), {"shows", "counts", "used", "ads", "ads_count", "spread",
                                          "counted", "chunks"})
            self.assertTrue(all(np.issubdtype(value.dtype, np.number) for value in stats.values()))
            self.assertEqual(stats["shows"].shape, (2, 50))
            self.assertEqual(stats["ads"].shape, (50,))
            restarted = Learner(path)
            self.assertFalse(restarted.ready())  # another show may be on
            self.assertEqual([show[3] for show in restarted.shows], [[], []])
            np.testing.assert_array_equal(restarted.shows[0][0], learner.shows[0][0])
            np.testing.assert_array_equal(restarted.ads, learner.ads)
            restarted.turn_to("B")
            self.assertIsNone(restarted.on)
            restarted.add_show(rng.normal(5, 1, (120, 50)))  # match the other group by sound alone
            self.assertEqual((restarted.on, restarted.ready()), (1, True))

    def test_starts_afresh_if_what_it_learned_is_damaged(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "learned.npz"
            learner = Learner(path)
            learner.add_ads([np.ones(50)] * 70)
            learner.add_show([np.zeros(50)] * 400)
            learner.save()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            saved = path.read_bytes()
            for damaged in (b"", saved[:len(saved) // 2], saved.replace(b"ads.npy", b"xxx.npy")):
                path.write_bytes(damaged)
                with self.assertLogs("muter", "WARNING"):
                    learner = Learner(path)
                self.assertEqual((learner.shows, learner.ads_count), ([], 0))
                learner.hear(np.ones(50), False)

    def test_goes_on_if_it_cant_save(self):
        learner = Learner("/nowhere/learned.npz")
        learner.add_ads([np.ones(50)] * 70)
        learner.add_show([np.zeros(50)] * 400)
        with self.assertLogs("muter", "WARNING"):
            learner.save()
        self.assertTrue(learner.ready())
        with self.assertNoLogs("muter"):
            learner.save()

    def test_the_detector_turns_to_a_new_title_or_app_once(self):
        detector = Detector(effort="low")
        sound = np.full(96000, 2000, np.int16)
        with patch.object(detector.learner, "turn_to", wraps=detector.learner.turn_to) as turned:
            for program in (Program(), Program(channel="ESPN"), Program(title="The Game", channel="ESPN"), Program(),
                            Program(title="The Game"),  # nothing known for a moment isn't a change
                            Program(app="One"), Program(), Program(app="One"), Program(app="Two")):
                detector.hear(Second(sound, program))
        self.assertEqual(turned.call_args_list, [call("ESPN"), call("The Game"), call("")])

    def test_learning_ads_requires_two_gaps_without_an_interruption(self):
        learner = Learner()
        row = np.ones(8)
        for interrupt in (learner.pause, lambda: learner.turn_to("new")):
            for _ in range(30):
                learner.hear(row, False)
            learner.hear(row, True)
            self.assertEqual(learner.ads_count, 0)
            interrupt()
        for _ in range(2):
            for _ in range(30):
                learner.hear(row, False)
            learner.hear(row, True)
        self.assertEqual(learner.ads_count, 28)

    def test_a_new_app_releases_the_break_and_forgets_recent_stream_changes(self):
        detector = Detector(effort="low")
        sound = np.full(96000, 2000, np.int16)
        detector.hear(Second(sound, Program(app="one")))
        detector.ad, detector.streamed = True, 1
        self.assertTrue(detector.hear(Second(sound, Program())).ad)
        self.assertFalse(detector.hear(Second(sound, Program(app="two"))).ad)
        self.assertIsNone(detector.streamed)

    def test_a_new_title_resets_voter_history_without_releasing_a_break(self):
        detector = Detector(effort="low")
        mono, sports = (next(v for v in detector.voters if v.kind == kind) for kind in ("mono", "sports"))
        sound = np.full(96000, 2000, np.int16)
        detector.hear(Second(sound, Program(title="Game")))
        mono.show.extend([True] * 200)
        sports.play.extend([True] * 40)
        detector.ad, detector.since_gap = True, 8
        detector.hear(Second(sound, Program()))  # missing metadata is not a title change
        self.assertTrue(mono.show and sports.play)
        self.assertTrue(detector.hear(Second(sound, Program(title="Movie"))).ad)
        self.assertEqual(detector.since_gap, 10)
        self.assertFalse(mono.show)
        self.assertFalse(sports.play)
        self.assertEqual((len(detector.music), len(detector.speech)), (1, 1))

    def test_what_it_learns_goes_in_the_data_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            detector = plugins.make("detector", {"effort": "low"}, data_dir=Path(folder))
            self.assertEqual(detector.learner.path, Path(folder) / "learned.npz")
            with self.assertRaisesRegex(ValueError, "effort"):
                plugins.make("detector", {"effort": "bad"}, data_dir=Path(folder))

    def test_showing_a_break_is_only_a_hint_that_its_silence_was_the_shows(self):
        rng = np.random.default_rng(0)
        loud = rng.normal(0, 2000, 96000).astype(np.int16)
        pause, silence = loud.copy(), loud.copy()
        pause[24000:43200] = rng.normal(0, 10, 19200)  # 0.2 seconds, not quite silent
        silence[24000:43200] = 0
        for began, hid, after, learned in (
                (pause, False, [loud] * 66, 1),
                (pause, False, [loud] * 30 + [silence] + [loud] * 66, 0),  # they wanted to hear an ad
                (pause, True, [loud] * 66, 0),
                (pause, False, [loud] * 30 + [None] + [loud] * 66, 0),
                (silence, False, [loud] * 66, 0)):  # no show is that quiet
            detector = Detector(effort="low")
            for samples in (loud, loud, began):
                detector.hear(Second(samples))
            self.assertTrue(detector.ad)
            before = sum(map(len, detector.silences.own.values()))
            detector.hear(Second(after[0], overruled=hid))
            for samples in after[1:]:
                detector.hear(samples if samples is None else Second(samples))
            self.assertEqual(sum(map(len, detector.silences.own.values())) - before, learned, (hid, len(after)))

    def test_voters_only_receive_scores_from_the_current_learner(self):
        detector = Detector(effort="low")
        sound = Second(np.full(96000, 2000, np.int16))
        voter = Mock(stands_in_for=())
        voter.vote.return_value = None
        detector.voters.append(voter)
        with patch.object(detector.learner, "ready", side_effect=[False, True, False, True]), \
                patch.object(detector.learner, "score", side_effect=[0.4, -0.5]):
            for _ in range(4):
                detector.hear(sound)
        self.assertEqual([c.args[0].scores for c in voter.vote.call_args_list], [(), (0.4,), (), (-0.5,)])

    def test_voter_embedding_is_independent_of_voice_analysis(self):
        sound = Second(np.random.default_rng(1).integers(-2000, 2000, 96000, dtype=np.int16))
        plain = Detector(effort="low").features.hear(sound)
        voices = Detector(effort="high").features.hear(sound)
        self.assertGreater(len(voices.numbers), len(plain.numbers))
        self.assertEqual(plain.embedding, voices.embedding)
        np.testing.assert_array_equal(plain.embedding, plain.numbers[:1024])

    def test_voice_features_use_the_same_return_thresholds(self):
        sound = Second(np.full(96000, 2000, np.int16))
        for effort in ("low", "high"):
            detector = Detector(effort=effort)
            detector.ad, detector.second, detector.since_gap = True, 119, 5
            detector.learned.extend([-0.7] * 2)
            with patch.object(detector.learner, "ready", return_value=True), \
                    patch.object(detector.learner, "score", return_value=-0.7):
                self.assertTrue(detector.hear(sound).ad, effort)
                self.assertEqual(detector.hear(sound), Verdict(False, "sounds like the show"), effort)

    def test_voice_gates_stay_finite_at_extreme_inputs(self):
        from detectors.default.voices import Voices
        voices = Voices()
        # Force all three sigmoid gates closed, beyond the range of float32 exp.
        voices.layers[0][2].fill(-200)
        with np.errstate(over="raise", invalid="raise"):
            embedding = voices.hear(np.zeros(16000, np.float32))
        self.assertTrue(np.isfinite(embedding).all())

    def test_sound_returns_without_a_minimum_mute(self):
        detector = Detector(effort="low")
        sound = np.full(96000, 2000, np.int16)
        voter = Mock(stands_in_for=())
        voter.vote.side_effect = [None, Verdict(False, "show")]
        detector.voters = [voters.Silence(), voter]
        with patch.object(detector.silences, "hear", side_effect=[True, False]):
            self.assertTrue(detector.hear(Second(sound)).ad)
            self.assertFalse(detector.hear(Second(sound)).ad)
        self.assertEqual(voter.vote.call_count, 2)

    def test_pause_clears_recent_scores_and_releases_immediately(self):
        detector = Detector(effort="low")
        detector.ad = True
        detector.learned.extend([3.0] * 8)
        self.assertFalse(detector.hear(None).ad)
        self.assertFalse(detector.learned)
        self.assertFalse(detector.hear(Second(np.full(96000, 2000, np.int16))).ad)

    def test_in_a_quiet_source_a_silence_has_to_be_quieter(self):
        for loud, starts in ((2000, True), (250, False)):
            detector = Detector(effort="low")
            sound = np.full(96000, loud, np.int16)
            for _ in range(6):
                detector.hear(Second(sound))
            sound[24000:33600] = 25  # -62 dB
            self.assertEqual(detector.hear(Second(sound)).ad, starts)
            sound[24000:33600] = 0
            self.assertTrue(detector.hear(Second(sound)).ad)

    def test_a_restart_inside_a_break_waits_for_the_next_clip(self):
        sound = Second(np.full(96000, 2000, np.int16))
        for score, stays in ((1.0, True), (-0.2, False)):
            detector = Detector(effort="low")
            detector.ad, detector.second = True, 30
            self.assertTrue(detector.restarted().ad)
            with patch.object(detector.learner, "ready", return_value=True), \
                    patch.object(detector.learner, "score", return_value=score):
                self.assertTrue(detector.hear(sound).ad)
                self.assertTrue(detector.hear(sound).ad)
                self.assertEqual(detector.hear(sound).ad, stays)
        detector = Detector(effort="low", without_voters=("stream",))
        detector.ad, detector.second = True, 30
        self.assertTrue(detector.restarted().ad)
        for _ in range(3):
            self.assertTrue(detector.hear(sound).ad)

    def test_a_new_stream_may_start_a_break_once_one_has_ended_one(self):
        detector = Detector(effort="low")
        detector.restarted()
        self.assertIsNone(detector.streamed)
        detector.ad, detector.second = True, 100
        detector.restarted()
        for _ in range(3):
            detector.hear(Second(np.full(96000, 2000, np.int16)))
        self.assertFalse(detector.ad)
        self.assertIsNone(detector.streamed)
        for later, may in ((200, True), (2000, False)):
            detector.second = later
            detector.restarted()
            self.assertEqual(detector.streamed is not None, may)

    def test_a_silence_starts_a_break(self):
        detector = Detector(effort="low")
        sound = np.full(96000, 2000, np.int16)
        detector.hear(Second(sound))
        detector.hear(Second(sound))
        sound[24000:33600] = 0
        self.assertEqual(detector.hear(Second(sound)), Verdict(True, "a brief silence"))

    def test_only_the_learner_can_leave_a_file_in_the_detector_folder(self):
        rng = np.random.default_rng(0)
        with tempfile.TemporaryDirectory() as folder:
            detector = plugins.make("detector", {"effort": "low"}, data_dir=Path(folder))
            for at in range(60):
                sound = rng.integers(-3000, 3000, 96000).astype(np.int16)
                if at % 15 == 14:
                    sound[24000:33600] = 0
                detector.hear(Second(sound))
            detector.hear(None)
            self.assertLessEqual({path.name for path in Path(folder).rglob("*")}, {"learned.npz"})

    def test_a_one_channel_card_does_not_make_everything_the_show(self):
        for stereo in (True, False):
            detector = Detector(effort="low")
            mono = next(v for v in detector.voters if v.kind == "mono")
            mono.show.extend([True] * 600)
            detector.ad, detector.since_gap = True, 0
            sound = np.repeat(np.random.default_rng(0).normal(0, 2000, 48000).astype(np.int16), 2)  # both channels alike
            for _ in range(3):
                detector.hear(Second(sound, stereo=stereo))
            self.assertEqual(detector.ad, not stereo)
