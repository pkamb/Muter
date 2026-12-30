"""Tests for the 2006 Pioneer Elite plasmas: the exact commands that were tested on a real one."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from tests.pretend import Link, make
from parts import LOWER, PROBE, Uncertain, Unsupported
from screen import BLANK, CORNERS, PIP, SPLIT, ScreenEffect, can_do
from sound import Wanted
from tv import TV


class Echo(Link):
    """A pretend serial link that echoes each command, or gives the replies in its script."""

    async def ask(self, data, **options):
        if not self.replies:
            self.replies.append(b"\x02" + data[3:-1] + b"\x03")
        return await super().ask(data, **options)


def pioneer(replies=()):
    tv = make("pioneer-elite-2006", {"port": "/dev/null"})
    tv.link = Echo(replies)
    return tv


def showing(kind, **options):
    return ScreenEffect(kind, muter_input="antenna", **options)


def sent(tv):
    return " ".join(data[3:-1].decode() for data in tv.link.sent)


class PioneerTests(unittest.IsolatedAsyncioTestCase):
    async def commands(self, screen=None, count=1, **sound):
        """The commands that each break sends, to hide it and then to show the program again."""
        tv = pioneer()
        unit = TV(tv, Wanted(**sound), screen)
        sent = []
        with patch.object(asyncio, "sleep", AsyncMock()):
            for _ in range(count):
                await unit.hide(True)
                sent += [d[3:-1].decode() for d in tv.link.sent] + ["|"]
                tv.link.sent = []
                await unit.hide(False)
                sent += [d[3:-1].decode() for d in tv.link.sent]
                tv.link.sent = []
        return " ".join(sent)

    async def test_mutes(self):
        self.assertEqual(await self.commands(), "AMTS01 | AMTS00")

    async def test_volume_keys_work_but_cannot_restore_an_unknown_level(self):
        tv = pioneer()
        with self.assertRaisesRegex(Unsupported, "report the level"):
            TV(tv, Wanted(sound=LOWER, lower="2 steps"))
        self.assertEqual(sent(tv), "")
        await tv.step_volume(-2)
        await tv.step_volume(2)
        self.assertEqual(sent(tv), "VOLDW1 VOLDW1 VOLUP1 VOLUP1")

    async def test_lost_reply(self):
        for retry in (True, False):
            tv = pioneer([b"", b"\x02XXX\x03", b"\x02AMTS00\x03"])
            unit = TV(tv, Wanted())
            with self.assertRaises(Uncertain):
                await unit.hide(True)
            if retry:
                await unit.hide(True)
            await unit.hide(False)
            self.assertEqual(tv.link.sent[-1], b"\x02**AMTS00\x03")

    async def test_keeps_the_viewers_mute(self):
        tv = pioneer([b"\x02XXX\x03"])
        unit = TV(tv, Wanted())
        await unit.hide(True)
        await unit.hide(False)
        self.assertEqual(tv.link.sent, [b"\x02**AMTS01\x03"])

    async def test_refused_command_is_certain(self):
        tv = pioneer([b"\x02ERR\x03"])
        with self.assertRaises(OSError) as raised:
            await tv.set_mute(True)
        self.assertNotIsInstance(raised.exception, Uncertain)

    def test_the_sound_it_can_change(self):
        sound = pioneer().abilities.sound
        self.assertEqual((sound.mute, sound.reads_mute, sound.reads_volume), ("set", PROBE, ""))

    async def test_changes_the_screen(self):
        self.assertEqual(await self.commands(showing(BLANK)), "AMTS01 OSDS00 VMTS01 | VMTS00 AMTS00 OSDS01")
        self.assertEqual(await self.commands(showing(PIP), 2),
                         "AMTS01 OSDS00 MSTS02 MSTS08 | MSTS08 MSTS00 AMTS00 OSDS01 "
                         "AMTS01 OSDS00 MSTS03 MSTS08 | MSTS08 MSTS00 AMTS00 OSDS01")

    async def test_pip_and_split_go_where_asked(self):
        self.assertEqual(await self.commands(showing(PIP, pip_location="top-left"), 2),
                         "AMTS01 OSDS00 MSTS04 MSTS08 | MSTS08 MSTS00 AMTS00 OSDS01 "
                         "AMTS01 OSDS00 MSTS04 MSTS08 | MSTS08 MSTS00 AMTS00 OSDS01")
        self.assertEqual(await self.commands(showing(SPLIT)), "AMTS01 OSDS00 MSTS06 | MSTS00 AMTS00 OSDS01")
        self.assertEqual(await self.commands(showing(SPLIT, split_location="right")),
                         "AMTS01 OSDS00 MSTS06 MSTS08 | MSTS08 MSTS00 AMTS00 OSDS01")
        self.assertEqual(await self.commands(showing(SPLIT, split_size="ad-big")),
                         "AMTS01 OSDS00 MSTS07 | MSTS00 AMTS00 OSDS01")

    async def test_a_swap_that_got_no_answer_is_sent_again(self):
        """The TV misses commands while someone uses its remote. If it did swap after all, going back to the watched
        input corrects that."""
        for options, back in (({}, ""), ({"usual_input": "input 5"}, " INPS05"), ({"usual_input": "gone"}, "")):
            tv = pioneer([b"\x02AMTS01\x03", b"\x02OSDS00\x03", b"\x02MSTS02\x03", b""])
            unit = TV(tv, screen=showing(PIP, **options))
            with patch.object(asyncio, "sleep", AsyncMock()):
                with self.assertRaises(Uncertain):
                    await unit.hide(True)
                for hide in (True, False, True, False):  # only the first break has to go back to that input
                    await unit.hide(hide)
            self.assertEqual(sent(tv), "AMTS01 OSDS00 MSTS02 MSTS08 MSTS02 MSTS08 MSTS08 MSTS00" + back + " AMTS00 OSDS01 "
                             "AMTS01 OSDS00 MSTS03 MSTS08 MSTS08 MSTS00 AMTS00 OSDS01")

    async def test_waits_longer_for_the_screen_than_for_the_sound(self):
        tv, waits = pioneer(), []
        ask = tv.link.ask

        async def asked(data, timeout=None, **others):
            waits.append((data[3:-1].decode(), timeout))
            return await ask(data, **others)

        tv.link.ask = asked
        with patch.object(asyncio, "sleep", AsyncMock()):
            await TV(tv, screen=showing(PIP)).hide(True)
        self.assertEqual(waits, [("AMTS01", None), ("OSDS00", None), ("MSTS02", 3), ("MSTS08", 3)])

    def test_the_layouts_it_can_show(self):
        can = can_do(pioneer())
        self.assertEqual(can.pip.shows, {"antenna"})
        self.assertEqual(can.pip.places, set(CORNERS))
        self.assertEqual(can.split.places, {"left", "right"})
