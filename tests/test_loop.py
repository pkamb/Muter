"""Tests all of Muter together, on generated sound with pretend devices."""
import asyncio
import os
import signal
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call, patch

import numpy as np

from tests.pretend import ROOT, FakeTV, PretendAudioInput, PretendTV, says
import loop
import muter
import plugins
from controls import command_line, key
from on_off import OnOff
from parts import POLL, PUSH, Abilities, Control, Driver, Event, Program, Sound, Unsupported, Verdict
from sound import Wanted
from tv import TV


async def run(*args, **options):
    await loop.Muter(*args, **options).run()


class MuterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tv = PretendTV()
        self.tv.input_device, self.tv.only_input, self.tv.current_input = None, "", ""
        self.tv.matches_input = AsyncMock(return_value=True)
        self.tv.run = asyncio.Event().wait
        self.tv.probe = AsyncMock()
        self.tv.confirm = AsyncMock()
        self.tv.wanted = Wanted()
        self.tv.notes = []
        self.tv.screen = None
        self.tv.devices = []
        self.tv.viewer_first = False
        folder = self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))
        self.enterContext(patch.object(command_line, "settings_path", return_value=Path(folder) / "settings.toml"))

    async def test_example_parts_run_a_whole_break_from_settings(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.addCleanup(plugins.plugins, reload=True)
        self.enterContext(patch.object(plugins, "folders", return_value=[ROOT / "examples"]))
        plugins.plugins(reload=True)
        audio = folder / "sound.raw"
        audio.write_bytes(np.repeat(np.array([2000, 2000, 100], dtype="<i2"), 96000).tobytes())
        path = folder / "settings.toml"
        path.write_text(f"""
            [on_off]
            turn_on = "always"
            [audio_input]
            kind = "example-file"
            path = "{audio}"
            [detector]
            kind = "example-loud"
            threshold = 1000
            [[device]]
            kind = "example-tv"
        """)
        config = muter.settings_file.read(path)
        tv, audio_input = config.tv(), config.make_audio_input()
        screen, seen = tv.devices[0], []

        class Observer(Control):
            async def run(self, send):
                await asyncio.Event().wait()

            def changed(self, status):
                seen.append((status.hiding, screen.muted))

        with patch.object(screen, "set_mute", wraps=screen.set_mute) as change:
            await run(tv, audio_input, config.make_detector, controls=[Observer()],
                      on_off=config.make_on_off(audio_input))
        self.assertEqual(seen, [(False, False), (True, True), (False, False)])
        self.assertEqual(change.await_args_list, [call(True), call(False)])
        self.assertFalse((folder / "changed.json").exists())

    async def test_the_detector_is_told_whats_on(self):
        audio_input = PretendAudioInput([True, True])
        audio_input.program = Program(title="Private title", channel="Private channel")
        box = Driver()
        box.abilities, box.get_program = Abilities(knows_program=POLL), AsyncMock(return_value=Program(app="Sports App"))
        self.tv.devices = [box]
        self.tv.change = AsyncMock()
        heard = []
        with self.assertLogs("muter") as logs:
            await run(self.tv, audio_input, lambda: Mock(hear=lambda second: heard.append(second) or Verdict(False)))
        program = heard[0].program
        self.assertEqual(program, Program(title="Private title", channel="Private channel", app="Sports App"))
        for field in (program.title, program.channel, program.app):
            self.assertNotIn(field, " ".join(logs.output))

    async def test_an_app_left_alone_isnt_listened_to_or_learned_from(self):
        def stream():
            for app in ("Plex", "Plex", "YouTube TV", "Plex", "Plex"):
                audio_input.program = Program(app=app)
                yield app
        self.tv.change, audio_input = AsyncMock(), PretendAudioInput(stream)
        heard = []
        await run(self.tv, audio_input, lambda: says(heard.append),
                         exclude_apps=["plex"])
        self.assertEqual(heard, ["YouTube TV"])

    async def test_app_change_or_disconnect_during_detection_discards_the_result(self):
        for event in (Event("lost"), Event("program", Program(app="other")), Event("program", Program(app="allowed2"))):
            device = FakeTV(Abilities(sound=Sound(mute="set"), knows_program=PUSH))
            started, finish = threading.Event(), threading.Event()

            def score(_):
                started.set()
                finish.wait(2)
                return True

            unit = loop.Muter(TV(device), PretendAudioInput(["ad"]), lambda: says(score),
                              include_apps=("allowed", "allowed2"))
            device.tell(Event("program", Program(app="allowed")))
            task = asyncio.create_task(unit.follow())
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            device.tell(event)
            finish.set()
            await task
            await unit.match()
            self.assertFalse(device.did, event)
            self.assertFalse(unit.state.ad)

    async def test_late_restart_does_not_get_a_new_deadline(self):
        clock = Mock(monotonic=Mock(return_value=0))

        def stream():
            yield "show"
            source.streams += 1
            yield None

        def restart():
            clock.monotonic.return_value = 15
            return Verdict(True)

        source, detector = PretendAudioInput(stream), says(lambda _: False)
        detector.restarted = restart
        unit = loop.Muter(self.tv, source, lambda: detector)
        with patch("loop.time", clock), patch("state.time", clock):
            await unit.follow()
            self.assertFalse(unit.state.hide)

    async def test_an_always_playing_box_only_mutes_on_its_input(self):
        from parts import Abilities, Driver, Sound

        class Screen(Driver):
            abilities = Abilities(sound=Sound(mute="set"))
            only_input = "hdmi1"
            source = "hdmi2"

            async def get_input(self):
                if not self.source:
                    raise OSError("offline")
                if self.source == "HDMI1":
                    selected.set()
                return self.source

            async def set_mute(self, on):
                calls.append(on)
                (muted if on else restored).set()

        calls, heard = [], []
        selected, muted, restored = threading.Event(), threading.Event(), threading.Event()
        screen = Screen()

        def stream():
            yield "another input"
            screen.source = "HDMI1"
            self.assertTrue(selected.wait(2))
            yield "cable"
            self.assertTrue(muted.wait(2))
            screen.source = ""
            self.assertTrue(restored.wait(2))  # no more sound arrives to wake it up
            yield "unreported"

        def hear(sample):
            heard.append(sample)
            return True

        with patch.object(loop, "INPUT_EVERY", 0.01):
            await asyncio.wait_for(run(TV(screen), PretendAudioInput(stream), lambda: says(hear)), 4)
        self.assertEqual(calls, [True, False])
        self.assertEqual(heard, ["cable"])

    async def test_a_tv_that_cant_say_its_input_any_more_stops_muter(self):
        stopped = threading.Event()
        self.addCleanup(stopped.set)
        self.tv.input_device = Mock(only_input="cable", input_interval=0)
        self.tv.matches_input = AsyncMock(side_effect=[True, Unsupported("can't report the input")])
        with patch.object(loop, "INPUT_EVERY", 0.01), self.assertRaisesRegex(Unsupported, "report the input"):
            await asyncio.wait_for(run(self.tv, PretendAudioInput(lambda: iter(lambda: stopped.wait(0.01), True)),
                                       lambda: says(bool)), 3)

    async def test_switching_away_before_mute_cancels_the_break(self):
        self.tv.input_device = Mock(only_input="cable")
        self.tv.only_input = self.tv.current_input = "cable"
        self.tv.matches_input = AsyncMock(side_effect=lambda: setattr(self.tv, "current_input", "game"))
        self.tv.change = AsyncMock()
        unit = loop.Muter(self.tv, PretendAudioInput([]), Mock())
        unit.look()
        unit.state.heard(Verdict(True))
        await unit.match()
        self.tv.change.assert_not_awaited()
        self.assertFalse(unit.state.here)
        self.assertFalse(unit.state.ad)
        self.assertTrue(unit.state.on)
        with self.assertRaisesRegex(ValueError, "selected input"):
            unit.commands.do("hide", Control())

    async def test_slow_idle_poll_never_delays_a_hidden_break_release(self):

        cec = plugins.make("device", {"kind": "cec", "to": 0, "discrete": True})
        cec.only_input = "hdmi1"
        cec.probe = AsyncMock(return_value=cec.abilities)
        cec.power = AsyncMock(return_value="on")
        cec.active_source = AsyncMock(return_value="1.0.0.0")
        muted, restored = threading.Event(), threading.Event()

        async def mute(on):
            if on:
                cec.active_source.return_value = "2.0.0.0"
            (muted if on else restored).set()

        cec.set_mute = AsyncMock(side_effect=mute)

        def stream():
            yield "cable ad"
            self.assertTrue(muted.wait(1))
            self.assertTrue(restored.wait(1))
            yield "box still playing"

        with patch.object(loop, "INPUT_EVERY", 0.01):
            await asyncio.wait_for(run(TV(cec), PretendAudioInput(stream), lambda: says(lambda _: True)), 3)
        self.assertEqual(cec.set_mute.await_args_list, [call(True), call(False)])
        self.assertEqual(cec.active_source.await_count, 3)  # startup, just before muting, switch away

    async def test_the_detector_hears_of_it_once_when_the_viewer_overrules_it(self):
        self.tv.change = AsyncMock()
        hidden, overruled = threading.Event(), []
        self.tv.change.side_effect = lambda on: hidden.set() if on else None

        class Key(Control):
            async def run(self, send):
                while not hidden.is_set():
                    await asyncio.sleep(0.01)
                send("flip")
                pressed.set()

        def stream():
            yield True
            pressed.wait(3)
            yield from (True, True, True)
        pressed = threading.Event()
        await run(self.tv, PretendAudioInput(stream), lambda: Mock(
            hear=lambda second: overruled.append(second and second.overruled) or Verdict(second is not None)),
            controls=[Key()])
        self.assertEqual([told for told in overruled if told is not None], [False])

    async def test_the_screen_is_told_of_each_break_and_a_broken_one_still_mutes(self):
        self.tv.change = AsyncMock()
        told = []
        self.tv.screen = Mock(changed=lambda status: told.append((status.hiding, status.ago)))
        await run(self.tv, PretendAudioInput([True, False]), lambda: Mock(
            hear=lambda second: Verdict(bool(second and second.samples), ago=4)))
        self.assertEqual([t for t in told if t[0]], [(True, 4)])
        self.assertFalse(told[-1][0])

        self.tv.change.reset_mock()
        self.tv.screen = Mock(changed=Mock(side_effect=KeyError("x")))
        self.tv.screen.name = "the screen"
        with self.assertLogs("muter") as logs:
            await run(self.tv, PretendAudioInput([True, False]), lambda: says(bool))
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])
        self.assertIn("The screen can't show how things are", " ".join(logs.output))

    async def test_remote_can_end_mute_before_timer(self):
        restored = threading.Event()
        self.tv.viewer_took_over = AsyncMock(return_value=True)

        def stream():
            yield True
            restored.wait(3)
            yield True

        async def change(on):
            if not on:
                restored.set()

        self.tv.change = AsyncMock(side_effect=change)
        await asyncio.wait_for(run(self.tv, PretendAudioInput(stream), lambda: says(bool)), 2)
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])

    async def test_stopping_twice_still_puts_the_tv_back(self):
        hidden, restored = asyncio.Event(), []

        async def change(on):
            if on:
                hidden.set()
            else:
                os.kill(os.getpid(), signal.SIGINT)  # a second Ctrl-C
                await asyncio.sleep(0.05)
                restored.append(True)

        self.tv.change = change
        going = threading.Event()
        self.addCleanup(going.set)

        def stream():
            yield True
            going.wait(3)

        running = asyncio.create_task(run(self.tv, PretendAudioInput(stream), lambda: says(bool)))
        await asyncio.wait_for(hidden.wait(), 2)
        await asyncio.sleep(0.05)
        with self.assertLogs("muter") as logs:
            os.kill(os.getpid(), signal.SIGINT)
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(running, 3)
        self.assertEqual(restored, [True])
        self.assertIn("Putting the TV back first", " ".join(logs.output))

    async def test_the_remote_wins_even_if_the_detector_wavers(self):
        tv = Mock(muted=False)
        sent, step = [], threading.Event()

        class Screen(Driver):
            abilities = Abilities(sound=Sound(mute="set", reads_mute=POLL))

            async def set_mute(self, on):
                sent.append(on)
                tv.muted = on

            async def get_mute(self):
                return tv.muted

        def stream():
            yield True
            while not sent:
                time.sleep(0.01)
            tv.muted = False  # the viewer unmutes, with only the sound changed
            step.wait(2)
            yield from (False, True, True)

        unit = loop.Muter(TV(Screen()), PretendAudioInput(stream), lambda: says(bool))
        noticed = unit.state.viewer_showed
        with patch("changes.Change.settle", 0), patch("tv.ASK_VIEWER", 0), patch.object(
                unit.state, "viewer_showed", lambda by: step.set() or noticed(by)):
            await asyncio.wait_for(unit.run(), 5)
        self.assertEqual(sent, [True, False])

    async def test_a_failed_start_still_recovers_the_tv(self):
        self.tv.probe.side_effect = ValueError("can't mute")
        self.tv.recover, self.tv.close = AsyncMock(), AsyncMock()
        with self.assertRaisesRegex(ValueError, "can't mute"):
            await run(self.tv, PretendAudioInput([]), lambda: says(bool))
        self.tv.recover.assert_awaited_once()
        self.tv.close.assert_awaited_once()

    async def test_start_failure_reaches_main(self):
        with self.assertRaisesRegex(ValueError, "bad model"):
            await asyncio.wait_for(run(self.tv, PretendAudioInput([]), Mock(side_effect=ValueError("bad model"))), 2)

    async def during_probe(self, viewer):
        # The second probe starts with the first sound. Hold it open while the break ends or the viewer speaks.
        probing, release = threading.Event(), asyncio.Event()
        received, finish = asyncio.Event(), threading.Event()
        events = asyncio.get_running_loop()

        async def probe():
            if self.tv.probe.await_count > 1:
                probing.set()
                await release.wait()
                events.call_soon(finish.set)

        def stream():
            yield True
            probing.wait(1)
            if not viewer:
                yield False
            events.call_soon_threadsafe(received.set)
            finish.wait(2)

        class Key(Control):
            async def run(self, send):
                await received.wait()
                if viewer:
                    send("show")
                release.set()

        self.tv.probe.side_effect = probe
        self.tv.change = AsyncMock()
        unit = loop.Muter(self.tv, PretendAudioInput(stream), lambda: says(bool), controls=[Key()])
        await asyncio.wait_for(unit.run(), 4)
        self.assertTrue(probing.is_set() and release.is_set() and finish.is_set())
        self.assertEqual(unit.state.skipping, viewer)
        self.tv.change.assert_not_awaited()

    async def test_break_over_before_device_ready(self):
        await self.during_probe(viewer=False)

    async def test_viewer_shows_break_while_device_busy(self):
        await self.during_probe(viewer=True)

    async def test_a_break_doesnt_wait_for_a_device_thats_off(self):
        asking, hidden = threading.Event(), threading.Event()

        async def probe():
            if self.tv.probe.await_count > 1:
                asking.set()
                await asyncio.Event().wait()

        async def change(on):
            hidden.set()

        def stream():
            yield False
            asking.wait(1)
            yield True
            hidden.wait(2)

        self.tv.probe.side_effect, self.tv.change = probe, AsyncMock(side_effect=change)
        with patch("loop.PATIENCE", 0.05):
            await asyncio.wait_for(run(self.tv, PretendAudioInput(stream), lambda: says(bool)), 4)
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])

    async def test_turns_itself_off_while_nothing_plays(self):
        said, off = [], threading.Event()

        class Switch(Control):
            async def run(self, send):
                send("on")
                await asyncio.Event().wait()

            def changed(self, status):
                said.append(status.on)
                if said[-2:] == [True, False]:
                    off.set()

        def stream():
            yield None
            off.wait(2)

        self.tv.find_sound = AsyncMock()
        with patch("loop.ASK_EVERY", 0.01):
            await asyncio.wait_for(run(self.tv, PretendAudioInput(stream), lambda: says(bool), controls=[Switch()],
                                       on_off=OnOff("control", off_when_quiet=0.1 / 3600)), 4)
        self.assertEqual(said[-2:], [True, False])

    async def test_release_supersedes_failed_mute(self):
        self.tv.change = AsyncMock(side_effect=[OSError("offline"), None])

        class SimpleDetector:
            def hear(self, second):
                return Verdict(second is not None)

        with self.assertLogs("muter", level="WARNING"):
            await asyncio.wait_for(run(self.tv, PretendAudioInput([True, None]), SimpleDetector), 2)
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])

    async def test_stalled_detector_releases_tv_and_late_result_cannot_mute_again(self):
        restored = threading.Event()

        def detect(samples):
            if samples == "stall":
                self.assertTrue(restored.wait(3))
                time.sleep(0.03)  # the stalled second's own deadline has passed too
            return True

        self.tv.change = AsyncMock(side_effect=lambda on: None if on else restored.set())
        with patch.object(loop, "DETECTOR_TIMEOUT", 0.15):
            await run(self.tv, PretendAudioInput(["ad", "stall", False]), lambda: says(lambda s: s and detect(s)))
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])

    async def test_fresh_results_keep_a_long_break_hidden(self):
        def stream():
            for _ in range(6):
                yield True
                time.sleep(0.06)
            yield False

        self.tv.change = AsyncMock()
        with patch.object(loop, "DETECTOR_TIMEOUT", 0.2):
            await run(self.tv, PretendAudioInput(stream), lambda: says(bool))
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])

    async def test_pause_releases_even_if_detector_still_claims_an_ad(self):
        restored = threading.Event()

        def stream():
            yield True
            yield None
            self.assertTrue(restored.wait(1))

        self.tv.change = AsyncMock(side_effect=lambda on: None if on else restored.set())
        detector = Mock(hear=Mock(return_value=Verdict(True)))
        await run(self.tv, PretendAudioInput(stream), lambda: detector)
        detector.hear.assert_called_with(None)
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])

    async def test_detector_failure_during_an_ad_restores_tv(self):
        self.tv.change = AsyncMock()
        detector = Mock(hear=Mock(side_effect=[Verdict(True), RuntimeError("detector failed")]))
        with self.assertRaisesRegex(RuntimeError, "detector failed"):
            await run(self.tv, PretendAudioInput([True, True]), lambda: detector)
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])

    async def test_a_new_stream_goes_by_the_detector_and_a_pause_shows_everything(self):
        for new, stays, calls in ((True, True, [True]), (True, False, [True, False]), (False, True, [True, False])):
            seen, done = [], threading.Event()

            def stream():
                yield True
                deadline = time.monotonic() + 2
                while not seen and time.monotonic() < deadline:
                    time.sleep(0.01)
                audio_input.streams += new
                yield None
                done.wait(0.3)

            async def change(on):
                seen.append(on)

            self.tv.change, audio_input = change, PretendAudioInput(stream)
            during = []
            detector = says(bool)
            detector.restarted = lambda: during.append(list(seen)) or Verdict(stays)
            put_back = loop.Muter.put_back

            async def before(muter):
                self.assertEqual(seen, calls)
                await put_back(muter)

            with patch.object(loop.Muter, "put_back", before):
                await asyncio.wait_for(run(self.tv, audio_input, lambda: detector), 5)
            self.assertEqual(during, [[True]] if new else [])

    async def test_retry_while_paused(self):
        done = threading.Event()
        calls = []

        def stream():
            yield True
            yield None
            done.wait(4)

        async def set_mute(on):
            calls.append(on)
            if len(calls) == 2:
                raise OSError("offline")
            if len(calls) == 3:
                done.set()

        self.tv.change = set_mute
        with self.assertLogs("muter", level="WARNING"):
            await asyncio.wait_for(run(self.tv, PretendAudioInput(stream), lambda: says(bool)), 3)
        self.assertEqual(calls, [True, False, False])

    async def press_while(self, sound, *presses, on_off=None):
        """Runs Muter on each of `sound` in turn. None waits for the next press, and for Muter to handle it."""
        pressed, dealt = asyncio.Event(), threading.Event()
        events = asyncio.get_running_loop()
        calls = []

        async def hide(on):
            calls.append("hide" if on else "show")
            dealt.set()

        async def confirm(on, cut):
            calls.append(("on" if on else "off") + ("" if cut else ", quietly"))
            dealt.set()

        self.tv.change, self.tv.confirm = hide, confirm

        class Fake(Control):
            sound_cue = True

            async def run(self, send):
                for on in presses:
                    await pressed.wait()
                    pressed.clear()
                    send(on)
                await asyncio.Event().wait()

        def stream():
            for item in sound:
                if item is None:
                    dealt.wait(2)
                    dealt.clear()
                    events.call_soon_threadsafe(pressed.set)
                    dealt.wait(2)
                else:
                    yield item

        def hear(second):
            self.heard.append(second and second.samples)
            return Verdict(self.heard[-1] == "ad")

        self.heard = []  # what the detector was given
        await asyncio.wait_for(run(self.tv, PretendAudioInput(stream), lambda: Mock(hear=hear),
                                          controls=[Fake()], on_off=on_off or OnOff("always")), 5)
        return calls

    async def test_the_button_shows_the_ad_and_keeps_showing_ads(self):
        self.assertEqual(await self.press_while(["ad", None, "show", "ad", "ad"], "toggle"), ["hide", "show"])

    async def test_the_button_turned_on_in_a_break_hides_it(self):
        calls = await self.press_while(["ad", None, "ad", None, "ad"], "toggle", "toggle")
        self.assertEqual(calls, ["hide", "show", "on", "hide", "show"])

    async def test_a_press_that_changes_nothing_on_the_tv_is_confirmed(self):
        calls = await self.press_while(["show", None, "ad", "show", None], "off", "on")
        self.assertEqual(calls, ["off", "on"])

    async def test_with_only_input_turning_off_doesnt_cut_the_sound(self):
        self.tv.only_input = self.tv.current_input = "cable"
        self.tv.input_device = Mock(only_input="cable", input_interval=0)
        calls = await self.press_while(["ad", None, None], "show", "off")
        self.assertEqual(calls, ["hide", "show"])

    async def test_until_its_turned_on_nothing_is_heard_or_hidden(self):
        calls = await self.press_while(["ad", "show", "ad"], on_off=OnOff("control"))
        self.assertEqual((calls, self.heard), ([], []))

    async def test_turned_off_it_hears_nothing_more(self):
        await self.press_while(["show", None, "ad", "ad"], "toggle")
        self.assertEqual(self.heard, ["show", None])  # None, as for a pause

    async def test_first_second_after_speaker_selection_reaches_detector(self):
        self.tv.change, self.tv.confirm = AsyncMock(), AsyncMock()
        detector = Mock(hear=Mock(return_value=Verdict(True)))
        await run(self.tv, PretendAudioInput(["ad"]), lambda: detector, on_off=OnOff("speaker"))
        self.assertEqual([c.args[0].samples for c in detector.hear.call_args_list], ["ad"])
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])

    async def test_choosing_it_as_a_speaker_turns_it_on(self):
        with self.assertLogs("muter") as logs:
            calls = await self.press_while(["show", None, "ad", None, "ad"], on_off=OnOff("speaker"))
        self.assertEqual(calls, ["on, quietly", "hide", "show"])
        self.assertIn("chosen as a speaker", " ".join(logs.output))

    async def test_commands_turn_it_on_and_off(self):
        said = []

        def stream():
            for word, sound in (("status", "ad"), ("on", "ad"), ("toggle", "ad"), ("dance", "ad")):
                time.sleep(0.1)
                if word == "dance":
                    with self.assertRaisesRegex(ValueError, "commands are"):
                        command_line.ask(word)
                    with self.assertRaisesRegex(ValueError, "turn it on first"):
                        command_line.ask("hide")
                else:
                    said.append(command_line.ask(word))
                time.sleep(0.05)
                yield sound

        self.tv.change, self.tv.confirm, detector = AsyncMock(), AsyncMock(), says(lambda s: s == "ad")
        await asyncio.wait_for(run(self.tv, PretendAudioInput(stream), lambda: detector, on_off=OnOff("control")), 5)
        detector.turned_on.assert_called_once_with()
        self.assertEqual(said, ["Muter is off.", "Muter is on.", "Muter is off."])
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])

    async def test_commands_and_speaker_selection_never_cut_the_sound(self):
        for control in (command_line.CommandLine(), plugins.make("control", {"kind": "airplay"}), Control()):
            unit = loop.Muter(self.tv, PretendAudioInput([]), None, on_off=OnOff("control"))
            self.tv.confirm.reset_mock()
            for word in ("on", "off"):
                unit.commands.do(word, control)
                await unit.match()
            self.assertEqual(self.tv.confirm.await_args_list, [call(True, cut=False), call(False, cut=False)])

    async def test_key_confirmation_respects_app_filters(self):
        button = key.Key(device="/dev/x", key=28)
        for filters, app in (({"include_apps": ("Sports",)}, ""), ({"exclude_apps": ("News",)}, "News")):
            unit = loop.Muter(self.tv, PretendAudioInput([]), None, on_off=OnOff("control"), **filters)
            self.tv.confirm.reset_mock()
            unit.state.told(Program(app=app))
            unit.commands.do("on", button)
            await unit.match()
            self.tv.confirm.assert_not_awaited()
            unit.state.told(Program(app="Sports"))
            unit.commands.do("off", button)
            await unit.match()
            self.tv.confirm.assert_awaited_once_with(False, cut=True)

    async def test_stopping_while_the_sound_is_cut_to_show_its_on_brings_it_back(self):
        cut, stopped, calls = asyncio.Event(), threading.Event(), []
        self.addCleanup(stopped.set)

        class Screen(Driver):
            abilities = Abilities(sound=Sound(mute="set", reads_mute=POLL))

            async def get_mute(self):
                return calls[-1] if calls else False

            async def set_mute(self, on):
                calls.append(on)
                cut.set()

        def stream():
            yield "show"
            stopped.wait(5)

        class Pressed(Control):
            sound_cue = True

            async def run(self, send):
                send("toggle")
                await asyncio.sleep(60)

        with patch("tv.BLINK", 60):
            running = asyncio.create_task(run(TV(Screen()), PretendAudioInput(stream), lambda: says(lambda s: False),
                                              controls=[Pressed()], on_off=OnOff("control")))
            await asyncio.wait_for(cut.wait(), 5)
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        self.assertEqual(calls, [True, False])

    async def test_a_broken_control_does_not_stop_muter(self):
        self.tv.change = AsyncMock()

        class Broken(Control):
            async def run(self, send):
                raise RuntimeError("oops")

        def stream():
            yield "show"
            threading.Event().wait(0.1)
            yield "ad"

        with self.assertLogs("muter", level="WARNING") as logs:
            await run(self.tv, PretendAudioInput(stream), lambda: says(lambda s: s == "ad"),
                             controls=[Broken()])
        self.assertIn("The control stopped working: oops", " ".join(logs.output))
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])
