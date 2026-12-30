"""Plan optional picture changes for a break. TV applies them after the sound changes.
Normal restoration reverses that order, so slow input switches can delay the return of sound.

Drivers declare screen capabilities in Abilities(screen=dict(...)) using the fields of Screen below.
Implement the corresponding setters (set_blank, set_dim, set_backlight, set_input, or set_layout).
Where available, getters return the current value or None if unknown.
"""
import itertools
import logging
import re
from dataclasses import dataclass, field

from changes import UNKNOWN, Setting
from parts import KEEP, READS, Part, Unsupported, word_list

log = logging.getLogger("muter")
DIM, BLANK, SWITCH, PIP, SPLIT = "dim", "blank", "switch", "pip", "split"
# What to do instead, if no device can do what the settings ask.
INSTEAD = {KEEP: [], DIM: [], BLANK: [DIM, SWITCH], SWITCH: [], PIP: [SWITCH], SPLIT: [SWITCH]}
ANOTHER = SWITCH, PIP, SPLIT  # these show another picture
WORDS = {DIM: "dimming", BLANK: "turning the screen off", SWITCH: "switching input", PIP: "picture-in-picture",
         SPLIT: "split screen"}

# The corners for the small picture. A still picture can mark a plasma, OLED, or CRT screen, so ROTATE uses the next
# corner in each break, in this order.
CORNERS = ("bottom-right", "top-right", "top-left", "bottom-left")
SIDES = ("left", "right")
ROTATE = "rotate"
PIP_SIZES = ("small", "medium", "large")
SPLIT_SIZES = ("equal", "ad-big", "ad-small")
DIM_LEVELS = ("low", "medium", "high")  # from slightly darker to much darker
DIM_SHARES = {"low": 70, "medium": 50, "high": 30}  # percent of the backlight for each, on TVs that take a number
DARKNESS = (*DIM_LEVELS, BLANK)  # from light to dark. get_dim() returns BLANK if the viewer turned the screen off
MUTER = "muter"  # Muter's own card, on whichever input the Raspberry Pi is plugged into
MUTE_SIGN = 0.5  # seconds to leave the TV's mute sign or volume bar up before hiding its messages


# What a driver can say its device does to the screen. Leave out what it can't do.

@dataclass(frozen=True)
class Two:
    """Two pictures at once, one of them the ad."""
    places: frozenset = frozenset()  # where the ad can go: CORNERS, SIDES, or {"anywhere"}. Empty if the TV decides
    sizes: tuple = ()             # from PIP_SIZES or SPLIT_SIZES, if it has sizes
    shows: frozenset = frozenset()   # inputs that can be the other picture


@dataclass(frozen=True)
class Screen:
    blank: str = ""               # "panel" (screen off, sound on), "video" (black picture, menus still show), or ""
    dim: tuple = ()               # names from DIM_LEVELS. set_dim(None) is full brightness
    backlight: range = None       # the backlight levels it can set
    inputs: frozenset = frozenset()  # the inputs it can switch to, by name
    reads: str = ""               # how Muter learns the current input: PUSH, POLL, or ""
    pip: Two = None               # the ad in a small picture
    split: Two = None             # the ad beside another picture


def can_do(device):
    can = dict(device.abilities.screen)
    try:
        for name in (PIP, SPLIT):
            if can.get(name):
                can[name] = Two(**can[name])
        return Screen(**can)
    except TypeError as error:
        raise Unsupported(f"The driver for {device.name} has screen abilities Muter doesn't know: {error}") from None


def nearest(names, wanted, order=DIM_LEVELS):
    """The name in `names` closest to `wanted` in `order`, or None if `wanted` isn't in it."""
    if wanted not in order:
        return None
    ranked = [n for n in order if n in names]
    return min(ranked, key=lambda n: abs(order.index(n) - order.index(wanted)), default=None)


class Switch(Setting):
    async def look(self):
        await super().look()
        if self.before not in can_do(self.device).inputs:
            self.before = self.to  # a built-in app or an unknown input cannot be selected again


class Dim(Setting):
    """Darkens the screen, and never brightens it: if the viewer has it as dark already, it's left alone. It goes back
    after the sound, so it can't delay it."""

    def __init__(self, device, to, kind, usual):
        super().__init__(device, to, kind, usual=usual, looks=True, last=True)

    async def look(self):
        await super().look()
        if self.before is not UNKNOWN and self.darkness(self.before) >= self.darkness(self.to):
            self.before = self.to

    @staticmethod
    def darkness(value):
        if isinstance(value, int):
            return -value  # a backlight level
        return DARKNESS.index(value) if value in DARKNESS else -1


@dataclass
class ScreenEffect:
    """What the viewer wants done to the screen (the [screen] settings), and the device that does it."""
    kind: str = KEEP               # KEEP, DIM, BLANK, SWITCH, PIP, or SPLIT
    dim: str = "low"               # a name from DIM_LEVELS, or a share of the backlight such as "30%"
    show: str = MUTER              # what to show instead of the ad, or beside it: MUTER or a TV input's name
    muter_input: str = ""          # the TV input the Raspberry Pi is plugged into
    usual_input: str = ""          # the input people usually watch, to go back to on a TV that can't report its input
    pip_location: str = ROTATE     # a corner, or ROTATE
    pip_size: str = "small"        # a preference, since most TVs have one size
    split_location: str = ""       # the ad's side: left or right. Empty lets the TV decide
    split_size: str = "equal"      # a preference
    make_card: object = field(default=None, compare=False, repr=False)  # makes the Card
    name = "the screen"

    def __post_init__(self):
        for option in ("dim", "show", "muter_input", "usual_input", "split_location"):
            setattr(self, option, str(getattr(self, option)))  # an input's name can be a number
        checks = [
            (self.kind in INSTEAD, f"Screen is {', '.join(INSTEAD)}, not {self.kind}"),
            (self.pip_location in CORNERS + (ROTATE,),
             f"pip_location is {', '.join(CORNERS + (ROTATE,))}, not {self.pip_location}"),
            (self.pip_size in PIP_SIZES, f"pip_size is {', '.join(PIP_SIZES)}, not {self.pip_size}"),
            (self.split_location in ("",) + SIDES, f"With split, the ad goes left or right, not {self.split_location}"),
            (self.split_size in SPLIT_SIZES, f"split_size is {', '.join(SPLIT_SIZES)}, not {self.split_size}"),
            (self.dim in DIM_LEVELS or re.fullmatch(r"\d{1,3}%", self.dim) is not None,
             f"Dim is {', '.join(DIM_LEVELS)}, or a share such as 30%, not {self.dim}"),
            (bool(self.show), "Show needs something to show, such as muter"),
        ]
        for ok, problem in checks:
            if not ok:
                raise ValueError(problem)
        self.device = self.how = None  # the device that does it, and what it will do
        self.turns = itertools.count()  # counts breaks, to rotate the corners
        self.ad = ""  # where the ad is: a corner, a side, or "" if it's hidden or the TV decides
        self.card = None
        self.card_failed = False

    @property
    def shown(self):
        """The TV input to show."""
        return self.muter_input or MUTER if self.show == MUTER else self.show

    def __str__(self):
        other = "Muter's card" if self.show == MUTER else self.show
        if self.kind == DIM:
            return f"dim the screen ({self.dim})"
        if self.kind == BLANK:
            return "turn the screen off"
        if self.kind == SWITCH:
            return f"switch to {other}"
        if self.kind == PIP:
            where = "in the next corner each break" if self.pip_location == ROTATE \
                else f"at the {self.pip_location.replace('-', ' ')}"
            return f"show the ad in a small picture over {other}, {where}"
        if self.kind == SPLIT:
            side = f", the ad on the {self.split_location}" if self.split_location else ""
            return f"show the ad beside {other}{side}"
        return "leave the screen alone"

    @property
    def by(self):
        """How it's done, in words."""
        return WORDS[self.how]

    # Which device does it

    def choose(self, devices):
        """Picks the device. Returns notes on what will differ from the settings. If no device can do it, raises
        Unsupported, saying why, and changes nothing."""
        for how in (self.kind, *INSTEAD[self.kind]):
            for device in devices:
                if "screen" in device.jobs and self.fits(can_do(device), how):
                    if device.only_input and how in ANOTHER:
                        raise Unsupported("Muter can't change the input it watches. Use only_input with screen = "
                                          "keep, dim, or blank.")
                    self.device, self.how = device, how
                    return [] if how == self.kind else [
                        f"{device.name} can't {self.kind} the screen as asked, so it will {how} instead"]
        hint = ""
        if self.show == MUTER and not self.muter_input and self.kind not in (KEEP, DIM):
            hint = " (to show Muter's card, say which TV input Muter is plugged into)"
        elif self.usual_input and not any(self.usual_input in can_do(d).inputs for d in devices):
            hint = f" ({self.usual_input} isn't an input Muter can switch it to)"
        raise Unsupported(f"{word_list([d.name for d in devices], 'or')} can't {self.kind} the screen as asked{hint}")

    def fits(self, can, how):
        """Whether a device with these abilities can do this the way the settings ask."""
        if how == DIM:
            return can.backlight is not None or bool(nearest(can.dim, self.dim))
        if how == BLANK:
            return bool(can.blank)
        if how == SWITCH:
            return self.shown in can.inputs and (self.usual_input in can.inputs if self.usual_input else can.reads in READS)
        two, place = (can.pip, self.pip_location) if how == PIP else (can.split, self.split_location)
        return bool(two) and self.shown in two.shows and (
            place in ("", ROTATE, *two.places) or "anywhere" in two.places)

    # What that changes

    def changes(self, sound):
        """What the next break changes, in order. `sound` is the list of changes to the sound."""
        if not self.ready():
            return []
        device, changes = self.device, []
        same = [change for change in sound if change.device is device]
        if device.abilities.messages_off and not any(change.kind == "messages" for change in same):
            # The TV's own messages stay off while the ad is hidden, so that checking whether the viewer unmuted
            # doesn't keep showing one, and none lights up a blank screen. They come back just before the sound if it
            # should show its volume bar, and otherwise last. Muter doesn't turn them off just to hide that bar, since
            # that would delay unmuting.
            starts, ends = (any(change.signs[n] for change in same) for n in (0, 1))
            changes.append(Setting(device, False, "messages", usual=True, last=not ends,
                                   wait=MUTE_SIGN if starts else 0))
        return [*changes, self.change(device, can_do(device))]

    def change(self, device, can):
        if self.how == BLANK:
            return Setting(device, True, "blank", usual=False, confirms=True)
        if self.how == DIM:
            if named := nearest(can.dim, self.dim):
                return Dim(device, named, "dim", usual=None)
            low, high = can.backlight[0], can.backlight[-1]
            level = round(high * (DIM_SHARES.get(self.dim) or int(self.dim.rstrip("%"))) / 100)
            return Dim(device, max(low, min(high, level)), "backlight", usual=UNKNOWN)
        if self.how == SWITCH:
            reads = can.reads in READS
            return Switch(device, self.shown, "input", usual=UNKNOWN if reads else self.usual_input, reads=reads,
                          looks=reads, lasting=reads)
        two, place, size = (can.pip, self.corner(can.pip), self.pip_size) if self.how == PIP else (
            can.split, self.split_location, self.split_size)
        self.ad = place
        layout = {"kind": self.how, "ad": place, "show": self.shown, "size": size if size in two.sizes else "",
                  "back": self.usual_input if self.usual_input in can.inputs else ""}
        return Setting(device, {**layout, "on": True}, "layout", usual={**layout, "on": False})

    def corner(self, pip):
        """The corner for the small picture: the one in the settings, or the next one in turn."""
        if self.pip_location != ROTATE:
            return self.pip_location
        corners = [c for c in CORNERS if c in pip.places or "anywhere" in pip.places]
        return corners[next(self.turns) % len(corners)] if corners else ""

    # Muter's own card

    def ready(self):
        """Do not switch away from the program if the card could not start."""
        if self.card_failed:
            return False
        if not self.card and self.make_card and self.how in ANOTHER and self.show == MUTER:
            try:
                self.card = self.make_card()
            except Exception as error:
                self.card_failed = True
                log.warning("Leaving the picture alone. Can't show the card: %s", error)
                return False
        return True

    def changed(self, status):
        if self.ready() and self.card:
            self.card.ad = self.ad
            self.card.changed(status)

    def close(self):
        if self.card:
            self.card.close()
            self.card = None


class Card(Part):
    """Draws Muter's picture, which the TV shows during ads instead of them, or beside them. Raise OSError in __init__
    if there's nothing to draw on."""
    section, name = "card", "the card"
    ad = ""  # where the ad is during a break: one of CORNERS or SIDES, or "" if it's hidden or the TV decides

    def changed(self, status):
        """Called when the Status (parts.py) changes. status.hiding is True during a break. Return quickly, since the
        sound waits: draw in a thread of your own."""
        raise NotImplementedError

    def close(self):
        """Called when Muter stops. Leave the screen black, since a still picture can mark it."""


def describe(device):
    """What a device can do to the screen, in words, one line each."""
    can, lines = can_do(device), []
    if can.blank:
        lines.append("turns the screen off with the sound on"
                     + (" (its menus still show)" if can.blank == "video" else ""))
    if can.dim:
        lines.append(f"dims: {', '.join(can.dim)}")
    if can.backlight:
        lines.append(f"sets the backlight, {can.backlight[0]} to {can.backlight[-1]}")
    if can.inputs:
        lines.append(f"switches to: {', '.join(sorted(can.inputs))}"
                     + ("; says which it's on" if can.reads in READS else ""))
    if can.pip and can.pip.shows:
        corners = [c for c in CORNERS if c in can.pip.places] or ["anywhere" if "anywhere" in can.pip.places
                                                                  else "the TV's own corner"]
        lines.append(f"picture-in-picture, at {', '.join(corners)}, beside {', '.join(sorted(can.pip.shows))}"
                     + (f"; sizes {', '.join(can.pip.sizes)}" if can.pip.sizes else ""))
    if can.split and can.split.shows:
        lines.append(f"side by side, the ad {' or '.join(sorted(can.split.places))}, beside "
                     f"{', '.join(sorted(can.split.shows))}"
                     + (f"; sizes {', '.join(can.split.sizes)}" if can.split.sizes else ""))
    return lines
