"""Tests whats_on.py, which combines what's known about what's on."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from tests.pretend import FakeTV
from parts import POLL, PUSH, Abilities, Event, Program, Sound
from tv import TV
from whats_on import WhatsOn


def polled(name="the TV", **said):
    source = FakeTV(Abilities(sound=Sound(mute="set"), knows_program=POLL), name=name)
    source.get_program = AsyncMock(return_value=Program(**said))
    return source


class WhatsOnTests(unittest.IsolatedAsyncioTestCase):
    async def test_puts_together_what_each_source_says(self):
        box, tv = FakeTV(Abilities(knows_program=PUSH), name="the box"), polled(title="HDMI", channel="ESPN")
        whats_on = WhatsOn([box, tv], Mock(program=Program(title="From AirPlay", more={"genre": "Sports"})))
        await whats_on.ask()
        box.tell(Event("program", Program(title="The Game", app="Sports")))
        self.assertEqual(whats_on.program,
                         Program(title="The Game", channel="ESPN", app="Sports", more={"genre": "Sports"}))
        tv.get_program.side_effect = OSError("off")
        await whats_on.ask()
        self.assertEqual(whats_on.program, Program(title="The Game", app="Sports", more={"genre": "Sports"}))

    async def test_only_devices_with_that_job_are_asked(self):
        tv = polled(app="Its own app")
        tv.jobs = frozenset({"sound"})
        whats_on = WhatsOn([tv])
        await whats_on.ask()
        tv.tell(Event("program", Program(app="Its own app")))
        tv.get_program.assert_not_awaited()
        self.assertEqual((whats_on.knows_app, whats_on.program), (False, Program()))
        self.assertTrue(WhatsOn([polled()]).knows_app)

    async def test_with_nothing_to_say_it_nothing_is_on(self):
        self.assertEqual(WhatsOn([]).program, Program())

    async def test_a_plug_ins_mistake_is_no_answer(self):
        source = polled()
        source.get_program.return_value = None
        whats_on = WhatsOn([source])
        await whats_on.ask()
        self.assertEqual(whats_on.program, Program())
        source.tell(Event("program", None))
        self.assertEqual(whats_on.program, Program())

    async def test_one_device_can_say_whats_on_and_be_muted(self):
        roku = FakeTV(Abilities(sound=Sound(mute="set", reads_mute=PUSH), knows_program=PUSH))
        tv, whats_on = TV(roku), WhatsOn([roku])
        await tv.hide(True)
        roku.tell(Event("program", Program(app="Sports")))
        self.assertEqual(whats_on.program.app, "Sports")
        self.assertFalse(await tv.viewer_took_over())
        roku.tell(Event("mute", False))
        self.assertTrue(await tv.viewer_took_over())
        self.assertEqual(whats_on.program.app, "Sports")

    async def test_losing_a_source_forgets_what_it_said_and_doesnt_stop_the_speaker(self):
        speaker, box = FakeTV(), FakeTV(Abilities(knows_program=PUSH), name="the box")
        speaker.close = AsyncMock()
        box.probe = AsyncMock(side_effect=RuntimeError("bad firmware"))
        box.run = AsyncMock(side_effect=RuntimeError("lost connection"))
        tv, whats_on = TV([speaker, box]), WhatsOn([speaker, box])
        with self.assertLogs("muter", level="WARNING"):
            await tv.probe()
            box.tell(Event("program", Program(app="Sports")))
            self.assertEqual(whats_on.program.app, "Sports")
            task = asyncio.create_task(tv.run())
            try:
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                self.assertEqual(whats_on.program, Program())
                speaker.close.assert_not_called()
                await tv.hide(True)
                await tv.hide(False)
                self.assertEqual(speaker.did, ["mute", "unmute"])
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        speaker.close.assert_awaited_once()
