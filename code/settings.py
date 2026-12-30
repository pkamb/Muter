"""Read settings.toml and construct the selected parts without contacting equipment.

MUTER_SETTINGS selects the file. A command-line name=value overrides the file for this run.
Shared options live here. Each part accepts its own settings through its constructor.
"""
import hashlib
import json
import tomllib
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import on_off
import plugins
from tv import TV
from parts import JOBS, KEEP, AudioInput, Part
from paths import settings_path
from sound import Lower, Wanted

WANTED = {"sound", "lower", "fade_down", "fade_up", "volume_bar"}  # passed straight to Wanted
OTHER = {"name", "apps.include", "apps.exclude", "device", "audio_input", "on_off", "control", "detector", "screen",
         "card"}
# Sections that are kept whole, and the setting that a short form sets: audio_input=line means audio_input.kind=line.
SECTIONS = {"detector": "kind", "audio_input": "kind", "on_off": "turn_on", "control": "kind", "screen": "kind",
            "card": "kind"}


@dataclass
class Settings:
    wanted: Wanted = field(default_factory=Wanted)
    name: str = Part.muter_name  # what other devices call Muter's speaker or switch
    devices: list = field(default_factory=list)  # one dict each: `kind`, and that driver's settings
    audio_input: dict = field(default_factory=dict)  # `kind`, and that audio input's settings
    on_off: dict = field(default_factory=dict)  # detection mode and timers
    controls: list = field(default_factory=list)  # one dict each: `kind`, and that control's settings
    screen: dict = field(default_factory=dict)  # what to do to the screen, if anything
    include_apps: tuple = ()  # hide ads only in these apps
    exclude_apps: tuple = ()  # hide ads in all but these
    path: Path = None
    detector: dict = field(default_factory=dict)
    card: dict = field(default_factory=dict)
    data_dir: Path = field(default_factory=lambda: settings_path().parent)

    def make_audio_input(self):
        """Makes the audio input. Raises ValueError with what to fix."""
        return self.introduce(plugins.make("audio_input", self.audio_input))

    def introduce(self, audio_input):
        """Tells an audio input where its data goes, and what it's called."""
        audio_input.data_dir = self.data_dir
        audio_input.muter_name = self.name
        return audio_input

    def make_controls(self, audio_input):
        """Makes the controls. Raises ValueError with what to fix."""
        for section in self.controls:
            if section.get("kind") == audio_input.kind:
                raise ValueError(f"{audio_input.kind} is already the [audio_input]. Remove the matching "
                                 "[[control]] and use [on_off] to choose when detection starts.")
        controls = [plugins.make("control", section) for section in self.controls]
        for control in controls:
            control.muter_name = self.name
            if isinstance(getattr(control, "audio_input", None), AudioInput):
                self.introduce(control.audio_input)
        return controls

    def make_detector(self, data_dir=None):
        """Makes the detector, which keeps what it learns in `data_dir`. Raises ValueError with what to fix."""
        return plugins.make("detector", self.detector, data_dir=data_dir or self.data_dir)

    def make_card(self):
        """Makes the card. Raises ValueError with what to fix, or OSError if there's nothing to draw on."""
        return plugins.make("card", self.card)

    def make_screen(self):
        """Makes the screen effect, or returns None to leave the screen alone. Raises ValueError with what to fix."""
        if self.screen in ({}, {"kind": KEEP}):
            return None
        from screen import ScreenEffect
        try:
            screen = ScreenEffect(**self.screen, make_card=self.make_card)
        except TypeError as error:
            raise ValueError(f"[screen]: {error}") from None
        if screen.show == "muter" and self.card:
            plugins.prepare("card", self.card)
        return None if screen.kind == KEEP else screen

    def make_on_off(self, audio_input):
        """Default to speaker activation for speaker inputs and control activation for other inputs."""
        options = dict(self.on_off)
        turn_on = options.setdefault("turn_on", "speaker" if audio_input.speaker else "control")
        if turn_on not in on_off.TURN_ON:
            raise ValueError(f"on_off.turn_on is {', '.join(on_off.TURN_ON)}, not {turn_on}")
        if turn_on == "speaker" and not audio_input.speaker:
            raise ValueError(f"on_off.turn_on can't be speaker with {audio_input.name}, which isn't one you can "
                             "choose: use control or always")
        quiet = options.get("off_when_quiet", 0)
        if isinstance(quiet, bool) or not isinstance(quiet, (int, float)) or quiet < 0:
            raise ValueError(f"on_off.off_when_quiet is a number of hours, or 0 for never, not {quiet}")
        try:
            return on_off.OnOff(**options)
        except TypeError as error:
            raise ValueError(f"[on_off]: {error}") from None

    def drivers(self, *, check_packages=True):
        """Setup can inspect driver capabilities before installing optional packages."""
        if not self.devices:
            raise ValueError(f"No devices in {self.path or 'the settings'}. Add a [[device]] for the TV, soundbar, "
                             "or receiver you want to mute. Run ./muter list or setup.")
        made = []
        assigned_sound = False
        for number, device in enumerate(self.devices, 1):
            if not isinstance(device, dict) or "kind" not in device:
                raise ValueError(f"[[device]] number {number} needs a kind: ./muter list shows "
                                 "them all")
            jobs = device.get("jobs", JOBS)
            jobs = [jobs] if isinstance(jobs, str) else jobs
            if not isinstance(jobs, (list, tuple)) or not jobs or any(job not in JOBS for job in jobs):
                raise ValueError(f"[[device]] number {number}: jobs are any of {', '.join(JOBS)}")
            if "jobs" in device and "sound" in jobs:
                assigned_sound = True
            options = {k: v for k, v in device.items() if k not in ("jobs", "device_id", "only_input", "#")}
            driver = plugins.make("device", options, check_packages=check_packages)
            # Some devices need a library only for the kind of connection in the settings.
            if check_packages and driver.requires != type(driver).requires and (missing := plugins.needs(driver)):
                raise ValueError(missing)
            if "only_input" in device:
                source = device["only_input"]
                if not isinstance(source, str) or not source.strip():
                    raise ValueError('Give only_input one input name, such as "hdmi1"')
                driver.only_input = source.strip().lower()
            # The recovery file identifies a device by a hash of its settings, so no address or password is saved there.
            # The name is left out, since it can change.
            options.pop("name", None)
            identity = json.dumps(options, sort_keys=True, default=str).encode()
            key = device.get("device_id", hashlib.sha256(identity).hexdigest())
            if not isinstance(key, str) or not key.strip() or any(d.device_id == key for d in made):
                raise ValueError("Give each [[device]] a unique, nonempty device_id, including separate zones")
            driver.device_id = key
            driver.jobs = frozenset(jobs)
            driver.muter_name = self.name
            made.append(driver)
        # An unassigned TV mustn't displace a chosen soundbar, even if it has a better mute command.
        if assigned_sound:
            for device, driver in zip(self.devices, made):
                if "jobs" not in device:
                    driver.jobs -= {"sound"}
        return made

    def tv(self):
        return TV(self.drivers(), self.wanted, self.make_screen(), file=self.data_dir / "changed.json")


def change(started_with, changes):
    """The settings with changes made while Muter runs. Raises ValueError for one that needs a restart."""
    for name in (change.partition("=")[0].strip() for change in changes):
        if name.partition(".")[0] in {*SECTIONS, "device", "name"} - {"screen"}:
            raise ValueError(f"{name} can't change while Muter runs: put it in settings.toml, and restart Muter")
    return read(overrides=[*started_with, *changes])


def flatten(data, prefix=""):
    flat = {}
    for key, value in data.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict) and name not in OTHER:
            flat.update(flatten(value, name + "."))
        else:
            flat[name] = value
    return flat


def parse_value(text):
    """A value from the command line: a number, yes or no, a comma-separated list, or text."""
    words = text.strip()
    if words.lower() in ("yes", "true", "on"):
        return True
    if words.lower() in ("no", "false", "off"):
        return False
    try:
        return float(words) if "." in words else int(words)
    except ValueError:
        return words


def seconds(value, name):
    """A number of seconds. Raises ValueError for anything else."""
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} is a number of seconds, not {value}") from None


def own_name(value):
    """Muter's name on other devices. Raises ValueError for one that they, or Shairport Sync's settings, can't hold."""
    name = str(value).strip()
    if len(name.encode()) > 50 or any(c in '"\\%' or unicodedata.category(c) == "Cc" for c in name):
        raise ValueError("name is a short name such as Muter Den, without double quotes, backslashes, or percent "
                         f"signs, not {name}")
    return name or Part.muter_name


def app_names(flat, setting):
    """App names from a list or comma-separated text."""
    value = flat.get(setting, [])
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        raise ValueError(f"{setting} must be a string or a list of app names")
    return tuple(name.strip() for name in value if name.strip())


def read(path=None, overrides=()):
    """The settings from the file, if there is one, with name=value overrides applied."""
    path = settings_path(path)
    data = {}
    if path.exists():
        try:
            with open(path, "rb") as file:
                data = tomllib.load(file)
        except tomllib.TOMLDecodeError as error:
            raise ValueError(f"{path}: {error}") from None
    flat = flatten(data)
    for override in overrides:
        name, equals, value = override.partition("=")
        if not equals:
            raise ValueError(f"Settings on the command line are name=value, such as sound=lower, not {override}")
        name = name.strip()
        value = parse_value(value)
        if name in ("detector", "detector.kind"):
            # Choosing another detector drops the old one's settings. Overrides with a dot are applied below.
            flat["detector"] = {"kind": value}
        else:
            flat["screen.kind" if name == "screen" else name] = value  # the rest of [screen] still applies
    for section in SECTIONS:  # audio_input=line is short for audio_input.kind=line
        given = flat.get(section, {})
        if section == "control" and isinstance(given, list):  # [[control]], for more than one
            continue
        flat[section] = dict(given) if isinstance(given, dict) else {SECTIONS[section]: given}
        for name in [n for n in flat if n.startswith(section + ".")]:
            flat[section][name.partition(".")[2]] = flat.pop(name)
    unknown = set(flat) - WANTED - OTHER
    if unknown:
        known = ", ".join(sorted(WANTED | OTHER - {"device", *SECTIONS}))
        raise ValueError(f"Unknown setting {', '.join(sorted(unknown))} in {path.name}. Settings are {known}, "
                         "and [detector], [audio_input], [on_off], [screen], [card], [[control]], and [[device]] "
                         "sections")
    options = {k: v for k, v in flat.items() if k in WANTED}
    for number in ("fade_down", "fade_up"):
        if number in options:
            options[number] = seconds(options[number], number)
    if "lower" in options:
        options["lower"] = Lower.parse(options["lower"])
    controls = flat["control"] if isinstance(flat["control"], list) else [flat["control"]] if flat["control"] else []
    include, exclude = app_names(flat, "apps.include"), app_names(flat, "apps.exclude")
    if include and exclude:
        raise ValueError("Give apps.include or apps.exclude, not both")
    devices = flat.get("device", [])
    if isinstance(devices, dict):
        devices = [devices]
    return Settings(wanted=Wanted(**options), name=own_name(flat.get("name", "")), devices=list(devices),
                    audio_input=flat["audio_input"], on_off=flat["on_off"], controls=controls, screen=flat["screen"],
                    include_apps=include, exclude_apps=exclude, path=path, detector=flat["detector"], card=flat["card"],
                    data_dir=path.parent)


__all__ = ["Settings", "change", "read"]
