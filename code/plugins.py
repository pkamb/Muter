"""Finds every part Muter can use: its own, and those in plug-ins. The settings choose a part by its section and kind.

Muter loads these sources in order. Later Python classes override earlier ones of the same section and kind.
Later tables override earlier tables of the same name. A plug-in class takes priority over a table.

  1. Muter's own parts
  2. Installed packages with an entry point in the group "muter.plugins" that names a module
  3. ~/.config/muter/plugins
  4. plugins/ in the Muter folder
  5. The folders in MUTER_PLUGINS, separated by colons

A plug-in folder can hold:

  *.py                 classes defined here that inherit Part and set kind
  NAME/__init__.py     define classes here for a package. Its own tables/ and ir-codes.toml can sit beside it
  tables/*.toml        device tables (drivers/table.py)
  ir-codes.toml        infrared codes by brand (drivers/ir-codes.toml), or a folder of them, ir-codes/*.toml
  discovery.toml       how ./muter find recognizes its devices (drivers/discovery.toml)

from_folder() skips names starting with ., such as the ._ files that a Mac adds to an archive, and Python names starting
with _. Installed packages can supply the same data files beside their module. Run ./muter plugins to diagnose import
and table errors.
"""
import difflib
import functools
import importlib
import importlib.metadata
import importlib.util
import inspect
import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from parts import Part, word_list

HERE = Path(__file__).resolve().parent / "drivers"
ROOT = HERE.parents[1]
GROUP = "muter.plugins"

# Muter's own parts: section -> kind -> module:Class. Each is imported only when it's used or listed. The tables in
# drivers/tables/ are devices too, named after their files.
BUILT_IN = {
    "audio_input": {
        "airplay": "audio_input.airplay:AirPlay", "bluetooth": "audio_input.bluetooth:Bluetooth",
        "line": "audio_input.line:Line", "pipewire": "audio_input.pipewire:PipeWire"},
    "detector": {"default": "detectors.default.detector:Detector"},
    "voter": {  # VOTERS in detector.py says which of these the default detector asks
        "silence": "detectors.default.voters:Silence",
        "clock": "detectors.default.voters:Clock",
        "learned": "detectors.default.voters:Learned",
        "speech": "detectors.default.voters:Speech",
        "mono": "detectors.default.voters:Mono",
        "stream": "detectors.default.voters:Stream",
        "mono-dialogue": "detectors.default.voters:MonoDialogue",
        "sports": "detectors.default.sports:Sports",
        "news": "detectors.default.news:News",
        "treble": "detectors.default.treble:Treble",
        "show-memory": "detectors.default.show_memory:ShowMemory"},
    "control": {"key": "controls.key:Key", "homekit": "controls.homekit:HomeKit"},
    "card": {"right-back": "cards.right_back:RightBack"},
    "device": {
        "sony": "drivers.sony:Sony", "lg-webos": "drivers.lg:WebOS", "lg-netcast": "drivers.lg:NetCast",
        "samsung": "drivers.samsung:Samsung", "samsung-legacy": "drivers.samsung:SamsungLegacy",
        "vizio": "drivers.vizio:Vizio", "roku": "drivers.roku:Roku", "google-tv": "drivers.google_tv:GoogleTV",
        "cast": "drivers.google_tv:Cast", "philips": "drivers.philips:Philips",
        "panasonic": "drivers.panasonic:Panasonic", "cec": "drivers.cec:CEC", "ir": "drivers.ir:IR",
        "yamaha": "drivers.yamaha:Yamaha", "onkyo": "drivers.onkyo:Onkyo",
        "sonos": "drivers.sonos:Sonos", "bose-soundtouch": "drivers.bose:BoseSoundTouch",
        "heos": "drivers.heos:Heos", "bluos": "drivers.bluos:BluOS",
        "samsung-soundbar": "drivers.samsung:SamsungSoundbar", "lg-soundbar": "drivers.lg:LGSoundbar",
        "sony-audio": "drivers.sony:SonyAudio", "linkplay": "drivers.linkplay:LinkPlay",
        "bang-olufsen": "drivers.bang_olufsen:BangOlufsen", "cambridge": "drivers.cambridge:Cambridge",
        "kef": "drivers.kef:Kef", "ambeo": "drivers.sennheiser:Ambeo", "devialet": "drivers.devialet:Devialet",
        "pjlink": "drivers.pjlink:PJLink", "upnp": "drivers.upnp:UPnP",
        "home-assistant": "drivers.home_assistant:HomeAssistant", "apple-tv": "drivers.apple_tv:AppleTV"}}
USUAL = {"detector": "default", "control": "key", "card": "right-back"}  # the kind to use if the settings don't say
# Packages whose import name differs from their pip name
MODULES = {"HAP-python": "pyhap", "pyserial": "serial", "PyChromecast": "pychromecast"}


def heading(section):
    """A section's name as it appears in the settings file."""
    return {"device": "[[device]]", "voter": "voter"}.get(section, f"[{section}]")


def known(section):
    """Every kind the settings can choose in a section, with its class, or where to find it."""
    found = dict(BUILT_IN[section])
    if section == "device":
        found |= table_files()
    if section == "control":  # choosing Muter as a speaker can control it, however it hears the TV
        from controls import speaker
        for kind in known("audio_input"):
            if (audio_input := find("audio_input", kind)).speaker:
                found[kind] = speaker.control(audio_input)
    return found | {part.kind: part for plugin in plugins() for part in plugin.parts if part.section == section}


def find(section, kind):
    """A part's class. Raises ValueError if there's no such kind."""
    if not isinstance(kind, str) or not kind:
        raise ValueError(f"The kind for {heading(section)} must be a nonempty name")
    choices = known(section)
    if kind not in choices:
        close = [name for name in choices if kind.split("-")[0] in name] or difflib.get_close_matches(kind, choices)
        raise ValueError(f"There's no {heading(section)} of kind {kind!r}. " + (
            f"Did you mean {', '.join(close)}?" if close else "./muter list shows them all."
            if section == "device" else f"The kinds are {', '.join(choices)}."))
    found = choices[kind]
    if isinstance(found, Path):
        return table_driver(found)
    if isinstance(found, str):
        module, name = found.split(":")
        return getattr(importlib.import_module(module), name)
    return found


def devices(roles=()):
    """Every [[device]] kind with its class. `roles` leaves out those for something else, such as all but {"tv"}."""
    found = {kind: find("device", kind) for kind in known("device")}
    return {kind: driver for kind, driver in found.items() if not roles or not driver.role or driver.role in roles}


def suggest(model, roles=()):
    """The [[device]] kinds that fit a brand, a model number, or both, such as LG OLED65C2. If any fits the brand, those
    that fit only the number are left out, and if any fits both, so are the rest. Kinds that work with most devices
    aren't included."""
    fits = {kind: driver.fit(model) for kind, driver in devices(roles).items()
            if driver.status != "guessed" and not driver.any_device and driver.offers(model)}
    best = max(fits.values(), default=0)
    return [kind for kind, fit in fits.items() if fit in (0, best)]  # 0 for a plug-in with its own offers()


def general(roles=(), many_brands=False):
    """The [[device]] kinds that work with most devices, or those for a system that many brands build in."""
    return [kind for kind, driver in devices(roles).items()
            if (driver.many_brands if many_brands else driver.any_device)]


def missing(part):
    """The packages it needs that aren't installed, by pip name."""
    def installed(module):
        try:
            return importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):  # for example, a module that was loaded in some other way
            return module in sys.modules
    return [package for package in part.requires
            if not installed(MODULES.get(package, package.split("[")[0]).replace("-", "_"))]


def needs(part):
    """How to install what's missing, in words, or "" if nothing is."""
    lacking = missing(part)
    return lacking and (f"The {heading(part.section)} of kind {part.kind!r} needs {', '.join(lacking)}: "
                        ".venv/bin/pip install "
                        + (part.install or " ".join(f'"{p}"' if "[" in p else p for p in lacking)))


def prepare(section, settings=None, *, check_packages=True, **given):
    """Check the kind, dependencies, and option names without starting the part."""
    settings = dict(settings or {})
    kind = settings.pop("kind", USUAL.get(section))
    if section == "audio_input" and not kind:
        raise ValueError('Choose the audio input with ./muter setup or set kind under '
                         '[audio_input] (for example "line" for a cable or "airplay" for an AirPlay speaker).')
    part = find(section, kind)
    where = f"{heading(section)} of kind {kind!r}"
    if part.status == "guessed":
        raise ValueError(f"The {where} uses guessed commands. Choose another driver or verify the protocol first.")
    if check_packages and (lacking := needs(part)):
        raise ValueError(lacking)
    takes = [name for name in part.takes() if name not in given]
    if wrong := [name for name in settings if name not in takes]:
        raise ValueError(f"The {where} has no setting called {word_list(wrong, 'or')}. "
                         + (f"It has {', '.join(takes)}." if takes else "It has none."))
    return part, settings


def make(section, settings=None, *, check_packages=True, **given):
    """Make a configured part with any additional arguments supplied by Muter."""
    part, settings = prepare(section, settings, check_packages=check_packages, **given)
    try:
        return part(**settings, **given)
    except (TypeError, ValueError) as error:
        raise ValueError(f"The {heading(section)} of kind {part.kind!r}: {error}") from error


@dataclass
class Plugin:
    name: str
    where: str                                    # the folder, file, or package name
    parts: list = field(default_factory=list)     # classes that have a section and a kind
    tables: list = field(default_factory=list)    # paths
    ir_codes: list = field(default_factory=list)  # paths
    discovery: list = field(default_factory=list)  # paths
    problems: list = field(default_factory=list)


def folders():
    """The plug-in folders, in the order Muter reads them."""
    found = [Path.home() / ".config" / "muter" / "plugins", ROOT / "plugins"]
    found += [Path(p).expanduser() for p in os.environ.get("MUTER_PLUGINS", "").split(os.pathsep) if p]
    return found


def data_beside(plugin, folder):
    """Adds the tables, infrared codes, and discovery rules in a plug-in's folder."""
    plugin.tables += sorted((folder / "tables").glob("[!.]*.toml"))
    plugin.ir_codes += [p for p in [folder / "ir-codes.toml"] if p.exists()]
    plugin.ir_codes += sorted((folder / "ir-codes").glob("[!.]*.toml"))
    plugin.discovery += [p for p in [folder / "discovery.toml"] if p.exists()]


def parts_in(module, plugin):
    """Adds the parts that a module defines."""
    for _, value in inspect.getmembers(module, inspect.isclass):
        if issubclass(value, Part) and value.__module__ == module.__name__ and value.kind:
            if any((part.section, part.kind) == (value.section, value.kind) for part in plugin.parts):
                plugin.problems.append(f"two for [{value.section}] called {value.kind}")
            plugin.parts.append(value)


def load_file(path, plugin):
    """Imports a plug-in's file or package, and records any failure as a problem."""
    name = f"muter_plugin_{path.stem.replace('-', '_')}"
    target = path / "__init__.py" if path.is_dir() else path
    try:
        spec = importlib.util.spec_from_file_location(name, target,
                                                      submodule_search_locations=[str(path)] if path.is_dir() else None)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        parts_in(module, plugin)
    except Exception as error:  # a plug-in's mistake must not stop Muter
        sys.modules.pop(name, None)
        plugin.problems.append(f"{path.name} didn't load: {type(error).__name__}: {error}")
        return


def from_folder(folder):
    plugin = Plugin(folder.name, str(folder))
    data_beside(plugin, folder)
    for path in sorted(folder.iterdir()):
        if path.name.startswith((".", "_")):
            continue
        if path.suffix == ".py":
            load_file(path, plugin)
        elif path.is_dir() and (path / "__init__.py").exists():
            load_file(path, plugin)
            data_beside(plugin, path)
    return plugin


def from_packages():
    found = []
    for entry in importlib.metadata.entry_points(group=GROUP):
        plugin = Plugin(entry.name, entry.value)
        try:
            module = entry.load()
            parts_in(module, plugin)
        except Exception as error:
            plugin.problems.append(f"didn't load: {type(error).__name__}: {error}")
        else:
            if getattr(module, "__file__", None):
                data_beside(plugin, Path(module.__file__).parent)
        found.append(plugin)
    return found


@functools.cache
def table_driver(path):
    from drivers import table
    return table.driver(table.load(path), path.stem)


_found = None


def plugins(reload=False):
    """Every plug-in, in the order Muter reads them."""
    global _found
    if _found is None or reload:
        table_driver.cache_clear()
        _found = from_packages() + [from_folder(folder) for folder in folders() if folder.is_dir()]
        # Check each table before it can replace a working one, or break setup for other models.
        for plugin in _found:
            for path in plugin.tables.copy():
                try:
                    table_driver(path)
                except Exception as error:
                    plugin.problems.append(f"{path.name}: {error}")
                    plugin.tables.remove(path)
    return _found


def table_files():
    """Every table by name. A later one replaces an earlier one."""
    found = {path.stem: path for path in sorted((HERE / "tables").glob("[!.]*.toml"))}
    for plugin in plugins():
        found.update({path.stem: path for path in plugin.tables})
    return found


def ir_brands():
    """Infrared codes by brand. A later brand replaces an earlier one."""
    found = {}
    for path in [HERE / "ir-codes.toml"] + [p for plugin in plugins() for p in plugin.ir_codes]:
        try:
            with path.open("rb") as file:
                found.update(tomllib.load(file))
        except (OSError, tomllib.TOMLDecodeError) as error:
            if path.parent == HERE:
                raise
            next(p for p in plugins() if path in p.ir_codes).problems.append(f"{path.name}: {error}")
    return found
