"""The ways Muter can hear the TV, for [audio_input] in the settings. Each is an AudioInput (parts.py)."""
import logging
import math
import os
import select
import subprocess
import tempfile
import time

from parts import AudioInput

SECOND = 48000 * 2 * 2  # bytes in a second of 48 kHz, 16-bit stereo
STALL = 2     # seconds without data that mean the sound stopped
RETRY = 3     # seconds before restarting the capture process
REPEAT = 3600  # seconds before logging the same problem again
SILENT = -60  # dB. A second quieter than this counts as silence
QUIET = 10    # seconds of silence before treating the source as stopped

log = logging.getLogger("muter")


def decibels(samples):
    """The average level in dB. 0 is the loudest possible, and -100 is silence."""
    rms = math.sqrt(sum(int(s) * int(s) for s in samples) / len(samples))
    return max(-100, 20 * math.log10(rms / 32768)) if rms else -100


def audible(samples):
    """Whether this is real sound, not the silence a speaker sends to stay connected."""
    import numpy as np
    return float(np.mean((np.asarray(samples) / 32768) ** 2)) >= 10 ** (SILENT / 10)


class PCM(AudioInput):
    """A source of raw 48 kHz, 16-bit stereo sound. It works out when the sound stops and starts."""

    def chunks(self):
        """Yields (one second of bytes, ""), or (None, reason) when the sound pauses or the source disconnects."""
        raise NotImplementedError

    def clean(self, samples):
        """Returns one second of samples, a numpy array, with any flaws of the source removed."""
        return samples

    def stopped(self):
        """Called after QUIET seconds of silence or when chunks() reports a pause or disconnect."""

    def explain(self, problem):
        """Explain an audio input error. Return "" to suppress the message."""
        return problem

    def seconds(self):
        """Some inputs keep sending silent samples. Treat QUIET consecutive silent seconds as a pause."""
        import numpy as np
        quiet, stopped, said, when = 0, True, None, 0.0
        for chunk, problem in self.chunks():
            if chunk is None:
                problem = problem and self.explain(problem)
                if problem and (problem != said or time.monotonic() - when > REPEAT):
                    log.warning("Can't hear %s: %s", self.name, problem)
                    said, when = problem, time.monotonic()
                if not stopped:
                    stopped = True
                    self.stopped()
                    yield None
                continue
            samples = self.clean(np.frombuffer(chunk, np.int16))
            loud = audible(samples)
            quiet = 0 if loud else quiet + 1
            if loud or not stopped and quiet < QUIET:
                stopped = False
                yield samples
            elif not stopped:
                stopped = True
                self.stopped()
                yield None


class Command(PCM):
    """Read raw audio from a capture process such as arecord. Restart it when it exits."""

    def command(self):
        """The capture command and its arguments. It must write 48 kHz, 16-bit stereo samples to standard output."""
        raise NotImplementedError

    def chunks(self):
        """Yield PCM chunks or (None, reason) when audio stalls or the capture process exits."""
        while True:
            try:
                command = self.command()
            except OSError as error:
                yield None, str(error)
                time.sleep(RETRY)
                continue
            said = tempfile.TemporaryFile()  # a full stderr pipe would block the capture process
            try:
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                           stderr=said)
            except OSError as error:
                said.close()
                yield None, f"{error.filename or command[0]}: {error.strerror}"
                time.sleep(RETRY)
                continue
            part, new = b"", True
            try:
                while True:
                    if not select.select([process.stdout], [], [], STALL)[0]:
                        part = part[len(part) // 4 * 4:]  # drop all but a split sample, so left and right stay in step
                        yield None, ""
                        continue
                    if not (data := os.read(process.stdout.fileno(), SECOND - len(part))):
                        break
                    part += data
                    if len(part) == SECOND:
                        if new:  # count the first full second from each new capture process
                            self.connections, new = self.connections + 1, False
                        yield part, ""
                        part = b""
                said.seek(0)
                problem = said.read()[-500:].decode(errors="replace").strip()
            finally:
                process.kill()
                process.wait()
                process.stdout.close()
                said.close()
            yield None, problem or f"{command[0]} ended"
            time.sleep(RETRY)


__all__ = ["Command", "PCM", "SECOND", "STALL", "audible", "decibels"]
