"""Tests what a break does to a TV, and how it's put back."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from tests.pretend import FakeTV
import settings
from changes import SETTLE
from drivers.table import check, driver
from parts import (LOWER, MUTE, POLL, PROBE, PUSH, SOFTEN, Abilities, Driver, Event, Program, Sound, Uncertain,
                   Unsupported)
from sound import Lower, Wanted, choose_sound
from tv import TV


async def breaks(tv, wanted):
    unit = TV(tv, wanted)
    await unit.hide(True)
    await unit.hide(False)
    return tv.did


class WantedTests(unittest.TestCase):
    def test_lower_reads_like_people_say_it(self):
        self.assertEqual(Lower.parse("10 steps"), Lower(10, "steps"))
        self.assertEqual(Lower.parse("5"), Lower(5, "steps"))
        self.assertEqual(Lower.parse("50%"), Lower(50, "%"))
        self.assertEqual(Lower.parse("to 8"), Lower(8, "level"))
        self.assertEqual(Lower.parse("to 20%"), Lower(20, "% of top"))
        for wrong in ("loud", "to 3 steps", "150%", "0 steps"):
            with self.assertRaises(ValueError, msg=wrong):
                Lower.parse(wrong)

    def test_lower_never_raises(self):
        self.assertEqual(Lower.parse("to 8").target(5, 60), 5)
        self.assertEqual(Lower.parse("to 8").target(30, 60), 8)
        self.assertEqual(Lower.parse("50%").target(30, 60), 15)
        self.assertEqual(Lower.parse("to 20%").target(30, 60), 12)
        self.assertEqual(Lower.parse("10 steps").target(4, 60), 0)

    def test_refuses_what_makes_no_sense(self):
        for wrong in (dict(sound="loud"), dict(lower="loud"), dict(volume_bar="loud"), dict(fade_down=-1)):
            with self.assertRaises(ValueError, msg=wrong):
                Wanted(**wrong)

    def test_says_what_it_will_do(self):
        self.assertEqual(str(Wanted()), "mute")
        self.assertIn("lower the volume to 20% of the top", str(Wanted(sound=LOWER, lower="to 20%")))


class TVTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_input_selects_one_device_and_never_guesses(self):
        config = settings.Settings(devices=[{"kind": "denon", "host": "localhost", "only_input": "SAT/CBL"}])
        guarded = config.drivers()[0]
        self.assertEqual(guarded.only_input, "sat/cbl")
        unit = TV(guarded)
        guarded.ask = AsyncMock(side_effect=["ON", "SAT/CBL", "ON", "GAME", "OFF", OSError("gone")])
        self.assertTrue(await unit.matches_input())
        self.assertFalse(await unit.matches_input())
        self.assertEqual(unit.current_input, "game")
        self.assertFalse(await unit.matches_input())
        self.assertEqual(unit.current_input, "")
        self.assertFalse(await unit.matches_input())
        self.assertEqual(unit.current_input, "")
        second = FakeTV()
        second.only_input = "hdmi1"
        with self.assertRaisesRegex(Unsupported, "only_input"):
            TV([guarded, second])
        config.devices[0]["only_input"] = ""
        with self.assertRaisesRegex(ValueError, "only_input"):
            config.drivers()

    async def test_only_input_needs_a_readable_source(self):
        screen = FakeTV()
        screen.only_input = "hdmi1"
        unit = TV(screen)
        screen.get_input = AsyncMock(side_effect=NotImplementedError)
        with self.assertRaisesRegex(Unsupported, "report"):
            await unit.matches_input()

    async def test_retry_keeps_original_state_after_lost_reply(self):
        for how in ("set", "toggle"):
            tv = FakeTV(Abilities(sound=Sound(mute=how, reads_mute=POLL)))
            unit = TV(tv)
            tv.fail["mute" if how == "set" else "toggle"] = Uncertain("lost")
            with self.assertRaises(Uncertain):
                await unit.hide(True)
            self.assertFalse(unit.hidden or unit.shown)  # so Muter tries again, and puts it back if it stops now
            tv.muted = True  # the first command reached the TV
            await unit.hide(True)
            self.assertTrue(unit.hidden)
            await unit.hide(False)
            self.assertTrue(unit.shown)
            self.assertFalse(tv.muted, how)

    async def test_stale_push_cannot_confirm_a_short_break_or_repeat_a_toggle(self):
        file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "changed.json"
        tv = FakeTV(Abilities(sound=Sound(mute="toggle", reads_mute=PUSH)))
        unit = TV(tv, file=file)
        with patch.object(tv, "get_mute", AsyncMock(return_value=False)):
            await unit.hide(True)
            with self.assertRaisesRegex(OSError, "confirm mute"):
                await unit.hide(False)
            self.assertFalse(unit.shown)
            self.assertTrue(file.exists())
        await unit.hide(False)
        self.assertEqual(tv.did, ["toggle", "toggle"])
        self.assertFalse(tv.muted)
        self.assertFalse(file.exists())

    async def test_lost_confirmation_after_unmute_keeps_recovery_without_an_extra_toggle(self):
        file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "changed.json"
        tv = FakeTV(Abilities(sound=Sound(mute="toggle", reads_mute=PUSH)))
        unit = TV(tv, file=file)
        await unit.hide(True)
        with patch.object(tv, "get_mute", AsyncMock(side_effect=[True, None])):
            with self.assertRaisesRegex(OSError, "report mute"):
                await unit.hide(False)
        self.assertFalse(tv.muted)
        self.assertTrue(file.exists())
        self.assertIn("Restoring", unit.progress)
        await unit.hide(False)
        self.assertFalse(file.exists())
        self.assertEqual(tv.did, ["toggle", "toggle"])

    async def test_remote_unmute_after_a_push_confirmation_wins(self):
        tv = FakeTV(Abilities(sound=Sound(mute="toggle", reads_mute=PUSH)))
        unit = TV(tv)
        await unit.hide(True)
        tv.tell(Event("mute", True))
        tv.muted = False
        tv.tell(Event("mute", False))
        self.assertTrue(await unit.viewer_took_over())
        await unit.hide(False)
        self.assertEqual(tv.did, ["toggle"])

    async def test_lost_read_never_unmutes_the_viewers_tv(self):
        tv = FakeTV(Abilities(sound=Sound(mute="set", reads_mute=POLL)))
        tv.muted = True
        tv.get_mute = AsyncMock(side_effect=Uncertain("read timed out"))
        unit = TV(tv)
        with self.assertRaises(Uncertain):
            await unit.hide(True)
        await unit.hide(False)
        self.assertTrue(tv.muted)
        self.assertNotIn("unmute", tv.did)

    async def test_never_repeats_a_blind_toggle_after_a_lost_reply(self):
        for hiding in (True, False):
            tv = FakeTV(Abilities(sound=Sound(mute="toggle")))
            unit = TV(tv)
            if not hiding:
                await unit.hide(True)
            tv.fail["toggle"] = Uncertain("lost")
            with self.assertRaises(Uncertain):
                await unit.hide(hiding)
            tv.did.clear()
            await unit.hide(hiding)
            await unit.hide(False)
            self.assertNotIn("toggle", tv.did)

    async def test_cancel_during_mute_restores_sound(self):
        tv = FakeTV(fail={"mute": asyncio.CancelledError()})
        unit = TV(tv)
        with self.assertRaises(asyncio.CancelledError):
            await unit.hide(True)
        await unit.hide(False)
        self.assertEqual(tv.did, ["unmute"])

    async def test_undoes_what_may_have_happened(self):
        tv = FakeTV(fail={"mute": Uncertain("no reply")})
        unit = TV(tv, Wanted())
        with self.assertRaises(OSError):
            await unit.hide(True)
        await unit.hide(False)
        self.assertEqual(tv.did, ["unmute"])

    async def test_keeps_the_viewers_mute(self):
        tv = FakeTV()
        tv.muted = True
        self.assertEqual(await breaks(tv, Wanted()), ["mute"])
        self.assertTrue(tv.muted)

    async def test_mutes_whatever_way_the_tv_can(self):
        toggle = FakeTV(Abilities(sound=Sound(mute="toggle", reads_mute=POLL)))
        self.assertEqual(await breaks(toggle, Wanted()), ["toggle", "toggle"])
        toggle.did, toggle.muted = [], True
        self.assertEqual(await breaks(toggle, Wanted()), [])  # muted already, so left alone
        zero = FakeTV(Abilities(sound=Sound(levels=range(0, 101), reads_volume=POLL)))
        self.assertEqual(await breaks(zero, Wanted()), ["volume 0", "volume 20"])
        blind = FakeTV(Abilities(sound=Sound(mute="toggle")))
        unit = TV(blind, Wanted())
        self.assertIn("can't say whether it's muted", " ".join(unit.notes))
        blind.fail = {"toggle": Uncertain("no reply")}
        with self.assertRaises(OSError):
            await unit.hide(True)
        await unit.hide(False)
        self.assertEqual(blind.did, [])  # a toggle that may not have happened isn't flipped back

    async def test_lowers_the_volume(self):
        steps = FakeTV(Abilities(sound=Sound(mute="set", steps=True, reads_volume=POLL)))
        self.assertEqual(await breaks(steps, Wanted(sound=LOWER, lower="5 steps")), ["step -5", "step +5"])
        steps.volume, steps.did = 3, []
        self.assertEqual(await breaks(steps, Wanted(sound=LOWER)), ["step -3", "step +3"])
        blind = FakeTV(Abilities(sound=Sound(steps=True)), volume=3)
        for amount in ("10 steps", "50%"):
            with self.assertRaisesRegex(Unsupported, "report the level"):
                TV(blind, Wanted(sound=LOWER, lower=amount))
        self.assertFalse(blind.did)
        levels = FakeTV(Abilities(sound=Sound(levels=range(0, 61), reads_volume=POLL)), volume=30)
        self.assertEqual(await breaks(levels, Wanted(sound=LOWER, lower="50%")), ["volume 15", "volume 30"])
        levels.did = []
        self.assertEqual(await breaks(levels, Wanted(sound=LOWER, lower="to 40")), [])  # never raised

    async def test_volume_respects_the_devices_minimum(self):
        tv = FakeTV(Abilities(sound=Sound(levels=range(1, 97), reads_volume=POLL)), volume=3)
        self.assertEqual(await breaks(tv, Wanted(sound=LOWER)), ["volume 1", "volume 3"])
        with self.assertRaisesRegex(Unsupported, "can't mute"):
            TV(tv, Wanted())  # setting the volume to zero would be invalid

    async def test_a_bad_volume_report_never_triggers_a_volume_change(self):
        for volume in (None, False, -1, 61):
            tv = FakeTV(Abilities(sound=Sound(levels=range(61), reads_volume=POLL)), volume=volume)
            for mode in (MUTE, LOWER):
                unit = TV(tv, Wanted(sound=mode))
                with self.subTest(volume=volume, mode=mode), self.assertRaisesRegex(OSError, "usable volume"):
                    await unit.hide(True)
                await unit.hide(False)
                self.assertFalse(tv.did)

    async def test_lowering_waits_for_volume_feedback(self):
        tv = FakeTV(Abilities(sound=Sound(steps=True, reads_volume=PROBE)))
        unit = TV(tv, Wanted(sound=LOWER))
        with self.assertRaisesRegex(OSError, "report the volume"):
            await unit.hide(True)
        self.assertFalse(tv.did)
        await unit.hide(False)
        tv.probe = AsyncMock(return_value=Abilities(sound=Sound(steps=True, reads_volume=POLL)))
        await unit.probe()
        await unit.hide(True)
        await unit.hide(False)
        self.assertEqual(tv.did, ["step -10", "step +10"])

    async def test_leaves_a_volume_the_viewer_changed(self):
        tv = FakeTV(Abilities(sound=Sound(levels=range(0, 101), reads_volume=POLL)), volume=30)
        unit = TV(tv, Wanted(sound=LOWER, lower="to 10"))
        await unit.hide(True)
        tv.volume = 25
        await unit.hide(False)
        self.assertEqual(tv.did, ["volume 10"])

    async def test_small_remote_changes_before_the_first_poll_win(self):
        for wanted, start, picked in [(Wanted(sound=LOWER), 30, 23), (Wanted(), 20, 5)]:
            tv = FakeTV(Abilities(sound=Sound(levels=range(101), reads_volume=POLL)), volume=start)
            unit = TV(tv, wanted)
            await unit.hide(True)
            tv.volume = picked
            await unit.hide(False)
            self.assertEqual(tv.volume, picked)

    async def test_a_single_step_after_a_confirmed_volume_report_wins(self):
        tv = FakeTV(Abilities(sound=Sound(levels=range(101), reads_volume=PUSH)), volume=30)
        unit = TV(tv, Wanted(sound=LOWER))
        await unit.hide(True)
        tv.tell(Event("volume", tv.volume))
        tv.volume += 1
        tv.tell(Event("volume", tv.volume))
        await unit.hide(False)
        self.assertEqual(tv.volume, 21)

    async def test_puts_back_a_volume_the_device_rounded(self):
        tv = FakeTV(Abilities(sound=Sound(levels=range(0, 101), reads_volume=POLL)), volume=40)

        async def in_fives(level, quiet=False):
            tv.volume = level + 5 if level < 30 else level
        tv.set_volume = in_fives
        unit = TV(tv, Wanted(sound=LOWER, lower="50%"))
        await unit.hide(True)
        self.assertEqual(tv.volume, 25)  # asked for 20
        await unit.hide(False)
        self.assertEqual(tv.volume, 40)

    async def test_repeats_an_unmute_the_device_ignored(self):
        file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "changed.json"
        for how in ("set", "toggle"):
            tv = FakeTV(Abilities(sound=Sound(mute=how, reads_mute=POLL)))
            unit = TV(tv, file=file)
            await unit.hide(True)
            command = "set_mute" if how == "set" else "toggle_mute"
            with patch.object(asyncio, "sleep", AsyncMock()), patch.object(tv, command, AsyncMock(return_value=None)):
                with self.assertRaisesRegex(OSError, "hasn't gone back"):
                    await unit.hide(False)
            self.assertTrue(file.exists(), "a crash now could still put it back")
            await unit.hide(False)
            self.assertFalse(tv.muted)
            self.assertFalse(file.exists())

    async def test_waits_for_a_device_that_is_slow_to_say(self):
        tv = FakeTV(Abilities(sound=Sound(mute="toggle", reads_mute=POLL)))
        unit = TV(tv)
        await unit.hide(True)
        tv.get_mute = AsyncMock(side_effect=[True, True, True, False])  # before the command, then twice after it
        with patch.object(asyncio, "sleep", AsyncMock()):
            await unit.hide(False)
        self.assertEqual(tv.did, ["toggle", "toggle"])

    async def test_fades_the_volume_back(self):
        tv = FakeTV(Abilities(sound=Sound(levels=range(0, 101), reads_volume=POLL)), volume=30)
        with patch.object(asyncio, "sleep", AsyncMock()) as slept:
            await breaks(tv, Wanted(sound=LOWER, lower="to 10", fade_down=0.4, fade_up=2))
        self.assertEqual(tv.did, ["volume 25", "volume 20", "volume 15", "volume 10"]  # 4 changes in 0.4 s
                         + [f"volume {level}" for level in range(11, 31)] )  # a level at a time
        self.assertEqual(slept.await_count, 3 + 19)

    async def test_remote_stops_a_fade(self):
        tv = FakeTV(Abilities(sound=Sound(levels=range(101), reads_volume=POLL)), volume=30)
        with patch("asyncio.sleep", AsyncMock(side_effect=lambda _: setattr(tv, "volume", 22))):
            await breaks(tv, Wanted(sound=LOWER, fade_down=1))
        self.assertEqual(tv.volume, 22)

    async def test_fades_all_the_way_on_a_device_that_rounds(self):
        for step in (2, 5):
            tv = FakeTV(Abilities(sound=Sound(levels=range(101), reads_volume=POLL)), volume=40)

            async def rounded(level, quiet=False):
                tv.volume = level // step * step
            tv.set_volume = rounded
            unit = TV(tv, Wanted(sound=LOWER, lower="to 10", fade_down=1, fade_up=1))
            with patch.object(asyncio, "sleep", AsyncMock()):
                await unit.hide(True)
                self.assertEqual(tv.volume, 10)
                await unit.hide(False)
            self.assertEqual(tv.volume, 40)

    async def test_fades_by_steps(self):
        tv = FakeTV(Abilities(sound=Sound(mute="set", steps=True, reads_volume=POLL)))
        with patch.object(asyncio, "sleep", AsyncMock()):
            self.assertEqual(await breaks(tv, Wanted(sound=LOWER, lower="3 steps", fade_down=1)),
                             ["step -1", "step -1", "step -1", "step +3"])

    async def test_shows_the_volume_bar_by_default(self):
        tv = FakeTV(Abilities(sound=Sound(steps=True, reads_volume=POLL, quiet="messages off"), messages_off=True))
        self.assertEqual(await breaks(tv, Wanted(sound=LOWER, lower="2 steps")), ["step -2", "step +2"])

    async def test_hides_the_volume_bar_where_asked(self):
        tv = FakeTV(Abilities(sound=Sound(steps=True, reads_volume=POLL, quiet="messages off"), messages_off=True))
        self.assertEqual(await breaks(tv, Wanted(sound=LOWER, lower="2 steps", volume_bar="hide")),
                         ["messages off", "step -2", "step +2", "messages on"])
        flagged = FakeTV(Abilities(sound=Sound(levels=range(0, 101), reads_volume=POLL, quiet="flag")), volume=30)
        self.assertEqual(await breaks(flagged, Wanted(sound=LOWER, lower="to 10", volume_bar="hide")),
                         ["volume 10 quietly", "volume 30 quietly"])

    async def test_never_holds_up_unmuting_to_hide_it(self):
        tv = FakeTV(Abilities(sound=Sound(mute="set", quiet="messages off"), messages_off=True))
        self.assertEqual(await breaks(tv, Wanted(volume_bar="auto")), ["mute", "unmute"])

    async def test_softens(self):
        bar = FakeTV(Abilities(sound=Sound(mute="set", soften=("night",))))
        self.assertEqual(await breaks(bar, Wanted(sound=SOFTEN)), ["night on", "night off"])
        bar.did, bar.get_soften = [], AsyncMock(return_value=True)
        self.assertEqual(await breaks(bar, Wanted(sound=SOFTEN)), [])  # the viewer's own
        with self.assertRaisesRegex(Unsupported, "soundbar"):
            TV(FakeTV(), Wanted(sound=SOFTEN))

    async def test_says_when_a_driver_is_untried(self):
        tried = FakeTV()
        tried.status = "tested"
        self.assertFalse([n for n in TV(tried, Wanted()).notes if "hasn't been tried" in n])
        self.assertTrue([n for n in TV(FakeTV(), Wanted()).notes if "hasn't been tried" in n])

    async def test_refuses_what_the_tv_cant_do(self):
        with self.assertRaisesRegex(Unsupported, "turn the volume down"):
            TV(FakeTV(), Wanted(sound=LOWER))

    def test_extra_volume_support_never_demotes_the_preferred_mute_device(self):
        rich = FakeTV(Abilities(sound=Sound(mute="set", levels=range(101), reads_volume=POLL)))
        other = FakeTV()
        toggle = FakeTV(Abilities(sound=Sound(mute="toggle", reads_mute=POLL)))
        self.assertEqual(choose_sound([toggle, rich, other], Wanted())[0],
                         [(rich, "set"), (other, "set"), (toggle, "toggle")])
        self.assertEqual(choose_sound([other, rich], Wanted())[0], [(other, "set"), (rich, "set")])

    async def test_recovery_follows_a_zone_even_when_the_order_and_labels_change(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        main = dict(kind="denon", host="192.0.2.1")
        other = dict(main, mute="Z2MU", vol="Z2")
        original = settings.Settings(devices=[main, other], data_dir=folder).tv()
        first, second = original.devices
        self.assertEqual(first.name, second.name)
        first.get_mute = AsyncMock(return_value=False)
        first.set_mute = AsyncMock(return_value=True)
        await original.hide(True)
        resume = settings.Settings(devices=[other, dict(main, name="New label")], data_dir=folder).tv()
        self.assertEqual([c.device for c in resume.left], [resume.devices[1]])
        self.assertNotIn(main["host"], (folder / "changed.json").read_text())

    def test_explicit_device_id_is_independent_of_serial_set_id(self):
        self.enterContext(patch.dict(sys.modules, serial=Mock()))
        screen = dict(kind="lg-serial", id="02", device_id="den", port="/dev/null")
        tv = settings.Settings(devices=[screen]).drivers()[0]
        self.assertEqual(tv.fields["id"], "02")
        self.assertEqual(tv.device_id, "den")
        for devices in ([screen, dict(screen, id="03")], [{"kind": "denon", "host": "one"}] * 2):
            with self.assertRaisesRegex(ValueError, "device_id"):
                settings.Settings(devices=devices).drivers()

    async def test_recovery_requires_the_same_device_and_kind(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        file = folder / "changed.json"
        saved = [{"device_id": "main", "device": "denon", "kind": "mute", "to": True, "before": False, "how": "set"}]
        file.write_text(json.dumps(saved))
        moved = dict(kind="denon", host="192.0.2.9", device_id="main")
        for other in (dict(moved, device_id="other"), dict(moved, kind="onkyo"),
                      dict(kind="denon", host="192.0.2.9")):
            unit = settings.Settings(devices=[other], data_dir=folder).tv()
            self.assertFalse(unit.left)
            self.assertIn("Check it with its remote", " ".join(unit.notes))
            unit.save()
            self.assertEqual(json.loads(file.read_text()), saved)

        unit = settings.Settings(devices=[moved], data_dir=folder).tv()
        device = unit.devices[0]
        device.set_mute, device.get_mute = AsyncMock(), AsyncMock(return_value=False)
        await unit.recover()
        device.set_mute.assert_awaited_once_with(False)
        self.assertFalse(file.exists())

    async def test_recovers_even_if_the_device_now_says_it_cant_mute(self):
        file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "changed.json"
        tv = FakeTV()
        await TV(tv, file=file).hide(True)
        tv.probe = AsyncMock(return_value=Abilities())
        unit = TV(tv, file=file)
        with self.assertRaises(Unsupported):
            await unit.probe()
        await unit.recover()
        self.assertFalse(tv.muted)
        self.assertFalse(file.exists())

    async def test_dont_mute_if_recovery_cannot_be_saved(self):
        file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "missing" / "changed.json"
        tv = FakeTV()
        unit = TV(tv, file=file)
        with self.assertRaisesRegex(OSError, "recovery file"):
            await unit.hide(True)
        self.assertFalse(tv.did)
        self.assertFalse(unit.kept.saved)
        file.parent.mkdir()
        await unit.hide(True)
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        await unit.hide(False)
        self.assertFalse(file.exists())

    async def test_recovery_must_finish_before_a_new_break(self):
        file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "changed.json"
        tv = FakeTV()
        await TV(tv, file=file).hide(True)
        unit = TV(tv, file=file)
        with self.assertRaisesRegex(OSError, "previous break"):
            await unit.hide(True)
        await unit.recover()
        await unit.hide(True)
        await unit.hide(False)
        self.assertEqual(tv.did, ["mute", "unmute"] * 2)

    async def test_only_whats_muters_is_kept_to_put_back(self):
        file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "changed.json"
        muted, blind = FakeTV(), FakeTV(Abilities(sound=Sound(mute="toggle")))
        muted.muted = True
        for tv in (muted, blind):  # the viewer's own mute, and one that Muter can't tell is still its own
            await TV(tv, file=file).hide(True)
            self.assertFalse(file.exists())

    async def test_a_mute_that_worked_but_seemed_to_fail_is_undone(self):
        for how, reads in (("set", POLL), ("set", ""), ("toggle", POLL)):
            for error in (OSError("garbled answer"), Uncertain("no answer")):
                tv = FakeTV(Abilities(sound=Sound(mute=how, reads_mute=reads)))
                command = "set_mute" if how == "set" else "toggle_mute"
                real, failures = getattr(tv, command), [error]

                async def lost(*arguments):
                    changed = await real(*arguments)
                    if failures:
                        raise failures.pop()
                    return changed

                for retried in (False, True):
                    tv.muted, failures[:] = False, [error]
                    with self.subTest(how=how, reads=reads, error=error, retried=retried), \
                            patch.object(tv, command, lost):
                        unit = TV(tv)
                        with self.assertRaises(OSError):
                            await unit.hide(True)
                        if retried:
                            await unit.hide(True)
                            self.assertTrue(tv.muted)
                        await unit.hide(False)
                        self.assertFalse(tv.muted)

    async def test_lowering_leaves_a_muted_device_alone(self):
        for lower in ("10 steps", "to 5"):
            tv = FakeTV(Abilities(sound=Sound(mute="set", reads_mute=POLL, levels=range(0, 61), steps=True,
                                              reads_volume=POLL)), volume=30)
            tv.muted = True
            self.assertEqual(await breaks(tv, Wanted(sound=LOWER, lower=lower)), [])

    async def test_lowering_survives_a_lost_reply(self):
        tv = FakeTV(Abilities(sound=Sound(steps=True, reads_volume=POLL)), volume=40)
        real, failures = tv.step_volume, [Uncertain("no answer")]

        async def lost(steps, quiet=False):
            moved = await real(steps, quiet)
            if failures:
                raise failures.pop()
            return moved

        with patch.object(tv, "step_volume", lost):
            unit = TV(tv, Wanted(sound=LOWER, lower="50%"))
            with self.assertRaises(Uncertain):
                await unit.hide(True)
            await unit.hide(True)
            self.assertEqual(tv.volume, 20)
            await unit.hide(False)
        self.assertEqual(tv.volume, 40)

    async def test_notices_the_viewer_unmuting_with_only_the_sound_changed(self):
        polled = FakeTV(Abilities(sound=Sound(mute="set", reads_mute=POLL)))
        unit = TV(polled)
        await unit.hide(True)
        unit.hidden_since -= SETTLE
        self.assertFalse(await unit.viewer_took_over())
        polled.muted = False
        self.assertFalse(await unit.viewer_took_over())  # it asks only every couple of seconds
        unit.asked = 0
        self.assertTrue(await unit.viewer_took_over())
        # Muting again to check could show the TV's mute sign all through the break, so this one is checked at the
        # end.
        probed = FakeTV(Abilities(sound=Sound(mute="set", reads_mute=PROBE)))
        unit = TV(probed)
        for viewer_unmutes in (True, False):
            await unit.hide(True)
            unit.hidden_since -= SETTLE
            probed.muted = not viewer_unmutes
            self.assertFalse(await unit.viewer_took_over())
            await unit.hide(False)
            self.assertIs(unit.viewer_first, viewer_unmutes)
        self.assertEqual(probed.did, ["mute", "unmute"] * 2)

    async def test_notices_the_viewer_changing_a_lowered_volume(self):
        tv = FakeTV(Abilities(sound=Sound(levels=range(0, 101), reads_volume=PUSH)), volume=40)
        unit = TV(tv, Wanted(sound=LOWER, lower="to 10"))

        async def asked(volume):
            tv.volume = volume
            tv.tell(Event("volume", volume))
            return await unit.viewer_took_over()

        await unit.hide(True)
        unit.hidden_since -= SETTLE
        self.assertFalse(await asked(40))  # late to say it changed
        self.assertFalse(await asked(12))  # rounded to its own steps
        self.assertTrue(await asked(14))   # one step up with the remote
        await unit.hide(False)
        self.assertEqual(tv.volume, 14)


class SoundFollowsTests(unittest.IsolatedAsyncioTestCase):
    """Muter changes the sound on the device that's playing it. It skips a receiver that's off, or playing music."""

    def receiver(self, playing):
        tv = FakeTV(Abilities(sound=Sound(mute="set"), knows_playing=True), name="a receiver")
        tv.answer = playing

        async def plays_sound():
            return tv.answer
        tv.plays_sound = plays_sound
        return tv

    async def test_check_reports_the_probed_plan_and_closes_each_device(self):
        from state import State
        from tryout import check
        receiver, tv = self.receiver(False), FakeTV(name="the screen")
        receiver.probe = AsyncMock(return_value=receiver.abilities)
        tv.probe = AsyncMock(return_value=Abilities(sound=Sound(mute="set"), knows_program=POLL))
        tv.get_program = AsyncMock(return_value=Program(title="Private title", app="Player"))
        receiver.close, tv.close = AsyncMock(), AsyncMock()
        unit = TV([receiver, tv], Wanted(sound=MUTE))
        self.assertIs(unit.sound[0], receiver)
        with patch("builtins.print") as report:
            await check(unit, Mock(), [], State(), Mock())
        report.assert_any_call("The sound: the screen, by mute on and off")
        report.assert_any_call("Current app: Player")
        self.assertNotIn("Private title", str(report.call_args_list))
        tv.get_program.assert_awaited_once()
        for driver in (receiver, tv):
            driver.probe.assert_awaited_once()
            driver.close.assert_awaited_once()
            self.assertEqual(driver.did, [])

    async def test_check_fails_when_a_probe_did_not_answer(self):
        from state import State
        from tryout import check
        receiver = self.receiver(True)
        receiver.probe = AsyncMock(side_effect=OSError("offline"))
        receiver.close = AsyncMock()
        with patch("builtins.print") as report, self.assertRaisesRegex(OSError, "device check failed"):
            await check(TV(receiver), Mock(), [], State(), Mock())
        self.assertIn("offline", str(report.call_args_list))
        receiver.close.assert_awaited_once()
        self.assertEqual(receiver.did, [])

    def test_picture_only_device_needs_an_explicit_sound_choice(self):
        screen = FakeTV()
        screen.jobs = {"screen"}
        with self.assertRaisesRegex(Unsupported, 'sound = "keep"'):
            TV(screen)

    async def test_uses_the_receiver_while_it_plays_the_program(self):
        receiver, tv = self.receiver(True), FakeTV(name="the TV")
        unit = TV([receiver, tv], Wanted(sound=MUTE))
        await unit.probe()
        await unit.hide(True)
        await unit.hide(False)
        self.assertEqual((receiver.did, tv.did), (["mute", "unmute"], []))

    async def test_falls_back_to_the_tv_when_the_receiver_is_off(self):
        receiver, tv = self.receiver(False), FakeTV(name="the TV")
        unit = TV([receiver, tv], Wanted(sound=MUTE))
        await unit.probe()
        await unit.hide(True)
        await unit.hide(False)
        self.assertEqual((receiver.did, tv.did), ([], ["mute", "unmute"]))

    async def test_leaves_the_sound_alone_when_nothing_plays_the_program(self):
        receiver = self.receiver(False)
        unit = TV([receiver], Wanted(sound=MUTE))
        await unit.probe()
        with self.assertRaisesRegex(OSError, "Waiting for a device"):
            await unit.hide(True)
        self.assertTrue(unit.shown)
        self.assertFalse(unit.hidden)
        self.assertEqual(receiver.did, [])
        receiver.tell(Event("playing", True))
        await unit.hide(True)
        await unit.hide(False)
        self.assertEqual(receiver.did, ["mute", "unmute"])

    async def test_hears_the_receiver_change_input(self):
        receiver, tv = self.receiver(True), FakeTV(name="the TV")
        unit = TV([receiver, tv], Wanted(sound=MUTE))
        await unit.probe()
        receiver.tell(Event("playing", False))
        self.assertIs(unit.sound[0], tv)
        receiver.tell(Event("lost"))  # it can't say any more, so Muter relies on what it can do
        self.assertIs(unit.sound[0], receiver)

    async def test_keeps_one_device_through_a_break(self):
        receiver, tv = self.receiver(True), FakeTV(name="the TV")
        unit = TV([receiver, tv], Wanted(sound=MUTE))
        await unit.probe()
        await unit.hide(True)
        receiver.tell(Event("playing", False))  # switched input mid-break: the break still ends on the receiver
        await unit.hide(False)
        self.assertEqual((receiver.did, tv.did), (["mute", "unmute"], []))

    async def test_missing_plugin_answers_are_unknown(self):
        speaker = FakeTV()
        speaker.probe = AsyncMock(return_value=None)
        unit = TV(speaker)
        await unit.probe()
        self.assertTrue(any("Abilities" in note for note in unit.notes))
        self.assertIs(unit.sound[0], speaker)

    async def test_failed_updates_do_not_close_the_last_device(self):
        speaker = FakeTV()
        speaker.close = AsyncMock()
        speaker.run = AsyncMock(side_effect=OSError("no updates"))
        unit = TV(speaker)
        with self.assertLogs("muter", level="WARNING"):
            task = asyncio.create_task(unit.run())
            try:
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(task), 0.05)
                speaker.close.assert_not_called()
                await unit.hide(True)
                await unit.hide(False)
                self.assertEqual(speaker.did, ["mute", "unmute"])
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        speaker.close.assert_awaited_once()

    def test_settings_give_jobs(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as file:
            file.write('[[device]]\nkind = "sony"\nhost = "10.0.0.3"\njobs = ["screen"]\n'
                       '[[device]]\nkind = "denon"\nhost = "10.0.0.4"\njobs = "sound"\n')
        self.addCleanup(Path(file.name).unlink)
        unit = settings.read(file.name).tv()
        self.assertEqual([sorted(d.jobs) for d in unit.devices], [["screen"], ["sound"]])
        self.assertEqual(unit.sound[0].kind, "denon")


class StartTests(unittest.IsolatedAsyncioTestCase):
    """What devices report when Muter starts."""
    async def test_chooses_again_with_what_devices_say(self):
        class Learns(Driver):
            name = "a TV that finds its volume service"
            abilities = Abilities(sound=Sound(mute="toggle", steps=True))

            async def probe(self):
                return Abilities(sound=Sound(mute="set", levels=range(0, 101)))

        tv = TV(Learns(), Wanted(sound=MUTE))
        self.assertEqual(tv.sound[1], "blind")
        await tv.probe()
        self.assertEqual(tv.sound[1], "set")

    async def test_goes_on_when_a_device_doesnt_answer(self):
        class Silent(Driver):
            name = "a quiet TV"
            abilities = Abilities(sound=Sound(mute="set"))

            async def probe(self):
                raise OSError("no route")

        tv = TV(Silent(), Wanted(sound=MUTE))
        await tv.probe()
        self.assertEqual(tv.sound[1], "set")
        self.assertTrue(any("a quiet TV didn't answer" in note for note in tv.notes))

    async def test_notices_a_device_that_was_off_at_first(self):
        class Off(Driver):
            name, on = "a TV", False
            abilities = Abilities(sound=Sound(mute="toggle"))

            async def probe(self):
                if not self.on:
                    raise OSError("no route")
                return Abilities(sound=Sound(mute="toggle", reads_mute=POLL))

        device = Off()
        tv = TV(device)
        await tv.probe()
        self.assertEqual(tv.sound[1], "blind")
        device.on = True
        await tv.probe()
        self.assertEqual(tv.sound[1], "toggle")


class Blinker(Driver):
    kind, status = "blinker", "tested"

    def __init__(self, muted=False, **abilities):
        self.abilities = Abilities(**({"sound": Sound(mute="set", reads_mute="poll")} | abilities))
        self.muted, self.did = muted, []

    async def get_mute(self):
        return self.muted

    async def set_mute(self, on):
        self.did.append(on)
        self.muted = on

    async def show_message(self, text):
        self.did.append(text)


class ConfirmTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch("tv.BLINK", 0))

    async def test_once_for_on_and_twice_for_off(self):
        for on, did in ((True, [True, False]), (False, [True, False] * 2)):
            tv = Blinker()
            await TV([tv]).confirm(on)
            self.assertEqual(tv.did, did)

    async def test_sound_cue_needs_a_known_mute_state_on_the_selected_device(self):
        for reads, muted in (("", False), (PROBE, False), (POLL, None), (PUSH, None)):
            with self.subTest(reads=reads):
                tv = Blinker(muted=muted, sound=Sound(mute="set", reads_mute=reads))
                other = Blinker()
                await TV([tv, other]).confirm(True)
                self.assertEqual((tv.did, other.did), ([], []))

    async def test_a_second_cut_needs_a_fresh_unmuted_report(self):
        tv = Blinker()
        tv.get_mute = AsyncMock(side_effect=[False, False, None])  # start, restored, second cue
        await TV([tv]).confirm(False)
        self.assertEqual(tv.did, [True, False])

    async def test_unmuting_with_the_remote_ends_the_whole_cue(self):
        tv = FakeTV(Abilities(sound=Sound(mute="toggle", reads_mute=POLL)))
        with patch("tv.asyncio.sleep", side_effect=lambda _: setattr(tv, "muted", False)):
            await TV(tv).confirm(False)
        self.assertEqual(tv.did, ["toggle"])
        self.assertFalse(tv.muted)

    async def test_a_line_on_screen_where_the_tv_can(self):
        tv = Blinker(message=True)
        await TV([tv]).confirm(False)
        self.assertEqual(tv.did, ["Muter is off"])

    async def test_turning_itself_on_or_off_never_cuts_the_sound(self):
        tv = Blinker()
        await TV([tv]).confirm(False, cut=False)
        self.assertEqual(tv.did, [])
        tv = Blinker(message=True)
        await TV([tv]).confirm(True, cut=False)
        self.assertEqual(tv.did, ["Muter is on"])

    async def test_keeping_the_sound_never_cuts_it(self):
        tv = Blinker()
        await TV([tv], Wanted(sound="keep")).confirm(True)
        self.assertEqual(tv.did, [])

    async def test_a_tv_the_viewer_muted_stays_muted(self):
        tv = Blinker(muted=True)
        await TV([tv]).confirm(True)
        self.assertEqual(tv.did, [])

    async def test_failing_halfway_is_put_right_by_the_next_show(self):
        tv = Blinker()
        unit = TV([tv])
        with patch.object(tv, "set_mute", AsyncMock(side_effect=[None, OSError("offline")])):
            with self.assertRaises(OSError):
                await unit.confirm(True)
        await unit.hide(False)
        self.assertEqual(tv.did, [False])
