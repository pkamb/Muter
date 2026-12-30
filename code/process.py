"""One process lock per settings folder, shutdown signal handling, and a worker thread for blocking calls."""
import asyncio
import fcntl
import logging
import queue
import signal
import threading
from contextlib import contextmanager

log = logging.getLogger("muter")


@contextmanager
def only_one(folder):
    """Prevent two Muter processes from sharing a settings folder. The system releases the lock
    when the process exits, even if the lock file remains."""
    with open(folder / "muter.lock", "w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise OSError(f"Muter is already running with the settings in {folder}. Stop it first: "
                          "systemctl --user stop muter, or Ctrl-C where it runs") from None
        yield


def stop_gently():
    """The first Ctrl-C, or other request to stop, cancels the current task. Later ones wait while it puts the TV
    back."""
    loop, task, asked = asyncio.get_running_loop(), asyncio.current_task(), []

    def stop():
        if asked:
            log.info("Already stopping. Putting the TV back first")
        else:
            asked.append(True)
            task.cancel()

    for signal_ in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):  # SIGHUP: an SSH connection closed
        loop.add_signal_handler(signal_, stop)


class Worker:
    """A thread for slow work, such as waiting for the next second of sound, so the event loop never waits. It does
    one thing at a time. It's a daemon thread, so a stuck device can't keep Muter from stopping."""

    def __init__(self):
        self.loop, self.jobs = asyncio.get_running_loop(), queue.SimpleQueue()
        threading.Thread(target=self.work, daemon=True).start()

    def do(self, call, *args):
        """Returns a future for what the call returns or raises."""
        done = self.loop.create_future()
        self.jobs.put((done, call, args))
        return done

    def work(self):
        while True:
            done, call, args = self.jobs.get()
            try:
                answer = done.set_result, call(*args)
            except Exception as error:
                answer = done.set_exception, error
            try:
                self.loop.call_soon_threadsafe(self.settle, done, *answer)
            except RuntimeError:  # Muter has stopped
                return

    @staticmethod
    def settle(done, how, answer):
        if not done.cancelled():
            how(answer)
