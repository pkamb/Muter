"""Shows Muter's card during a break: "WE'LL BE RIGHT BACK", with how long the break has run, and "MUTER" in the corner
opposite the ad. Between breaks, a small "MUTER" badge drifts around a black screen. The Raspberry Pi must be plugged
into the TV.

For the Raspberry Pi's HDMI port:

  1. Connect it to a free input on the TV, and set muter_input under [screen] to that input's name.
  2. Add this to the end of the one line in /boot/firmware/cmdline.txt, with a space before it. For 4K on a Raspberry Pi
     4 or 5, use 3840x2160M@30D.
       video=HDMI-A-1:1920x1080M@60D consoleblank=0 vt.global_cursor_default=0
  3. Restart the Raspberry Pi, and try ./muter card, which shows the card without a break.

For an older TV's composite input, or its antenna input through an RF modulator:

  1. Connect the Raspberry Pi's composite video. On many AV cables, it comes from the headphone jack through the
     red plug.
  2. Add ,composite to the end of the dtoverlay=vc4-kms-v3d line in /boot/firmware/config.txt. Then add this to the end
     of the line in cmdline.txt:
       video=HDMI-A-1:d vc4.tv_norm=NTSC consoleblank=0 vt.global_cursor_default=0
     For an HDMI modulator, use the HDMI steps instead, with a size it takes, such as 720x480@60D.
  3. Restart the Raspberry Pi. With a modulator, tune the TV's antenna input to its channel, and set
     muter_input = "antenna". If the badge is gray and slides sideways, the TV is one channel off.

Bright, still pictures can wear an OLED or plasma unevenly. So the card is dark, its words move a little each break, and
after LONGEST seconds it gives way to the badge, which never stops moving. It draws straight to /dev/fb0, with no
desktop, at the size the Raspberry Pi sends.
"""
import logging
import random
import threading
import time
from pathlib import Path

import numpy as np

from screen import Card

SCREEN = Path("/dev/fb0")
INFO = Path("/sys/class/graphics/fb0")
# White, yellow, cyan, green, magenta, red, and blue at full strength. The usual 75% bars look washed out through an
# analog modulator.
BARS = [(255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0), (255, 0, 255), (255, 0, 0), (0, 0, 255)]
BAND = (16, 24, 64)  # dark blue, behind the words
# A small picture covers the top or bottom 30% of a corner, so the words go between those.
MIDDLE = 0.3, 0.7
SHIFT = 0.06, 0.03  # how far the words can move between breaks, vertically and sideways, as shares of the screen
# How far "MUTER" is from its corner, vertically and sideways. Even when it moves, it stays out of the outer 5%, which a
# TV may cut off.
NAME = 0.14, 0.1
LONGEST = 3 * 60  # seconds
DRIFT = 60  # seconds for the badge to cross the screen
# If ads return this soon, Muter brought the sound back by mistake, so the clock carries on. But a break never counts
# as longer than BREAK, or many mistakes during a show would look like one long break.
AGAIN, BREAK = 60, 5 * 60  # seconds

log = logging.getLogger("muter")
# A 5 by 7 font. Each letter is 7 rows from the top, with 5 bits each, the leftmost first.
FONT = {c: bytes.fromhex(h) for c, h in {
    "A": "0E11111F111111", "B": "1E11111E11111E", "C": "0E11101010110E", "D": "1C12111111121C",
    "E": "1F10101E10101F", "F": "1F10101E101010", "G": "0E11101711110F", "H": "1111111F111111",
    "I": "0E04040404040E", "J": "0702020202120C", "K": "11121418141211", "L": "1010101010101F",
    "M": "111B1515111111", "N": "11111915131111", "O": "0E11111111110E", "P": "1E11111E101010",
    "Q": "0E11111115120D", "R": "1E11111E141211", "S": "0F10100E01011E", "T": "1F040404040404",
    "U": "1111111111110E", "V": "11111111110A04", "W": "1111111515150A", "X": "11110A040A1111",
    "Y": "1111110A040404", "Z": "1F01020408101F", "0": "0E11131519110E", "1": "040C040404040E",
    "2": "0E11010204081F", "3": "1F02040201110E", "4": "02060A121F0202", "5": "1F101E0101110E",
    "6": "0608101E11110E", "7": "1F010204080808", "8": "0E11110E11110E", "9": "0E11110F01020C",
    " ": "00000000000000", ":": "000C0C000C0C00", ".": "00000000000C0C", "'": "0C040800000000",
    "-": "0000001F000000", "!": "04040404040004", "/": "00010204081000",
}.items()}


def screen_size():
    width, height = (int(n) for n in (INFO / "virtual_size").read_text().split(","))
    bits = int((INFO / "bits_per_pixel").read_text())
    stride = int((INFO / "stride").read_text())
    if bits not in (16, 32) or stride < width * (bits // 8):
        raise ValueError(f"Unsupported framebuffer: {width} x {height}, {bits} bits, stride {stride}")
    return width, height, bits, stride


def text(picture, words, middle_y, height, colour=(255, 255, 255), across=0.5):
    """Writes `words` on `picture`, at most `height` pixels tall and 80% of its width. `across` goes from 0, at the
    left edge, to 1, at the right."""
    width = picture.shape[1]
    scale = max(1, min(height // 7, int(width * 0.8) // (6 * len(words))))
    left, top = int((width - (6 * len(words) - 1) * scale) * across), middle_y - 7 * scale // 2
    for n, letter in enumerate(words.upper()):
        rows = FONT.get(letter, FONT[" "])
        for y, row in enumerate(rows):
            for x in range(5):
                if row >> (4 - x) & 1:
                    x0, y0 = left + (6 * n + x) * scale, top + y * scale
                    picture[y0:y0 + scale, x0:x0 + scale] = colour


def test_card(width, height, bars=False, ad=""):
    picture = np.zeros((height, width, 3), np.uint8)
    top, bottom = (int(height * f) for f in MIDDLE)
    if bars:
        rows, left, right = slice(None), 0, width
    else:  # the strip between the words and the clock
        rows = slice(top + (bottom - top) * 9 // 20, top + (bottom - top) * 11 // 20)
        left, right = width // 10, width * 9 // 10
    for n, colour in enumerate(BARS):
        picture[rows, left + n * (right - left) // len(BARS):left + (n + 1) * (right - left) // len(BARS)] = colour
    if bars:
        picture[top:bottom] = BAND
    text(picture, "WE'LL BE RIGHT BACK", top + (bottom - top) * 3 // 10, (bottom - top) // 4)
    down, across = NAME  # the top left, unless the ad is on that side
    if ad.startswith("top"):
        down = 1 - down
    if ad.endswith("left"):
        across = 1 - across
    colour = (200, 200, 200) if not bars else (0, 0, 0) if across < 0.5 else (255, 255, 255)
    text(picture, "MUTER", int(height * down), height // 16, colour, across)
    return picture


def badge(width, height):
    """A small "MUTER" over a strip of color bars, which shows the picture's sharpness and color between breaks."""
    picture = np.zeros((height // 8, width // 4, 3), np.uint8)
    text(picture, "MUTER", len(picture) * 3 // 8, len(picture) // 2, (200, 200, 200))
    for n, colour in enumerate(BARS):
        picture[len(picture) * 3 // 4:, n * width // 4 // len(BARS):(n + 1) * width // 4 // len(BARS)] = (
            np.array(colour) * 3 // 4)
    return picture


def pixels(picture, bits, stride):
    """Converts a picture to the screen's own pixel format, in rows of `stride` bytes."""
    height, width = picture.shape[:2]
    if bits == 32:
        own = np.full((height, width, 4), 255, np.uint8)
        own[..., 2::-1] = picture
    else:
        r, g, b = (picture[..., n].astype("<u2") for n in range(3))
        own = r >> 3 << 11 | g >> 2 << 5 | b >> 3
    rows = np.zeros((height, stride), np.uint8)
    rows[:, :width * bits // 8] = own.view(np.uint8).reshape(height, -1)
    return rows


def show(rows):
    with open(SCREEN, "r+b") as screen:
        screen.write(rows)


class RightBack(Card):
    """Draws in its own thread, so it can't delay the sound."""
    kind, name = "right-back", "the card"
    about = "\"We'll be right back\", with how long the break has run, on the Raspberry Pi's video output"
    status, tested = "tested", "on a Raspberry Pi 3B, at 480p, beside the ad"

    def __init__(self, bars=False):
        try:
            with SCREEN.open("r+b"):
                self.screen, self.bars = screen_size(), bars
        except FileNotFoundError:
            raise OSError(f"it draws on the Raspberry Pi's video output, and there's none here ({SCREEN})") from None
        self.on, self.began, self.ended, self.breaks = False, None, None, 0
        self.since, self.seen = None, 0.0  # when the card last came up, and how long it had been up before that
        self.open, self.woken = True, threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def changed(self, status):
        on, now = status.hiding, time.monotonic()
        if on and not self.on:
            if self.ended is None or now - self.ended > AGAIN or now - self.began > BREAK:
                self.began, self.seen, self.breaks = now - status.ago, 0.0, self.breaks + 1
            self.since = now
        elif self.on and not on:
            self.ended, self.seen = now, self.seen + now - self.since
        self.on = on
        self.woken.set()

    def close(self):
        """Leaves the screen black."""
        self.on, self.open = False, False
        self.woken.set()
        self.thread.join(2)

    def new_card(self):
        """A card for a new break, with its words slightly moved. Returns its pixels, the background behind the clock,
        the clock's first row, and how far sideways the words moved."""
        width, height, bits, stride = self.screen
        picture = test_card(width, height, self.bars, self.ad)
        down, across = (round(random.uniform(-share, share) * size) for share, size in zip(SHIFT, (height, width)))
        top, bottom = (int(height * f) for f in MIDDLE)
        tall = (bottom - top) // 5 + 2
        first = top + (bottom - top) * 7 // 10 - tall // 2
        return (pixels(np.roll(picture, (down, across), axis=(0, 1)), bits, stride), picture[first:first + tall].copy(),
                first + down, across)

    def run(self):
        """Draws only what changed each second, since drawing a whole 4K picture takes a Raspberry Pi too long."""
        width, height, bits, stride = self.screen
        black = pixels(np.zeros((1, width, 3), np.uint8), bits, stride)  # one black row
        idle, drawn = badge(width, height), None  # drawn: which break the card is for, and where its ad is
        # Where the badge is, and which way it moves. It stays out of the outer 5%, which a TV may cut off.
        low = np.array([width // 20, height // 20])
        high = np.array([width, height]) - low - idle.shape[1::-1]
        at, step = low.copy(), np.array([width, height]) // DRIFT
        try:
            while self.open:
                now = time.monotonic()
                up = now - self.began if self.on else None
                if up is None or self.seen + now - self.since > LONGEST:
                    strip = np.zeros((len(idle), width, 3), np.uint8)
                    strip[:, at[0]:at[0] + idle.shape[1]] = idle
                    rows = np.repeat(black, height, axis=0)
                    rows[at[1]:at[1] + len(idle)] = pixels(strip, bits, stride)
                    show(rows)
                    step = np.where((at + step < low) | (at + step > high), -step, step)
                    at = np.clip(at + step, low, high)
                    self.woken.wait(1)
                    self.woken.clear()
                    continue
                if drawn != (self.breaks, self.ad):
                    drawn = self.breaks, self.ad
                    card, behind, first, across = self.new_card()
                clock = behind.copy()
                text(clock, f"{int(up) // 60}:{int(up) % 60:02}", len(clock) // 2, len(clock) - 2, (255, 210, 0))
                rows = card.copy()
                rows[first:first + len(clock)] = pixels(np.roll(clock, across, axis=1), bits, stride)
                show(rows)
                self.woken.wait(1 - up % 1)
                self.woken.clear()
            show(np.repeat(black, height, axis=0))
        except Exception as error:
            log.warning("Can't show the card: %s", error)
