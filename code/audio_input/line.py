"""Feed a USB audio input from a TV, receiver, cable box, or HDMI audio extractor.
The audio must stay live through mute. If the box keeps playing when you switch away, set
only_input on the device that selects the source or turn detection off before switching.

  1. Use an adapter with an optical or stereo line input. A microphone jack can overload.
     Never connect speaker terminals to a line input.
  2. For digital audio, select stereo PCM. Dolby and DTS bitstreams won't work. Check the effect on
     surround sound. An optical splitter can share a feed with a soundbar.
  3. Run sudo apt install alsa-utils and then arecord -l. Set kind = "line" under [audio_input].
     For "card 2: USB [Adapter], device 1: Digital" use card = "USB:1". Device 0 is just card = "USB".
  4. Play steady speech and run ./muter listen. If an analog feed often says "too loud", open
     alsamixer. Select the card with F6 and capture levels with F4. Choose line in, disable automatic
     gain, and reduce the level. Save with sudo alsactl store.

For an HDMI-only box, put an HDCP-compliant extractor between the box and TV or receiver. Check support for your
video format and HDMI-CEC. Use independent power so stopping the Raspberry Pi doesn't cut the picture.
"""
import os
import re
import subprocess
from collections import deque
from pathlib import Path

from audio_input import Command

STEP = 1200      # samples in 25 ms, the step the detector uses to find silences
STEADY = 8       # steps (0.2 seconds) at a steady low level to count as possible input hiss
WITHIN = 2       # dB. Levels this close count as the same
LOUDEST = -55    # dB. Anything louder isn't hiss
MARGIN = 1.5     # dB above the hiss that still counts as only hiss
REMEMBER = 1800  # seconds to remember the quietest hiss
HUSHED = -90     # dB to turn hiss down to: below DEEP in detectors/default/silences.py, but above ZERO
DIGITAL = -96    # dBFS. Treat levels this low after startup as evidence of a digital feed
SETTLE = 2       # seconds after sound starts to ignore, since even an analog card can send pure zeros then
CARDS = Path("/proc/asound")
ROOM = re.compile(r"cam\b|camera|\bmic\b|microphone|headset", re.I)  # names of cards that hear the room, not the TV


class Hush:
    """Turns hiss back into silence. Muter hears most breaks start by the digital silence between ads, but an analog
    cable and a sound card add a steady hiss. This learns the level of the hiss from the silences, and turns it down
    to HUSHED. A show's quietest moments can be quieter than the hiss, and then they sound like silence too. `hiss`
    tells the detector to allow for that."""

    def __init__(self):
        self.heard = deque()  # (second, level, offset) of each steady quiet stretch
        self.second, self.last = 0, None
        self.level, self.offset = None, 0  # for the hiss. Cheap cards also add a constant to every sample
        self.hiss = True  # assume an analog noise floor until the input settles

    def clean(self, samples):
        import numpy as np
        self.second += 1
        sound = samples.reshape(-1, 2).astype(np.float32)
        steps = sound.reshape(-1, STEP, 2)
        # Subtract each step's average so a constant offset can't mask silence. Estimate the
        # offset during silence because program audio varies too much.
        averages = steps.mean(axis=1)
        levels = 10 * np.log10(((steps - averages[:, None]) ** 2).mean(axis=(1, 2)) / 32768 ** 2 + 1e-12)
        now = np.column_stack([levels, averages])
        joined = now if self.last is None else np.concatenate([self.last, now])
        self.last = now[1 - STEADY:]
        runs = np.lib.stride_tricks.sliding_window_view(joined, STEADY, axis=0)  # run, (level, averages), step
        lowest, highest = runs[:, 0].min(axis=1), runs[:, 0].max(axis=1)
        steady = runs[(highest - lowest <= WITHIN) & (highest < LOUDEST)
                      & ((lowest >= DIGITAL) | (self.second > SETTLE))].mean(axis=2)
        if len(steady):
            level, *offset = min(steady.tolist())
            self.heard.append((self.second, level, offset))
            if level < DIGITAL:
                self.hiss = False
        while self.heard and self.heard[0][0] < self.second - REMEMBER:
            self.heard.popleft()
        if self.heard:
            _, self.level, self.offset = min(self.heard, key=lambda stretch: stretch[1])
        sound -= np.array(self.offset, np.float32)
        if self.hiss and self.level is not None:
            quiet = levels <= self.level + MARGIN
            steps[quiet] *= 10 ** (np.minimum(HUSHED - levels[quiet], 0) / 20)[:, None, None]
        return np.clip(np.rint(sound), -32768, 32767).astype(np.int16).reshape(-1)

    def forget(self):
        """Forgets the hiss, which can change when the TV is turned off and on."""
        self.heard.clear()
        self.second, self.last, self.level = 0, None, None


def cards():
    """Every audio input, as (setting, description), except those named as microphones or webcams. One card can have
    separate analog and digital inputs."""
    try:
        said = subprocess.run(["arecord", "-l"], capture_output=True, text=True, errors="replace", timeout=5,
                              env={**os.environ, "LC_ALL": "C"}).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = re.findall(r"^card \d+: (\S+) \[(.*?)\], device (\d+): (.*)$", said, re.M)
    return [(name if number == "0" else f"{name}:{number}", f"{about} — {port} ({name}:{number})")
            for name, about, number, port in found if not ROOM.search(f"{name} {about} {port}")]


def channels(card):
    """How many channels a card can record, or None if it doesn't say. A cheap card with only a microphone input has
    one."""
    try:
        name, _, number = card.partition(":")
        said = (CARDS / name / f"stream{number or '0'}").read_text()
    except OSError:
        return None
    counts = re.findall(r"Channels: (\d+)", said.partition("Capture:")[2].partition("Playback:")[0])
    return max(map(int, counts), default=None)


class Line(Command):
    name, kind = "the audio cable", "line"
    about = "through optical or stereo cable from a TV, receiver, box, or HDMI extractor into USB"

    @classmethod
    def setup(cls, asker, settings):
        asker.note("Use stereo PCM for digital audio. The cable must carry the show during mute. See ./muter list line.")
        found = cards()
        if not found:
            raise ValueError("No suitable wired input found. Check alsa-utils and the USB audio adapter, then run setup.")
        index = asker.choose("Which input is the TV audio cable plugged into?", [about for _, about in found])
        name, about = found[index]
        if channels(name) == 1:
            asker.note(f"{about} hears one channel, not stereo, which makes it harder to tell ads from old shows: a sound "
                       "card with a line input is better")
        return {**settings, "card": name}

    def __init__(self, card=""):
        if not card:
            raise ValueError("Set card under [audio_input] to the TV's wired input from arecord -l, or run setup.")
        if not re.fullmatch(r"[A-Za-z0-9_-]+(?::[0-9]+)?", str(card)):
            raise ValueError("Use the recording input from setup, such as USB or USB:1")
        self.card = str(card).removesuffix(":0")
        self.hush, self.hiss = Hush(), True
        self.stereo = channels(self.card) != 1
        self.hint = "" if self.stereo else (f"{card} hears one channel, not stereo, which makes it harder to tell ads "
                                            "from old shows. A sound card with a line input hears both.")

    def command(self):
        if self.card not in dict(cards()):
            raise OSError(f"Can't find wired input {self.card}. Check the USB adapter and arecord -l (alsa-utils).")
        self.stereo = channels(self.card) != 1
        card, _, number = self.card.partition(":")
        source = f"plughw:CARD={card}" + (f",DEV={number}" if number else "")
        return ["arecord", "-q", "-D", source, "-t", "raw", "-f", "S16_LE", "-r", "48000", "-c", "2"]

    def explain(self, problem):
        if problem.startswith("arecord: No such file"):
            return "it needs arecord: sudo apt install alsa-utils"
        if "Device or resource busy" in problem:
            return "another program is using the sound card"
        if "No such" in problem or "cannot find card" in problem:
            found = ", ".join(name for name, _ in cards())
            return (f"there's no sound card called {self.card}. " if self.card else "") + (
                f"Sound cards that can record: {found}" if found else "No sound card that can record is plugged in")
        return problem

    def clean(self, samples):
        samples = self.hush.clean(samples)
        self.hiss = self.hush.hiss
        return samples

    def stopped(self):
        self.hush.forget()


__all__ = ["Hush", "Line", "cards", "channels"]
