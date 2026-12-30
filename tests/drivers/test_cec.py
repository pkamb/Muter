"""Tests for HDMI-CEC."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tests.pretend import make
import settings
from parts import MUTE, Uncertain
from tv import TV
from sound import Wanted


def packet(hex_bytes):
    """The two -r lines that cec-ctl prints for a request, including the message it sent."""
    raw = "".join(" 0x" + b for b in hex_bytes.split())
    return ("Transmit from Playback Device 1 to TV (4 to 0):\n\tRaw: 0x40 0x8f (@ )\n"
            "    Received from TV (0):\n    REPORT_POWER_STATUS (0x90):\n"
            f"\tRaw:{raw} (   )\n\tSequence: 1 Tx Timestamp: 42\n")


def responses(source):
    return {"adapter": "Logical Addresses : 1\nPhysical Address : 4.0.0.0\n",
            "--give-device-power-status": packet("04 90 00"), "--request-active-source": packet(source)}


class CECTests(unittest.IsolatedAsyncioTestCase):
    def make(self, settings=None, answers=()):
        tv = make("cec", {"to": 0, **(settings or {})})
        replies = dict(answers)
        tv.ran = []

        async def run_ctl(*arguments, timeout=5):
            if not arguments:
                return replies.get("adapter", "Available Logical Addresses: 1\nLogical Addresses: 0")
            tv.ran.append(" ".join(arguments))
            return next((reply for key, reply in replies.items() if key in arguments), "Sequence: 1 Tx Timestamp: 42")
        tv.run_ctl = run_ctl
        return tv

    async def test_cable_box_guard_checks_tv_even_when_the_receiver_owns_sound(self):
        tv = self.make({"to": 5}, responses("3f 82 10 00"))
        tv.only_input = "hdmi1"
        self.assertTrue(await TV(tv).matches_input())
        self.assertEqual(tv.ran, ["-s --to 0 --give-device-power-status -r",
                                  "-s --to 15 --request-active-source -r"])
        self.assertFalse(tv.abilities.screen.get("reads"))  # it can't switch back to every source

    async def test_receiver_paths_dont_match_other_devices_on_the_same_tv_input(self):
        for wanted, matches in (("hdmi2", False), ("2.3.0.0", True), ("cable", True), ("2.1.0.0", False)):
            tv = self.make({"inputs": {"cable": "2.3.0.0"}}, responses("8f 82 23 00"))
            tv.only_input = wanted
            self.assertEqual(await TV(tv).matches_input(), matches, wanted)

    async def test_standby_transitions_and_unknown_power_never_query_the_box(self):
        for power in (packet("04 90 01"), packet("0f 90 02"), packet("04 90 03"), packet("54 90 00"),
                      packet("04 90 ff"), "Rx, Timed Out", "Feature Abort", "pwr-state: on"):
            tv = self.make(answers={**responses("4f 82 10 00"), "--give-device-power-status": power})
            tv.only_input = "hdmi1"
            self.assertFalse(await TV(tv).matches_input(), power)
            self.assertEqual(len(tv.ran), 1)

    async def test_no_stale_or_malformed_active_source_can_qualify(self):
        for reply in (packet("4f 86 10 00"), packet("4f 82 10"), packet("4f 82 ff ff"),
                      packet("4f 82 10 03"), packet("40 82 10 00"), packet("4f 82 40 00"),
                      packet("0f 82 10 00"), packet("4f 82 00 00"), packet("ff 82 10 00"),
                      packet("4f 82 10 00") + packet("8f 82 20 00"), "Rx, Timed Out",
                      "Transmit from TV:\n\tRaw: 0x4f 0x82 0x10 0x00 (    )\n"):
            tv = self.make(answers={**responses("4f 82 10 00"), "--request-active-source": reply})
            tv.only_input = "hdmi1"
            unit = TV(tv)
            self.assertFalse(await unit.matches_input())
            self.assertEqual(unit.current_input, "", reply)

    async def test_tv_internal_source_is_ambiguous(self):
        tv = self.make(answers=responses("0f 82 00 00"))
        tv.only_input = "internal"
        self.assertTrue(await TV(tv).matches_input())
        tv = self.make(answers=responses("0f 82 00 00"))
        tv.only_input = "antenna"
        self.assertFalse(await TV(tv).matches_input())

    async def test_antenna_requires_the_tv_itself_to_report_displaying_a_tuner(self):
        for data, matches in (("04 07 00 00 00 00 00 00 00 00", True), ("04 07 82 00 00 00 00", True),
                              ("04 07 81 00 00 00 00 00 00 00", False), ("04 07 00", False),
                              ("04 07 00 00 00 00 00", False), ("34 07 02 00 00 00 00", False)):
            tv = self.make(answers={**responses("0f 82 00 00"), "--give-tuner-device-status": packet(data)})
            tv.only_input = "antenna"
            self.assertEqual(await TV(tv).matches_input(), matches, data)
            self.assertEqual(tv.ran[-1], "-s --to 0 --give-tuner-device-status status-req=3 -r")
            self.assertEqual(len(tv.ran), 2)

    async def test_cec_can_guard_a_separate_mute_driver_without_sending_it_audio_queries(self):
        config = settings.Settings(devices=[{"kind": "cec", "to": 0, "jobs": ["program"], "only_input": "hdmi1"},
                                            {"kind": "sony", "jobs": ["sound"], "host": "localhost"}])
        unit = config.tv()
        cec = unit.input_device
        adapter = self.make(answers=responses("4f 82 10 00"))
        cec.run_ctl = adapter.run_ctl
        await cec.probe()
        self.assertEqual(adapter.ran, [])
        self.assertTrue(await unit.matches_input())
        self.assertEqual(unit.sound[0].kind, "sony")

    async def test_registers_then_presses_mute(self):
        tv = self.make(answers={"--playback": "Physical Address           : 2.0.0.0\n"})
        await tv.toggle_mute()
        self.assertEqual(tv.ran, ["--playback --osd-name Muter", "-s --to 0 --user-control-pressed ui-cmd=mute",
                                  "-s --to 0 --user-control-released"])
        self.assertEqual(tv.address, "2.0.0.0")

    async def test_no_tv_says_so(self):
        tv = self.make(answers={"--playback": "Physical Address           : f.f.f.f\n"})
        with self.assertRaisesRegex(OSError, "CEC setting"):
            await tv.toggle_mute()

    async def test_reuses_the_adapter_without_replacing_its_logical_address(self):
        tv = self.make({"to": 0}, {"adapter": "  Physical Address : A.0.0.0\n    Logical Addresses : 1 (foo)\n"})
        await tv.probe()
        self.assertEqual(tv.address, "a.0.0.0")
        self.assertNotIn("--playback --osd-name Muter", tv.ran)

    async def test_cancelled_and_timed_out_checks_reap_cec_ctl(self):
        for error, expected in ((asyncio.CancelledError, asyncio.CancelledError), (asyncio.TimeoutError, Uncertain)):
            tv = make("cec", {"to": 0})
            child = Mock(communicate=AsyncMock(side_effect=[error, (b"", None)]))
            with patch("drivers.links.shutil.which", return_value="cec-ctl"), \
                    patch("drivers.links.asyncio.create_subprocess_exec", AsyncMock(return_value=child)):
                with self.assertRaises(expected):
                    await tv.run_ctl("-s")
            child.kill.assert_called_once()
            self.assertEqual(child.communicate.await_count, 2)

    async def test_failed_release_cannot_toggle_mute_again(self):
        tv = self.make(answers={"--playback": "Physical Address : 1.0.0.0",
                                "--user-control-released": "Tx, Not Acknowledged (4), Max Retries"})
        unit = TV(tv)
        with self.assertLogs("muter", "WARNING"):
            await unit.hide(True)
            await unit.hide(True)
            self.assertEqual(sum("--user-control-pressed" in cmd for cmd in tv.ran), 1)
            self.assertEqual(sum("--user-control-released" in cmd for cmd in tv.ran), 2)
            await unit.hide(False)
        self.assertEqual(sum("--user-control-pressed" in cmd for cmd in tv.ran), 2)

    async def test_an_unanswered_key_is_an_error(self):
        tv = self.make(answers={"--playback": "Physical Address : 1.0.0.0", "--user-control-pressed":
                                "Tx, Not Acknowledged (4), Max Retries"})
        with self.assertRaisesRegex(OSError, "didn't take"):
            await tv.toggle_mute()

    async def test_echo_without_a_transmission_result_must_not_trigger_a_second_blind_press(self):
        tv = self.make(answers={"--playback": "Physical Address : 1.0.0.0",
                                "--user-control-pressed": "Transmit from Playback Device 1 to TV (4 to 0):\n"
                                                          "USER_CONTROL_PRESSED (0x44): ui-cmd: mute (0x43)\n"})
        unit = TV(tv)
        with self.assertRaises(Uncertain):
            await unit.hide(True)
        await unit.hide(True)
        await unit.hide(False)
        self.assertEqual(sum("--user-control-pressed" in cmd for cmd in tv.ran), 1)

    async def test_cec_unknown_volume_still_reports_mute(self):
        tv = self.make({"to": 5}, {"--playback": "Physical Address : 1.0.0.0",
                                   "--give-audio-status": "aud-mute-status: on\naud-vol-status: 0x7f\n"})
        self.assertTrue(await tv.get_mute())
        with self.assertRaises(OSError):
            await tv.get_volume()

    async def test_reads_a_soundbars_volume(self):
        tv = self.make({"to": 5}, {"--playback": "Physical Address : 1.0.0.0", "--give-audio-status": (
            "Received from Audio System (5): REPORT_AUDIO_STATUS (0x7a):\n\t\taud-mute-status: on (0x01)\n"
            "\t\taud-vol-status: 0x14\n")})
        self.assertEqual(tv.abilities.sound.reads_mute, "poll")
        self.assertTrue(await tv.get_mute())
        self.assertEqual(await tv.get_volume(), 20)
        self.assertIn("-s --to 5 --give-audio-status", tv.ran)

    async def test_missing_feedback_never_changes_target_or_presses_a_key(self):
        for target in (None, "auto", 4):
            with self.assertRaisesRegex(ValueError, "to = 0"):
                make("cec", {"to": target})
        tv = self.make({"to": 5}, responses("4f 82 10 00"))
        unit = TV(tv)
        await unit.probe()
        self.assertEqual((tv.to, unit.sound[1]), (5, "toggle"))
        with self.assertRaises(OSError):
            await unit.hide(True)
        self.assertTrue(all("--to 5 --give-audio-status" in command for command in tv.ran))

    async def test_discrete_keys_where_asked(self):
        tv = self.make({"discrete": True}, {"--playback": "Physical Address : 1.0.0.0"})
        self.assertEqual(TV(tv, Wanted(sound=MUTE)).sound[1], "set")
        await tv.set_mute(False)
        self.assertIn("ui-cmd=restore-volume-function", tv.ran[1])

    async def test_probing_an_active_tv_sends_no_keys(self):
        tv = self.make({"to": 0}, responses("4f 82 10 00"))
        await tv.probe()
        self.assertEqual(tv.ran, [])

    async def test_shows_its_own_input(self):
        tv = self.make(answers={"--playback": "Physical Address : 3.0.0.0"})
        await tv.set_input("muter")
        self.assertEqual(tv.ran[1:], ["-s --to 15 --active-source phys-addr=3.0.0.0"])
