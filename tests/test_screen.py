"""Tests what a break does to the screen (screen.py). This is optional, and the rest of Muter runs without it."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from tests.pretend import FakeTV, Link, make
import plugins
import settings
from parts import KEEP, LOWER, POLL, PROBE, PUSH, Abilities, Event, Sound, Status, Uncertain, Unsupported
from screen import BLANK, DIM, PIP, SPLIT, SWITCH, ScreenEffect, can_do, describe
from sound import Wanted
from changes import SETTLE
from tv import TV


def with_screen(sound=Sound(mute="set"), messages_off=False, **screen):
    """A pretend TV that can do these to the screen."""
    return FakeTV(Abilities(sound=sound, screen=screen, messages_off=messages_off))


def blanks(**more):
    return with_screen(blank="panel", **more)


def pip_tv(*places):
    return with_screen(pip=dict(places=frozenset(places), shows=frozenset({"hdmi2"})))


def split_tv(*places):
    return with_screen(split=dict(places=frozenset(places), shows=frozenset({"hdmi2"})))


def remote_tv():
    """A TV that says whether a command changed anything, which is how Muter notices the remote."""
    return with_screen(Sound(mute="set", steps=True, reads_volume=POLL, reads_mute=PROBE), messages_off=True,
                       pip=dict(places=frozenset({"top-left"}), shows=frozenset({"hdmi2"})))


def showing(kind, **options):
    return ScreenEffect(kind, **{"muter_input": "hdmi2", **options})


async def breaks(tv, screen, count=1, **sound):
    unit = TV(tv, Wanted(**sound), screen)
    for _ in range(count):
        await unit.hide(True)
        await unit.hide(False)
    return tv.did


class WhatsAskedTests(unittest.TestCase):
    def test_refuses_what_makes_no_sense(self):
        for wrong in (dict(kind="sideways"), dict(pip_location="left"), dict(split_location="top"), dict(dim="dark"),
                      dict(show=""), dict(split_size="huge")):
            with self.assertRaises(ValueError, msg=wrong):
                ScreenEffect(**wrong)

    def test_says_what_it_will_do(self):
        self.assertEqual(str(TV(blanks(), screen=ScreenEffect(BLANK))).split(",")[0], "mute and turn the screen off")
        self.assertIn("top left", str(ScreenEffect(PIP, pip_location="top-left")))
        self.assertIn("the ad on the right", str(ScreenEffect(SPLIT, split_location="right")))

    def test_every_drivers_screen_abilities_make_sense(self):
        tried = []
        for kind in plugins.known("device"):
            driver = plugins.find("device", kind)
            if driver.status == "guessed":
                with self.assertRaisesRegex(ValueError, "guessed commands"):
                    plugins.make("device", {"kind": kind})
                tried.append(kind)
                continue
            port = {"port": "/dev/null"} if kind in plugins.table_files() and "port" in driver.takes() else {}
            for options in ({}, {"host": "192.0.2.1"}, port, {"host": "192.0.2.1", "entity": "media_player.x"},
                            {"brand": "samsung"}, {"to": 0}):
                with patch("plugins.missing", return_value=[]), patch.dict(sys.modules, serial=Mock()):
                    try:
                        device = plugins.make("device", {"kind": kind, **options})
                    except ValueError:
                        continue
                describe(device)
                for does, command in (("blank", "blank"), ("dim", "dim"), ("backlight", "backlight"), ("inputs", "input"),
                                      ("pip", "layout"), ("split", "layout")):
                    if getattr(can_do(device), does):
                        self.assertTrue(hasattr(device, f"set_{command}"), f"{kind} has no set_{command}")
                tried.append(kind)
                break
        self.assertEqual(set(plugins.known("device")) - set(tried), set())

    def test_unknown_abilities_are_refused(self):
        with self.assertRaisesRegex(Unsupported, "blnk"):
            TV(with_screen(blnk="panel"), screen=ScreenEffect(BLANK))

    def test_the_settings_choose_it(self):
        def read(text, *overrides):
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "settings.toml"
                path.write_text(text)
                return settings.read(path, overrides)

        section = ('[screen]\nkind = "pip"\nmuter_input = "hdmi"\npip_location = "top-left"\n[[device]]\n'
                   'kind = "panasonic-pro"\nport = "/dev/ttyUSB1"\n')
        with patch.dict(sys.modules, serial=Mock()):
            unit = read(section, "screen.pip_location=top-right").tv()
            self.assertEqual((unit.screen.how, unit.screen.pip_location), (PIP, "top-right"))
            # Another kind on the command line, or while Muter runs, keeps the rest of the section.
            self.assertEqual(read(section, "screen=split").tv().screen.muter_input, "hdmi")
            real = settings.read
            with patch.object(settings, "read", lambda overrides: real("/nonexistent", overrides)):
                self.assertEqual(settings.change(["screen=pip"], ["screen=blank"]).make_screen().kind, BLANK)
            self.assertIsNone(read(section, "screen=keep").tv().screen)
        self.assertEqual(read('screen = "blank"\n').make_screen(), ScreenEffect(BLANK))
        self.assertIsNone(read("").make_screen())
        for wrong, said in (('[screen]\nkind = "pip"\ncorner = "top-left"\n', "corner"),
                            ('[screen]\ndim = "very"\n', "Dim is")):
            with self.assertRaisesRegex(ValueError, said):
                read(wrong).make_screen()


class ScreenTests(unittest.IsolatedAsyncioTestCase):
    async def test_goes_on_after_the_sound_and_back_before_it(self):
        self.assertEqual(await breaks(blanks(), ScreenEffect(BLANK)), ["mute", "blank", "unblank", "unmute"])

    async def test_lost_reply(self):
        tv = blanks()
        tv.get_blank = AsyncMock(side_effect=[False, False])
        tv.fail["blank"] = Uncertain("lost")
        unit = TV(tv, screen=ScreenEffect(BLANK))
        with self.assertRaises(Uncertain):
            await unit.hide(True)
        await unit.hide(True)
        await unit.hide(False)
        self.assertIn("unblank", tv.did)

    async def test_failure_does_not_block_the_sound_or_restore_it_twice(self):
        tv = blanks()
        tv.fail["unblank"] = OSError("busy")
        unit = TV(tv, screen=ScreenEffect(BLANK))
        await unit.hide(True)
        with self.assertRaises(OSError):
            await unit.hide(False)
        self.assertFalse(tv.muted)
        await unit.hide(False)
        self.assertEqual(tv.did, ["mute", "blank", "unmute", "unblank"])

    async def test_carries_on_after_a_failure(self):
        tv = blanks()
        tv.fail["blank"] = OSError("busy")
        unit = TV(tv, screen=ScreenEffect(BLANK))
        with self.assertRaises(OSError):
            await unit.hide(True)
        await unit.hide(True)
        self.assertEqual(tv.did, ["mute", "blank"])

    async def test_repeats_an_unblank_the_tv_ignored(self):
        tv = blanks()
        tv.get_blank = AsyncMock(side_effect=[False] + [True] * 4 + [False])
        unit = TV(tv, screen=ScreenEffect(BLANK))
        await unit.hide(True)
        with patch.object(asyncio, "sleep", AsyncMock()), self.assertRaisesRegex(OSError, "hasn't gone back"):
            await unit.hide(False)
        await unit.hide(False)
        self.assertEqual(tv.did, ["mute", "blank", "unblank", "unmute", "unblank"])

    async def test_shows_the_volume_coming_back(self):
        tv = blanks(sound=Sound(mute="set", steps=True, reads_volume=POLL, quiet="messages off"), messages_off=True)
        with patch.object(asyncio, "sleep", AsyncMock()) as slept:
            self.assertEqual(await breaks(tv, ScreenEffect(BLANK), sound=LOWER, lower="2 steps", fade_down=1),
                             ["step -1", "step -1", "messages off", "blank", "unblank", "messages on", "step +2"])
        slept.assert_awaited_with(0.5)
        tv.did = []
        self.assertEqual(await breaks(tv, ScreenEffect(BLANK), volume_bar="show"),
                         ["mute", "messages off", "blank", "unblank", "messages on", "unmute"])

    async def test_messages_go_off_after_the_mute_window_and_back_on_last(self):
        tv = blanks(messages_off=True)
        with patch.object(asyncio, "sleep", AsyncMock()) as slept:
            self.assertEqual(await breaks(tv, ScreenEffect(BLANK)),
                             ["mute", "messages off", "blank", "unblank", "unmute", "messages on"])
        slept.assert_awaited_with(0.5)

    async def test_falls_back_and_says_so(self):
        dims = with_screen(dim=("medium",))
        self.assertIn("dim instead", " ".join(TV(dims, screen=ScreenEffect(BLANK)).notes))
        self.assertEqual(await breaks(dims, ScreenEffect(DIM, dim="low")), ["mute", "dim medium", "unmute", "dim None"])
        switches = with_screen(inputs=frozenset({"hdmi1", "hdmi2"}), reads=POLL)
        did = await breaks(switches, ScreenEffect(PIP, muter_input="hdmi2"))
        self.assertEqual(did[1:3], ["switch hdmi2", "switch hdmi1"])
        with self.assertRaisesRegex(Unsupported, "which TV input Muter is plugged into"):
            TV(switches, screen=ScreenEffect(SWITCH))

    async def test_refuses_what_the_tv_cant_do(self):
        for tv, screen in ((blanks(), ScreenEffect(PIP)),
                           (pip_tv("bottom-right"), showing(PIP, pip_location="top-left")),
                            (split_tv("left"), showing(SPLIT, split_location="right"))):
            with self.assertRaisesRegex(Unsupported, screen.kind):
                TV(tv, screen=screen)
        blind = with_screen(inputs=frozenset({"hdmi1", "hdmi2"}))
        with self.assertRaisesRegex(Unsupported, "hdmi9 isn't an input"):
            TV(blind, screen=ScreenEffect(SWITCH, muter_input="hdmi2", usual_input="hdmi9"))
        self.assertEqual(await breaks(blind, ScreenEffect(SWITCH, muter_input="hdmi2", usual_input="hdmi1")),
                         ["mute", "switch hdmi2", "switch hdmi1", "unmute"])

    async def test_a_refused_change_leaves_the_old_one(self):
        tv = blanks()
        unit = TV(tv, screen=ScreenEffect(BLANK))
        with self.assertRaises(Unsupported):
            unit.want(Wanted(sound=KEEP), ScreenEffect(PIP))
        self.assertEqual((unit.wanted.sound, unit.screen.kind), ("mute", BLANK))
        unit.want(Wanted())
        await unit.hide(True)
        self.assertEqual(tv.did, ["mute"])

    async def test_switches_back_only_if_still_on_muter(self):
        tv = with_screen(inputs=frozenset({"hdmi1", "hdmi2"}), reads=POLL)
        unit = TV(tv, screen=ScreenEffect(SWITCH, muter_input="hdmi2"))
        await unit.hide(True)
        tv.input = "hdmi3"  # the viewer changed input
        await unit.hide(False)
        self.assertEqual(tv.did, ["mute", "switch hdmi2", "unmute"])

    async def test_leaves_it_alone_when_it_cant_identify_the_return_input(self):
        tv = with_screen(inputs={"hdmi2"}, reads=POLL)
        tv.input = ""
        self.assertEqual(await breaks(tv, ScreenEffect(SWITCH, muter_input="hdmi2")), ["mute", "unmute"])

    async def test_never_switches_away_from_an_unselectable_app(self):
        tv = with_screen(inputs={"hdmi1", "hdmi2"}, reads=POLL)
        tv.input = "unmapped"
        self.assertEqual(await breaks(tv, showing(SWITCH)), ["mute", "unmute"])
        with self.assertRaisesRegex(Unsupported, "hdmi9"):
            TV(tv, screen=showing(SWITCH, usual_input="hdmi9"))

    async def test_missing_input_report_keeps_the_return_pending_but_restores_sound(self):
        tv = with_screen(inputs={"hdmi1", "hdmi2"}, reads=POLL)
        unit = TV(tv, screen=showing(SWITCH))
        await unit.hide(True)
        with patch.object(tv, "get_input", AsyncMock(return_value="")):
            with self.assertRaisesRegex(OSError, "selected input"):
                await unit.hide(False)
        self.assertFalse(tv.muted)
        self.assertFalse(unit.shown)
        await unit.hide(False)
        self.assertEqual(tv.input, "hdmi1")

    async def test_slow_picture_does_not_keep_audio_muted(self):
        tv = blanks()
        unit = TV(tv, screen=ScreenEffect(BLANK))
        await unit.hide(True)
        tv.set_blank = lambda on: asyncio.Event().wait()
        with patch("changes.SCREEN_TIMEOUT", 0.01), self.assertRaises(TimeoutError):
            await asyncio.wait_for(unit.hide(False), 1)
        self.assertFalse(tv.muted)

    async def test_cant_switch_away_from_the_input_it_watches(self):
        tv = with_screen(inputs={"hdmi2"}, reads=POLL)
        tv.only_input = "hdmi1"
        with self.assertRaisesRegex(Unsupported, "only_input"):
            TV(tv, screen=ScreenEffect(SWITCH, show="hdmi2"))

    async def test_small_picture_goes_where_asked(self):
        rotating = await breaks(pip_tv("top-left", "bottom-right"), showing(PIP), 3)
        self.assertEqual([a for a in rotating if a.startswith("pip")], ["pip bottom-right", "pip top-left",
                                                                        "pip bottom-right"])
        fixed = await breaks(pip_tv("top-left", "bottom-right"), showing(PIP, pip_location="top-left"), 2)
        self.assertEqual([a for a in fixed if a.startswith("pip")], ["pip top-left"] * 2)
        self.assertEqual([a for a in await breaks(pip_tv(), showing(PIP)) if a.startswith("pip")], ["pip"])

    async def test_split_goes_on_the_side_asked(self):
        self.assertIn("split", await breaks(split_tv("left"), showing(SPLIT)))
        self.assertIn("split right", await breaks(split_tv("left", "right"), showing(SPLIT, split_location="right")))

    async def test_uses_each_device_for_what_it_does_best(self):
        bar = FakeTV(Abilities(sound=Sound(mute="set", levels=range(0, 101), reads_volume=PUSH)), name="a soundbar")
        tv = blanks(sound=Sound(mute="toggle"))
        unit = TV([bar, tv], screen=ScreenEffect(BLANK))
        self.assertEqual((unit.sound[0], unit.screen.device), (bar, tv))
        await unit.hide(True)
        await unit.hide(False)
        self.assertEqual((bar.did, tv.did), (["mute", "unmute"], ["blank", "unblank"]))

    async def test_jobs_say_what_each_device_is_for(self):
        soundbar = FakeTV(Abilities(sound=Sound(mute="toggle", reads_mute=POLL)), name="the soundbar")
        tv = blanks()
        tv.jobs = frozenset({"screen"})
        unit = TV([tv, soundbar], screen=ScreenEffect(BLANK))
        self.assertEqual((unit.sound, unit.screen.device), ((soundbar, "toggle"), tv))

    async def test_the_next_muter_puts_back_what_a_power_cut_left(self):
        file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "changed.json"
        real_sleep = asyncio.sleep
        for kind, put_back in ((BLANK, ["unblank", "unmute", "messages on"]),
                               (SWITCH, ["switch hdmi1", "unmute", "messages on"]),
                               (PIP, ["one picture", "unmute", "messages on"])):
            tv = with_screen(messages_off=True, blank="video", inputs=frozenset({"hdmi1", "hdmi2"}), reads=POLL,
                              pip=dict(places=frozenset({"top-left"}), shows=frozenset({"hdmi2"})))
            with patch.object(asyncio, "sleep", lambda s: real_sleep(0)):
                await TV(tv, screen=ScreenEffect(kind, muter_input="hdmi2"), file=file).hide(True)
                self.assertTrue(file.exists())
                tv.did, tv.fail = [], {"unmute": OSError("still starting")}
                # It puts it back even if the settings don't ask for that any more.
                running = asyncio.ensure_future(TV(tv, file=file).run())
                for _ in range(20):
                    await real_sleep(0)
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
            self.assertEqual(tv.did, put_back)
            self.assertFalse(file.exists())

    async def test_viewer_keeps_new_brightness(self):
        tv = with_screen(dim=("medium",))
        tv.get_dim = AsyncMock(side_effect=["low", "high"])
        self.assertEqual(await breaks(tv, ScreenEffect(DIM), sound=KEEP), ["dim medium"])

    async def test_dims_only_a_brighter_screen(self):
        for before, did in ((None, ["dim medium", "dim None"]), ("low", ["dim medium", "dim low"]),
                            ("the TV's own", ["dim medium", "dim the TV's own"]), ("medium", []), ("high", []),
                            ("blank", [])):
            tv = with_screen(dim=("medium",))
            tv.get_dim = AsyncMock(side_effect=[before, "medium"])
            self.assertEqual(await breaks(tv, ScreenEffect(DIM), sound=KEEP), did, before)
        for before, did in ((90, [50, 90]), (50, []), (20, [])):
            tv = with_screen(backlight=range(0, 101))
            tv.get_backlight, tv.set_backlight = AsyncMock(side_effect=[before, 50]), AsyncMock()
            await breaks(tv, ScreenEffect(DIM, dim="50%"), sound=KEEP)
            self.assertEqual([call.args[0] for call in tv.set_backlight.await_args_list], did, before)

    async def test_poll_for_remote_on_active_sound_device_only(self):
        bar, tv = FakeTV(Abilities(sound=Sound(mute="set", reads_mute=POLL))), blanks(sound=Sound())
        unit = TV([bar, tv], screen=ScreenEffect(BLANK))
        await unit.hide(True)
        tv.tell(Event("mute", False))
        self.assertFalse(await unit.viewer_took_over())
        bar.muted = False
        self.assertFalse(await unit.viewer_took_over())  # it may just be slow to say it's muted
        unit.hidden_since -= SETTLE
        self.assertTrue(await unit.viewer_took_over())

    async def test_notices_the_viewer_unmuting(self):
        tv = blanks(sound=Sound(mute="set", reads_mute=PROBE))
        unit = TV(tv, screen=ScreenEffect(BLANK))
        await unit.hide(True)
        self.assertFalse(await unit.viewer_took_over())
        tv.muted = False  # unmuted with the remote, right away
        self.assertTrue(await unit.viewer_took_over())
        self.assertTrue(tv.muted)  # muted again until the break is shown
        await unit.hide(False)
        self.assertFalse(tv.muted)
        for event in (Event("mute", False), Event("blank", False)):
            pushed = blanks(sound=Sound(mute="set", reads_mute=PUSH))
            unit = TV(pushed, screen=ScreenEffect(BLANK))
            await unit.hide(True)
            pushed.tell(event)
            self.assertTrue(await unit.viewer_took_over())
            self.assertFalse(await unit.viewer_took_over())

    async def test_after_the_remote_the_tv_shows_its_volume_and_plays_before_the_screen_changes(self):
        tv = remote_tv()
        unit = TV(tv, screen=showing(PIP))
        with patch.object(asyncio, "sleep", AsyncMock()):
            await unit.hide(True)
            self.assertFalse(await unit.viewer_took_over())
            tv.muted = False
            self.assertTrue(await unit.viewer_took_over())
            tv.did.clear()
            await unit.hide(False)
            self.assertEqual(tv.did, ["messages on", "unmute", "one picture"])
            tv.did.clear()
            await unit.hide(True)
            await unit.hide(False)  # the next break ends by itself, so nothing pops up
        self.assertEqual(tv.did[-3:], ["one picture", "unmute", "messages on"])

    async def test_after_the_remote_a_lowered_volume_shows_its_bar_too(self):
        tv = remote_tv()
        unit = TV(tv, Wanted(sound=LOWER, lower="2 steps"), showing(PIP))
        with patch.object(asyncio, "sleep", AsyncMock()):
            await unit.hide(True)
            tv.did.clear()
            unit.by_remote = True
            await unit.hide(False)
        self.assertEqual(tv.did, ["messages on", "step +2", "one picture"])

    async def test_after_the_remote_a_change_that_fails_holds_up_nothing_else(self):
        tv = remote_tv()
        unit = TV(tv, screen=showing(PIP))
        with patch.object(asyncio, "sleep", AsyncMock()):
            await unit.hide(True)
            tv.muted = False
            self.assertTrue(await unit.viewer_took_over())
            tv.did.clear()
            tv.fail["messages on"] = Uncertain("lost")
            with self.assertRaises(Uncertain):
                await unit.hide(False)
            await unit.hide(False)
        self.assertEqual(tv.did, ["unmute", "one picture", "messages on"])
        self.assertTrue(unit.shown)

    async def test_notices_the_remote_in_a_break_that_is_only_partly_hidden(self):
        tv = remote_tv()
        tv.fail["pip top-left"] = Uncertain("lost")
        unit = TV(tv, screen=showing(PIP))
        with patch.object(asyncio, "sleep", AsyncMock()):
            with self.assertRaises(Uncertain):  # the TV missed it, as the viewer was unmuting
                await unit.hide(True)
            tv.muted = False
            self.assertTrue(await unit.viewer_took_over())
            tv.did.clear()
            await unit.hide(False)
            self.assertFalse(await unit.viewer_took_over())
        self.assertEqual(tv.did, ["messages on", "unmute", "one picture"])


class CardTests(unittest.TestCase):
    """Muter's own card, which starts when the TV first needs to show it."""

    def screen(self, tv, card, **options):
        screen = ScreenEffect(make_card=Mock(side_effect=card), **options)
        screen.choose([tv])
        return screen

    def test_starts_when_its_to_be_shown_and_hears_of_each_break(self):
        card = Mock()
        screen = self.screen(pip_tv("top-left"), [card], kind=PIP, muter_input="hdmi2")
        for status in (Status(on=True), Status(on=True, hiding=True)):
            screen.changed(status)
        screen.make_card.assert_called_once_with()
        self.assertEqual([told.args[0].hiding for told in card.changed.call_args_list], [False, True])
        screen.close()
        screen.close()
        card.close.assert_called_once_with()

    def test_isnt_started_for_nothing(self):
        for tv, options in ((blanks(), dict(kind=BLANK)), (pip_tv("top-left"), dict(kind=PIP, show="hdmi2"))):
            screen = self.screen(tv, [], **options)
            screen.changed(Status(on=True))
            screen.make_card.assert_not_called()

    def test_nothing_to_draw_on_is_said_once(self):
        screen = self.screen(pip_tv("top-left"), OSError("no framebuffer"), kind=PIP, muter_input="hdmi2")
        with self.assertLogs("muter") as logs:
            screen.changed(Status(on=True))
            screen.changed(Status(on=True, hiding=True))
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(screen.changes([]), [])

    def test_a_change_of_settings_keeps_or_closes_it(self):
        card = Mock()
        unit = TV(pip_tv("top-left"), screen=showing(PIP, make_card=lambda: card))
        unit.screen.changed(Status(on=True))
        unit.want(Wanted(sound=KEEP), showing(PIP))  # the same settings
        card.close.assert_not_called()
        unit.want(Wanted())
        card.close.assert_called_once_with()


class OlderTVTests(unittest.IsolatedAsyncioTestCase):
    """The screen commands that older TVs need, each tested with a table that uses it."""

    def table_tv(self, name, replies):
        tv = make(name, {"port": "/dev/null"})
        tv.link = Link(replies)
        return tv

    def setUp(self):
        self.enterContext(patch.dict(sys.modules, serial=Mock()))

    async def test_nec_chooses_the_second_picture_after_showing_it(self):
        tv = self.table_tv("nec-plasma", [])
        commands, _ = tv.layout_commands({"kind": SPLIT, "ad": "", "show": "video 1", "size": "equal"})
        self.assertEqual(commands[:2], ["DF 80 60 07 01 01", ["DF 80 60 07 01 21", "DF 80 60 47 01 01",
                                                              "DF 80 60 07 01 20"]])

    async def test_panasonic_swaps_the_ad_into_the_small_picture(self):
        layout = {"kind": PIP, "ad": "bottom-right", "show": "video", "size": ""}
        self.assertEqual(self.table_tv("panasonic-pro", []).layout_commands(layout), (["ISS:VD1", "DWA:PIP1"], True))

    async def test_fujitsu_dims_by_luminance(self):
        for dim, level in (("low", 14), ("10%", 8)):  # 70% of 20, and the lowest it goes
            screen = ScreenEffect(DIM, dim=dim)
            screen.choose([self.table_tv("fujitsu-plasmavision", [])])
            change = screen.changes([])[-1]
            self.assertEqual((change.kind, change.to), ("backlight", level))

    async def test_lg_reads_back_its_energy_saving_to_restore_it(self):
        tv = self.table_tv("lg-serial", [b"l 01 OK00x", b"q 01 OK02x", b"q 01 OK03x", b"q 01 OK03x", b"q 01 OK02x",
                                         b"l 01 OK01x"])
        unit = TV(tv, Wanted(sound=KEEP), ScreenEffect(DIM, dim="high"))
        await unit.hide(True)
        await unit.hide(False)
        self.assertEqual(tv.link.sent, [b"kl 01 00\r", b"jq 01 ff\r", b"jq 01 03\r",
                                        b"jq 01 ff\r", b"jq 01 02\r", b"kl 01 01\r"])
