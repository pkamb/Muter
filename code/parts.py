"""Shared interfaces for built-ins and local plug-ins. See code/AGENTS.md for examples.

A part's kind selects it in the settings. Muter passes its options to __init__ during plan as well as at
startup, so validate settings there and defer I/O. Keep module imports free of device access too.

Drivers describe capabilities and perform individual operations. The application decides which device
to use, when to mute it, and what to restore. Detectors and voters have no device dependency.

Other interfaces available to plug-ins include drivers.net, drivers.links, audio_input (PCM and Command),
and the Card class in screen.py.
"""
import asyncio
import inspect
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path


def word_list(words, conjunction="and"):
    """Join names in a sentence, using a serial comma for three or more."""
    if len(words) < 3:
        return f" {conjunction} ".join(words)
    return f"{', '.join(words[:-1])}, {conjunction} {words[-1]}"


@contextmanager
def private_file(path):
    """Replace a local data file only after a successful write. Only its owner can read it."""
    path = Path(path)
    part = path.with_name(path.name + ".part")
    part.unlink(missing_ok=True)
    with open(part, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
        yield file
    part.replace(path)


# What a break can do to the sound.
MUTE, LOWER, SOFTEN, KEEP = "mute", "lower", "soften", "keep"
SOUNDS = (MUTE, LOWER, SOFTEN, KEEP)
JOBS = ("sound", "screen", "program")  # jobs assigned in [[device]]. The program job reports what's on.

# Whether the TV shows its own volume bar or mute sign.
SHOW, HIDE = "show", "hide"

# PUSH and POLL both support reading the current value. PROBE has two narrower uses.
# For mute, a command can report "already set". For volume, probe() must first confirm read support.
PUSH, POLL, PROBE = "push", "poll", "probe"
READS = (PUSH, POLL)


@dataclass(frozen=True)
class Program:
    """Live metadata for the active source. Keep it out of logs and learned data.
    Leave unknown fields empty so another part can fill them in.
    For example, a TV showing an HDMI input should omit the app it last ran locally."""
    title: str = ""               # title of the film or game, or series name for episodic TV
    channel: str = ""             # the channel or network, or the channel's name on YouTube
    app: str = ""                 # the app's name
    more: dict = field(default_factory=dict)  # anything else a detector could use, such as {"genre": "Sports"}

    def __or__(self, other):
        """Fills in what this program doesn't know from the other one."""
        return Program(self.title or other.title, self.channel or other.channel, self.app or other.app,
                       {**other.more, **self.more})

    def __str__(self):
        name = f"{self.title} ({self.channel})" if self.title and self.channel else self.title or self.channel
        return f"{name}, in {self.app}" if name and self.app else name or self.app


# What a driver can do. Everything defaults to "can't", so list only what the device does.

@dataclass(frozen=True)
class Sound:
    mute: str = ""                # "set" for separate on and off, "toggle" for one that flips, or "" for none
    levels: range = None          # the volume levels it can set, such as range(0, 101)
    steps: bool = False           # can step the volume up and down
    step_time: float = 0          # seconds each step takes
    reads_mute: str = ""          # PUSH, POLL, PROBE, or ""
    reads_volume: str = ""        # PUSH, POLL, "", or PROBE until probe() determines support
    quiet: str = ""               # how it avoids the volume bar: "flag" (part of the command), "messages off", or ""
    soften: tuple = ()            # gentler modes than mute, such as ("night", "speech")

    @property
    def top(self):
        return self.levels[-1] if self.levels else 100


@dataclass(frozen=True)
class Abilities:
    sound: Sound = Sound()
    screen: dict = field(default_factory=dict)  # such as {"blank": "panel"}. See Screen in screen.py
    knows_playing: bool = False       # can report whether it plays the program audio (plays_sound)
    knows_program: str = ""           # how it reports what's on: PUSH, POLL (get_program), or ""
    message: bool = False             # can show a line of text on screen
    messages_off: bool = False        # can turn off the TV's own on-screen messages


@dataclass(frozen=True)
class Event:
    """A device update, e.g. Event("mute", False). A "lost" event invalidates the last program report."""
    kind: str                     # "volume", "mute", "blank", "input", "power", "playing", "program", "lost"
    value: object = None


class Unsupported(ValueError):
    """No device can do what was asked."""


class Uncertain(OSError):
    """The command may have worked, but the device didn't confirm it. `steps` is how many volume steps happened before
    it failed."""

    def __init__(self, message="", steps=0):
        super().__init__(message)
        self.steps = steps


class Part:
    """Parts that need pairing implement async pair(ask). Use await ask(question) to read an answer."""
    section = ""   # settings section or "voter" for a voter
    kind = ""      # identifier within this section, e.g. "sony"
    name = ""      # its name in a sentence, such as "the Sony TV"
    about = ""     # one line for ./muter list, such as "Sony BRAVIA over the network, 2013 on"
    status = "untested"  # device tables also use documented, reported, and guessed
    tested = ""    # what was tested, and when, such as "KD-55X85J, January 2027: mute, volume"
    requires = ()  # Python packages it needs, by pip name. Import them inside methods, so Muter can list it without them
    install = ""   # the arguments for pip install, if they aren't just `requires`
    muter_name = "Muter"  # what other devices call Muter's own speaker or switch. The settings can change it
    setup_fields = {}  # questions for ./muter setup, as {setting: question}, for plain text answers

    @classmethod
    def takes(cls):
        """The names of its settings: __init__'s arguments, and the parent class's too if __init__ passes **options
        on."""
        found = []
        for each in cls.__mro__:
            if "__init__" in vars(each):
                arguments = list(inspect.signature(each.__init__).parameters.values())[1:]
                found += [a.name for a in arguments if a.kind not in (a.VAR_KEYWORD, a.VAR_POSITIONAL)]
                if each is object or not any(a.kind == a.VAR_KEYWORD for a in arguments):
                    break
        return list(dict.fromkeys(found))

    @classmethod
    def setup(cls, asker, settings):
        """Asks for its settings during ./muter setup. By default it asks the questions in `setup_fields`. Override
        it to ask in another way. `asker` has choose(), yes(), text(), and note() (asker.py), and `settings` has what's
        already known, such as the address. Returns the settings, or None to leave this part out."""
        for name, question in cls.setup_fields.items():
            if "CHANGE_ME" in str(settings.get(name, "CHANGE_ME")):
                settings[name] = asker.text(question)
        return settings


class Driver(Part):
    """Implement the operations advertised in abilities. Leave unsupported features at their defaults."""
    section, name = "device", "a TV"
    abilities = Abilities()
    # What setup and ./muter list go by when they suggest a kind
    role = ""  # what it's for: tv, audio (soundbar, receiver, or speaker), projector, or box. "" if more than one
    brands = ()  # the brands it fits, in lowercase
    match = ()  # regular expressions for the model numbers it fits
    many_brands = False  # True for a system that many makers build in, so setup offers it when nothing else fits
    any_device = False  # True if it works with most devices, so setup always offers it
    device_id = ""  # from the settings, to recognize the device after a restart
    only_input = ""  # required selected input, or "" for no restriction
    input_interval = 0  # minimum seconds between input checks outside a break
    jobs = frozenset(JOBS)  # what the settings let Muter use it for
    followers = ()  # what tell() passes events to: TV (tv.py) and WhatsOn (whats_on.py)

    @classmethod
    def fit(cls, model):
        """How well it fits what someone typed: 3 for the brand and model number, 2 for the brand, 1 for the model
        number, or 0."""
        words = model.lower().split()
        text = " ".join(words)
        brand = next((name for name in cls.brands if f"{text} ".startswith(f"{name} ")), "")
        tries = {text, text[len(brand):].strip(), *words} - {""}
        number = any(re.search(pattern, each, re.IGNORECASE) for pattern in cls.match for each in tries)
        return 2 * bool(brand) + number

    @classmethod
    def offers(cls, model):
        """For setup: the ways this driver could reach a model number or brand, each as (description, settings)."""
        return [(f"{cls.kind}: {cls.about}", {})] if cls.fit(model) else []

    async def plays_sound(self):
        """With knows_playing=True, return False to exclude this device from sound changes.
        True and None (unknown) both keep it eligible. To restrict detection by source, use only_input."""
        return None

    async def get_program(self):
        """Report what's playing as a Program. With knows_program=POLL, Muter asks at startup and
        periodically while detection is on. With PUSH, call self.tell(Event("program", Program(...)))
        when it changes. Return an empty Program while the device plays something else."""
        return Program()

    def tell(self, event):
        """Reports an Event from the device."""
        for follower in self.followers:
            follower(event, self)

    async def probe(self):
        """Return Abilities after querying the device. Avoid commands that change settings or interrupt viewing.
        Called by check, at startup, and when audio resumes. It can run before run() opens a connection."""
        return self.abilities

    async def run(self):
        """Keeps a connection open while Muter runs, if the device needs one."""
        await asyncio.Event().wait()

    async def close(self):
        """Closes any connection when Muter stops."""

    # Sound
    async def set_mute(self, on):
        """Returns True if it changed, False if it was like that already, or None if the device doesn't say."""
        raise NotImplementedError

    async def toggle_mute(self):
        raise NotImplementedError

    async def get_mute(self):
        """With reads_mute=PUSH or POLL, return a bool. Raise OSError if the state is unknown."""
        raise NotImplementedError

    async def set_volume(self, level, quiet=False):
        raise NotImplementedError

    async def get_volume(self):
        """An integer in sound.levels, or 0 to 100 on a step-only device. Raise OSError for unknown volume."""
        raise NotImplementedError

    async def step_volume(self, steps, quiet=False):
        """Moves the volume up (positive) or down (negative). Returns how many steps happened. If it fails partway, it
        raises Uncertain with that number."""
        raise NotImplementedError

    async def set_soften(self, mode, on):
        raise NotImplementedError

    async def get_soften(self, mode):
        """Whether the mode is on, or None if the device can't tell."""
        return None

    # Everything else. Methods for the screen, such as set_blank and set_input, are in screen.py.
    @property
    def reports_input(self):
        """Whether only_input can work with these settings. Override for model-specific limits."""
        return type(self).get_input is not Driver.get_input

    async def get_input(self):
        """Return the current input name, or "" if unknown. An empty reply blocks an only_input match."""
        raise NotImplementedError

    async def set_messages(self, on):
        """Turns the TV's own on-screen messages on or off."""
        raise NotImplementedError

    async def show_message(self, text):
        raise NotImplementedError

    def __str__(self):
        return self.name


@dataclass(frozen=True)
class Second:
    """One second of audio and any available program details for Detector.hear()."""
    samples: object               # 16-bit, 48 kHz stereo, left and right in turn: 96,000 samples
    program: Program = Program()  # what's on, if known
    stereo: bool = True           # False if the audio input only ever hears one channel
    hiss: bool = False            # True if the audio input adds a hiss of its own
    # Set when the viewer has just hidden (True) or shown (False) this against the detector's verdict. Muter obeys
    # either way. Treat it only as a hint: they may want to hear this ad, or be taking a call.
    overruled: bool = None


@dataclass(frozen=True)
class Verdict:
    """A voter's vote or a detector's decision for one second."""
    ad: bool                      # True for ads, False for the program
    why: str = ""                 # the reason, for the log, such as "a brief silence"
    ago: int = 0                  # for a new break, how many seconds ago it seems to have begun


@dataclass(frozen=True)
class Evidence:
    """Shared input to Voter.vote(). Times are in seconds. The latest score comes last."""
    program: Program
    in_break: bool  # whether a break was on before this second
    age: int  # seconds since the detector declared a break, or 0 outside a break
    since_gap: int  # reset by a qualifying gap or the start of a break
    gap: bool  # whether a qualifying gap ended this second
    music: tuple  # recent scores for music, and below for speech, from 0 to 1
    speech: tuple
    scores: tuple  # learner scores, negative for program audio and positive for ads. Empty until ready.
    mono: bool | None  # None if it's too quiet to tell, or the source has one channel
    bounce: float = 0.0  # YAMNet's score for a bouncing ball, which also responds to other live sports
    embedding: tuple = field(default=(), repr=False)  # YAMNet's 1,024 numbers for this second
    quietest_db: float = 0.0  # level of the quietest 25 ms, in dBFS
    quiet_by: float = 0.0  # how many dB quieter than usual this source is, or 0
    treble_db: float | None = None  # share of the sound's power from 13 to 15 kHz, in dB
    new_stream: int = 0  # seconds since a stream change flagged as a possible ad start, or 0
    _again: object = field(default=None, repr=False, compare=False)

    def leveled(self):
        """Scores for music and speech in this second at a normal loudness, where music under a voice is easier to
        hear. It runs YAMNet again, so call it only when it matters, and only while voting on this second."""
        return self._again() if self._again else (self.music[-1], self.speech[-1])


class Voter(Part):
    """One vote per second. The default detector reuses this instance across breaks and pauses."""
    section = "voter"
    # Other voter kinds to exclude this second. Checked after vote(), even when this voter abstains.
    stands_in_for = ()

    def vote(self, evidence):
        """Return Verdict(True, reason) for ads, Verdict(False, reason) for the program, or None to abstain.
        On vote(None), clear recent history and abstain. The detector sends this on resets, including pauses.
        The log can show the winning reason, so leave program details out of it."""
        raise NotImplementedError


class Detector(Part):
    """Decides whether each second is an ad. Use `data_dir` for local statistics only.
    Never save audio or a viewing history. Never transmit learned data."""
    section = "detector"

    def __init__(self, *, data_dir):
        self.data_dir = data_dir

    def hear(self, second):
        """Return a Verdict for each Second, including every second inside a break.
        On hear(None), end any break, reset recent history, and return Verdict(False)."""
        raise NotImplementedError

    def restarted(self):
        """Return a Verdict when the input reports a stream change. By default this acts like a pause.
        Override it if the detector can distinguish a stream boundary from the end of a break."""
        return self.hear(None)

    def turned_on(self):
        """Called before the first second after Muter is turned on, or after hours without sound. A different show
        may be on than last time."""


class AudioInput(Part):
    """Supply program audio even while the speakers are muted. Use ./muter try to check that
    audio continues during a test break."""
    section, name = "audio_input", "the TV"  # as in "Listening to the TV"
    data_dir = None  # folder containing the active settings file and pairing data
    stereo = True    # False if it only ever hears one channel
    hiss = False     # True if it adds a hiss of its own, which makes quiet moments hard to tell from silence
    speaker = False  # True for a selectable speaker input. Defaults turn_on to "speaker".
    connections = 0  # for a speaker: how many times something has connected
    streams = 0      # how many times the app started a new stream by itself, if known. Add one before yielding None
    program = Program()  # what's on, if known
    hint = ""        # what to do for sound to arrive, shown at startup

    def seconds(self):
        """Yield 96,000 interleaved signed 16-bit samples per second (48 kHz stereo).
        On disconnect or pause, yield None once and wait for audio. Ending the iterator stops Muter.
        This runs in a worker thread and may block."""
        raise NotImplementedError


@dataclass(frozen=True)
class Status:
    """Muter's state, for a control to show."""
    on: bool = False              # whether detection is enabled
    hiding: bool = False          # whether something is hidden now: an ad, or what the viewer chose to hide
    program: Program = Program()  # what's on, if known
    here: bool = True             # whether the selected input and app pass their filters
    # For a break that was just hidden, how many seconds earlier it began.
    ago: int = field(default=0, compare=False)

    def __str__(self):
        if not self.on:
            return "Muter is off."
        doing = ", and hiding this" if self.hiding else "" if self.here else ", but leaves ads alone on this input or app"
        return f"Muter is on{doing}." + (f" Playing: {self.program}." if str(self.program) else "")


class Control(Part):
    """Lets people control Muter while it runs: a key, a switch in an app, a web page. It sends the commands in
    commands.py, and can show Muter's state."""
    section, name = "control", "the control"  # as in "Turned on with the control"
    how = ""         # how to enable detection, e.g. "press the key"
    sound_cue = False  # Physical keys can request a brief mute to confirm on or off.

    async def run(self, send):
        """Runs until it's cancelled. When someone asks for something, call send("toggle"), or another command, in the
        event loop. It returns the answer, or raises ValueError with what's wrong."""
        raise NotImplementedError

    def changed(self, status):
        """Called when Muter starts, and whenever its Status changes. Return quickly."""

    def hear(self, samples):
        """Receive live samples even with detection off. Return quickly and never save audio."""


# The plug-in API, by name. Renaming or removing any of these breaks plug-ins.
__all__ = ["MUTE", "LOWER", "SOFTEN", "KEEP", "SOUNDS", "JOBS", "SHOW", "HIDE", "PUSH", "POLL", "PROBE", "READS",
           "Sound", "Abilities", "Program", "Event", "Unsupported", "Uncertain", "Part", "Driver", "Second", "Verdict",
           "Evidence", "Voter", "Detector", "AudioInput", "Status", "Control"]
