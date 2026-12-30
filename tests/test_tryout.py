"""Exercise the try command's test break with a pretend TV."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

from tests.pretend import PretendAudioInput, PretendTV
import tryout


class TryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tv = PretendTV()
        self.tv.run = asyncio.Event().wait
        self.tv.probe = AsyncMock()
        self.tv.notes = []
        self.tv.left = []
        self.tv.change, self.tv.close = AsyncMock(), AsyncMock()
        self.tv.matches_input = AsyncMock(return_value=True)
        self.tv.input_device = None

    async def test_invalid_duration_or_pending_recovery_skips_the_probe(self):
        for duration in (0, -1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                await tryout.try_break(self.tv, duration)
        self.tv.left = [Mock()]
        with self.assertRaisesRegex(OSError, "restored"):
            await tryout.try_break(self.tv, 15)
        self.tv.probe.assert_not_awaited()

    async def test_no_sound_target_skips_the_break(self):
        self.tv.sounds, self.tv.sound = [Mock()], None
        with self.assertRaisesRegex(OSError, "No configured device"):
            await tryout.try_break(self.tv, 15)
        self.tv.close.assert_awaited_once()
        self.tv.change.assert_not_awaited()

    async def test_no_initial_sound_never_mutes(self):
        with patch("tryout.Ear") as ear, patch("tryout.asyncio.sleep", AsyncMock()), patch("tryout.time") as clock:
            clock.monotonic.return_value = 4
            for levels in ([], [(0, -25)], [(3, -100)], [(2, -25), (3, None)]):
                ear.return_value.levels = levels
                with self.assertRaisesRegex(OSError, "No sound came"):
                    await tryout.try_break(self.tv, 15, PretendAudioInput([]))
        self.tv.change.assert_not_awaited()

    async def test_lost_audio_fails_after_restoring_sound(self):
        with patch("tryout.Ear") as ear, patch("tryout.asyncio.sleep", AsyncMock()), patch("tryout.time") as clock:
            clock.monotonic.side_effect = [4, 5, 20]
            ear.return_value.levels = [(3, -25), (7, -25)]
            with self.assertRaisesRegex(OSError, "stopped hearing"):
                await tryout.try_break(self.tv, 15, PretendAudioInput([]))
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])

    async def test_pretend_break_checks_before_listening_and_again_before_muting(self):
        self.tv.input_device = Mock(only_input="cable")
        self.tv.matches_input = AsyncMock(side_effect=[False, True, False])
        with patch("tryout.Ear") as ear, patch("tryout.asyncio.sleep", AsyncMock()):
            with self.assertRaisesRegex(OSError, "Select cable"):
                await tryout.try_break(self.tv, 15, Mock())
            ear.assert_not_called()
            self.tv.close.assert_awaited_once()
            with self.assertRaisesRegex(OSError, "Skipping"):
                await tryout.try_break(self.tv, 15, Mock())
            ear.return_value.stopped.set.assert_called_once()
        self.tv.change.assert_not_awaited()

    async def test_pretend_break_restores_early_on_input_change(self):
        self.tv.input_device = Mock(only_input="cable")
        self.tv.matches_input = AsyncMock(side_effect=[True, False])
        with patch("tryout.asyncio.sleep", AsyncMock()) as sleep:
            with self.assertRaisesRegex(OSError, "Ending"):
                await tryout.try_break(self.tv, 15)
        sleep.assert_awaited_once_with(2)
        self.assertEqual(self.tv.change.await_args_list, [call(True), call(False)])

    async def test_a_restore_failure_takes_priority_over_an_input_change(self):
        self.tv.input_device = Mock(only_input="cable")
        self.tv.matches_input = AsyncMock(side_effect=[True, False])
        self.tv.restore = AsyncMock(return_value=False)
        with patch("tryout.asyncio.sleep", AsyncMock()), self.assertRaisesRegex(OSError, "Use the remote"):
            await tryout.try_break(self.tv, 15)

    async def test_a_try_says_whether_muter_still_hears_the_show(self):
        audio_input = PretendAudioInput([])
        # Mute takes effect at 5 seconds. Audio before 8 seconds may have been buffered, so it doesn't count.
        def result(*during):
            levels = [(5, -20), (7, -30), *enumerate(during, 8)]
            return tryout.still_heard(audio_input, levels, 5, 12)

        self.assertIn("still heard", result(-31, -100, -29, -32))
        for during in ((), (-25, -100, -100, -100), (-25, -30, -25, None)):
            with self.assertRaisesRegex(OSError, "stopped hearing"):
                result(*during)
        for during in ((-100, -100, -25, -100), (-25, None, -25, -25)):
            with self.assertRaisesRegex(OSError, "intermittent"):
                result(*during)

    async def test_a_mistyped_code_doesnt_keep_other_devices_from_pairing(self):
        class PairingError(Exception):
            """A library's own error."""
        box, tv = Mock(pair=AsyncMock(side_effect=PairingError), close=AsyncMock()), Mock(pair=AsyncMock(), close=AsyncMock())
        with patch("builtins.print") as said, self.assertRaisesRegex(OSError, "Pairing failed"):
            await tryout.pair([box, tv])
        self.assertIn("try again (PairingError)", said.call_args.args[0])
        tv.pair.assert_awaited_once()
        box.close.assert_awaited_once()
        tv.close.assert_awaited_once()

    async def test_a_connection_error_fails_pairing(self):
        box = Mock(pair=AsyncMock(side_effect=OSError("offline")), close=AsyncMock())
        with patch("builtins.print"), self.assertRaisesRegex(OSError, "Pairing failed"):
            await tryout.pair([box])
        box.close.assert_awaited_once()
