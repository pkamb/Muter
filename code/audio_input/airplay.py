"""Use AirPlay when the sender can play through two outputs at once. The Raspberry Pi listens without playing it aloud.
Pairing the apple-tv driver is optional and separate from this audio input.

  1. Set kind = "airplay" under [audio_input]. For a different speaker name, put name at the top
     of settings.toml, above the first section. Each speaker needs a unique name.
  2. Run code/setup-airplay.sh on the Raspberry Pi. It builds Shairport Sync and enables muter-airplay at boot.
     It replaces the standard Shairport Sync service and backs up existing settings in
     /etc/shairport-sync.conf.before-muter. Log out and back in for access to the speaker's pipes.
  3. On Apple TV, hold the TV button, open audio outputs, and choose both your speakers and Muter.
     Play a program and run ./muter listen. You may need to select Muter again after sleep.

A TV that receives AirPlay may be unable to send it. If Muter doesn't appear in the sender's list, check
systemctl status avahi-daemon nqptp muter-airplay. To stop advertising, stop Muter and run
code/disable-speaker.sh airplay.
"""
import base64
import logging
import math
import os
import re
import select
import stat
import time

from parts import Program
from audio_input import PCM, RETRY, SECOND, STALL, audible

PIPE = "/run/muter-airplay/audio"
# What the sender says besides the sound, such as pauses, if Shairport Sync passes it on. Only one process can read
# this pipe, or the one with the sound.
METADATA = "/run/muter-airplay/metadata"
# Each item there has two 4-letter codes in hex, and maybe a value in base64.
ITEM = re.compile(rb'<item><type>([0-9a-f]+)</type><code>([0-9a-f]+)</code><length>(\d+)</length>'
                  rb'(?:\s*<data encoding="base64">\s*([A-Za-z0-9+/=\s]*)</data>)?\s*</item>')
# An app that starts a new stream ends the last one first, often with a pause just before, all within a tenth of a
# second. A viewer's pause doesn't end the stream. So wait this many seconds after either one to see which it was.
SETTLE = 0.3
MISSED = 3  # seconds of sound during a pause that mean the message about resuming was lost
MAX_PENDING = 128 * 1024  # bytes of unfinished metadata to keep. Cover art is turned off

log = logging.getLogger("muter")


class AirPlay(PCM):
    name, kind = "AirPlay", "airplay"
    about = "as an AirPlay speaker, from Apple TV or another AirPlay sender"
    status, tested = "tested", "Apple TV, 2026"
    speaker = True

    @property
    def hint(self):
        return f"Choose both your usual speakers and {self.muter_name}."

    @classmethod
    def setup(cls, asker, settings):
        asker.note("For AirPlay, run code/setup-airplay.sh if needed. It replaces the standard Shairport Sync service. "
                   "Log out and back in after installing.")
        return settings

    def __init__(self):
        self.playing = {}
        self.paused = self.following = False
        self.ended = -math.inf  # when the last stream ended, unless something has happened since

    def clear(self):
        self.playing.clear()
        self.program = Program()
        self.paused = self.following = False

    def update(self, items):
        """Handles the sender's messages before the next sound is read. A pause or a new stream discards a partial
        second."""
        boundary = changed = False
        for kind, code, value in items:
            if kind == "core" and code in ("minm", "asar", "asgn"):
                self.playing[code] = value.decode(errors="replace")
                changed = True
            elif kind != "ssnc":
                continue
            elif code == "conn":
                self.connections += 1
                self.following = True
            elif code in ("pend", "disc", "aend"):
                self.clear()
                self.ended = time.monotonic() if code == "pend" else -math.inf
                boundary = True
            elif code == "paus":
                self.paused = self.following = boundary = True
            elif code in ("pres", "prsm", "pbeg"):
                boundary |= self.paused
                self.paused = False
                if code == "pbeg" and time.monotonic() - self.ended < SETTLE:
                    self.streams += 1
                    self.ended, boundary = -math.inf, True
        if changed:
            genre = self.playing.get("asgn")
            self.program = Program(title=self.playing.get("minm", ""), channel=self.playing.get("asar", ""),
                                   more={"genre": genre} if genre else {})
        return boundary

    def chunks(self):
        """Waits for the receiver to start or restart. The pipes are open only while Muter listens."""
        while True:
            problem = ""
            try:
                with fifo(PIPE) as audio:
                    yield from self.read_audio(audio)
            except OSError as error:
                problem = f"{error}. Check systemctl status muter-airplay or run code/setup-airplay.sh"
            self.clear()
            yield None, problem
            if problem:
                time.sleep(RETRY)

    def read_audio(self, audio):
        """Reads the sound, and the metadata if there is any. Metadata alone doesn't count as a live stream."""
        import numpy as np
        news = None
        part = buffer = b""
        missed, check = 0, 0
        until, due = time.monotonic() + STALL, math.inf  # when the sound counts as stopped, and when to report it
        resumed = True
        try:
            while True:
                now = time.monotonic()
                if now >= check:
                    check = now + RETRY
                    if not os.path.samestat(os.fstat(audio.fileno()), os.stat(PIPE)):
                        return  # Shairport Sync replaced the pipe
                    if news is None:
                        try:
                            news = fifo(METADATA)
                        except OSError:
                            pass  # the sound works without metadata

                ready = select.select([audio, news] if news else [audio], [], [],
                                      max(0, min(until, due) - now))[0]
                boundary, streams = False, self.streams
                if news in ready:
                    if data := news.read(65536):
                        items, buffer = parse(buffer + data)
                        boundary = self.update(items)
                    else:
                        news.close()
                        news, buffer = None, b""
                        self.clear()
                if boundary or time.monotonic() >= until:
                    # Drop the sound from before the pause, but keep a split sample, so left and right stay in step.
                    part = part[len(part) // 4 * 4:]
                    until = time.monotonic() + STALL
                    missed, resumed = 0, True
                    settled = not boundary or self.streams != streams
                    due = min(due, time.monotonic() + (0 if settled else SETTLE))
                if time.monotonic() >= due:
                    due = math.inf
                    yield None, ""
                if audio not in ready:
                    continue
                if not (chunk := audio.read(SECOND - len(part))):
                    return
                until = time.monotonic() + STALL
                part += chunk
                if len(part) < SECOND:
                    continue
                data, part = part, b""
                if self.paused:
                    missed = missed + 1 if audible(np.frombuffer(data, np.int16)) else 0
                    if missed <= MISSED:
                        continue
                    self.paused = False
                    log.info("Sound kept coming while paused, so it's playing")
                if resumed and not self.following:
                    self.connections += 1  # without metadata, a pause and a reconnection look the same
                resumed, missed = False, 0
                yield data, ""
        finally:
            if news:
                news.close()


def fifo(path):
    """Opens a pipe without waiting for its writer, so one pipe can't hold up the other."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    if not stat.S_ISFIFO(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"{path} is not a named pipe")
    return os.fdopen(fd, "rb", buffering=0)


def parse(buffer):
    """The complete items in `buffer`, as (type, code, value), and what's left over."""
    found, end = [], 0
    for match in ITEM.finditer(buffer):
        end = match.end()
        try:
            kind, code = (bytes.fromhex(match[n].decode()).decode("latin-1") for n in (1, 2))
            value = base64.b64decode(re.sub(rb"\s", b"", match[4])) if match[4] else b""
        except ValueError:
            continue  # skip a damaged item
        found.append((kind, code, value))
    # An item that never ends must not make the buffer grow forever.
    return found, buffer[max(end, len(buffer) - MAX_PENDING):]
