"""Tests that only one Muter runs at a time, and the thread for slow work."""
import tempfile
import threading
import unittest
from pathlib import Path

from process import Worker, only_one


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_does_things_in_turn_and_answers_each(self):
        worker, free = Worker(), threading.Event()
        first, dropped, failed, last = (worker.do(free.wait, 3), worker.do(str, 2), worker.do(int, "x"),
                                        worker.do(threading.current_thread))
        dropped.cancel()
        free.set()
        self.assertTrue(await first)
        with self.assertRaises(ValueError):
            await failed
        self.assertIsNot(await last, threading.current_thread())


class OnlyOneTests(unittest.TestCase):
    def test_lock_failure_does_not_allow_a_second_controller(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(OSError), only_one(Path(root) / "missing"):
                self.fail("entered without a lock")

    def test_a_second_muter_wont_start_on_the_same_settings(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with only_one(folder):
            with self.assertRaisesRegex(OSError, "already running"):
                with only_one(folder):
                    self.fail("both ran")
            with only_one(Path(self.enterContext(tempfile.TemporaryDirectory()))):
                pass  # another settings folder is separate
        with only_one(folder):
            pass
