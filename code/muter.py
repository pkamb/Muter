# SPDX-License-Identifier: GPL-3.0-or-later
"""Mute TV commercials and restore the sound when the program returns.

./muter [COMMAND] [NAME=VALUE ...]

Install
  install            Create .venv and install the core Python packages. Speaker services are separate

Inspect locally
  list [WORDS]       Search by brand, model, or kind. Use an exact kind for setup notes, e.g. list denon
  plugins            List loaded plug-ins and errors
  plan               Preview settings without contacting devices or opening an audio input
  version            Show which version of Muter this is

Set up equipment
  find [cec]         Discover devices on the network and list local ports and sound cards. Add cec to poll HDMI
  setup              Discover devices and write settings.toml interactively
  pair               Pair all configured parts that support pairing. Returns an error if any fail
  check              Query devices. Watch for access prompts or a source change on HDMI-CEC
  listen [FILE.wav]  Show live levels and decisions without muting. With a WAV file, show changes in decision
  try [SECONDS]      Check audio, apply your break settings, then restore. Respects only_input but ignores app filters
                     Default 10 s. Use at least 6 s to test audio
  key                Identify a remote button for [[control]]
  card               Display the break card on this computer
  send NAME          Send a named command, input, or infrared code to the first device. No automatic restore
  send --raw COMMAND Send a device command or remote key directly. Verify it in the device manual first

Run
  (no command)       Start Muter. Ctrl-C stops it and tries to restore sound and picture

Control a running copy from a second terminal
  on, off, toggle    Enable or disable detection. The audio input stays open
  show               Restore sound and picture for the rest of this break
  hide               Apply break settings until show. Respects only_input but ignores app filters
  flip               Switch between hide and show
  status             Show current state and any available program details
  set NAME=VALUE     Change sound, screen, or app settings until restart, e.g. set sound=mute

For a one-time override, try plan sound=lower lower=50%. See settings/settings.example.toml for options.
"""
import asyncio
import inspect
import logging
import sys
import tempfile
import threading
import time
import wave
from contextlib import nullcontext
from datetime import timedelta
from functools import partial
from pathlib import Path
from textwrap import indent

import numpy as np

import commands
import plugins
import settings as settings_file
import tryout
from controls import command_line
from loop import Muter
from parts import Second, Status
from paths import settings_path
from process import only_one
from audio_input import decibels
from state import State
from wizard import setup, toml_section

log = logging.getLogger("muter")

VERSION = "1.0.0"  # Muter version
LOUDEST = 32700  # samples this close to the limit were probably clipped

def recorded(path):
    """Each second of a .wav file."""
    with wave.open(path, "rb") as recording:
        if recording.getparams()[:3] != (2, 2, 48000):
            raise ValueError(f"{path} needs to be a 48 kHz, 16-bit stereo .wav file")
        while len(chunk := recording.readframes(48000)) == 48000 * 4:
            yield np.frombuffer(chunk, np.int16)


def listen(config, path=None):
    """Prints what Muter hears, and what it makes of it. What the detector learns here isn't kept."""
    audio_input, shown = None if path else config.make_audio_input(), None
    if audio_input:
        print(f"Waiting for sound from {audio_input.name}. Press Ctrl-C to stop. {audio_input.hint}".strip(),
              flush=True)
    with tempfile.TemporaryDirectory() as folder:
        detector = config.make_detector(Path(folder))
        streams = audio_input.streams if audio_input else 0
        for second, samples in enumerate(audio_input.seconds() if audio_input else recorded(path), 1):
            about = (audio_input.program, audio_input.stereo, audio_input.hiss) if audio_input else ()
            if audio_input and samples is None and streams != audio_input.streams:
                verdict = detector.restarted()
            else:
                verdict = detector.hear(samples if samples is None else Second(samples, *about))
            if audio_input:
                streams = audio_input.streams
            made = f"{'AD' if verdict.ad else 'show'}" + (f" ({verdict.why})" if verdict.why else "")
            if samples is None:
                print("stopped", flush=True)
            elif audio_input:
                level = decibels(samples)
                loud = "  too loud" if np.abs(np.asarray(samples, dtype=int)).max() >= LOUDEST else ""
                print(f"{time.strftime('%H:%M:%S')} {level:6.1f} dB  {'#' * int((level + 100) / 2):50} {made}{loud}",
                      flush=True)
            elif verdict.ad != shown:
                print(f"{timedelta(seconds=second)}  {made}")
            shown = verdict.ad


def show_card(card):
    """Shows Muter's own card, as in a break, until Ctrl-C."""
    print("Showing the card on the Raspberry Pi's video output. Ctrl-C stops it.", flush=True)
    try:
        card.changed(Status(on=True, hiding=True))
        threading.Event().wait()
    finally:
        card.close()


def show_list(words):
    """Prints everything the settings can choose, or only what matches a model number, a kind, or some words."""
    words = " ".join(words)
    exact = [(section, plugins.find(section, words)) for section in plugins.BUILT_IN
             if section != "voter" and words in plugins.known(section)]
    fits = [] if exact or not words else plugins.suggest(words)
    if fits:
        show_kinds(f"For {words}", fits)
        show_kinds("If those don't work", plugins.general())
        return
    shown = False
    source = {part: plugin.name for plugin in plugins.plugins() for part in plugin.parts}
    source |= {path.stem: plugin.name for plugin in plugins.plugins() for path in plugin.tables}
    voters = getattr(plugins.find("detector", plugins.USUAL["detector"]), "VOTERS", None)
    for section in plugins.BUILT_IN:
        rows = []
        for kind in plugins.known(section):
            part = plugins.find(section, kind)
            maker, years = getattr(part, "maker", ""), getattr(part, "years", "")  # only tables have these
            state = part.status
            if section == "voter" and voters is not None:
                state = "on" if kind in voters else "off"
            sure = state + (f", plug-in ({source[part if part in source else kind]})"
                            if part in source or kind in source else "")
            rows.append((maker or "~", f"{kind:28} {f'{maker}: ' if maker else ''}{part.about}"
                                       f"{f' ({years})' if years else ''}  [{sure}]"))
        if section == "device":
            rows += [("~ir", f"{f'ir brand={brand}':28} {codes.get('about', '')}  [ir codes]")
                     for brand, codes in plugins.ir_brands().items()]
        named = (section, section + "s")  # "list voter" shows them all
        rows = [row for _, row in sorted(rows) if all(w in named or w in row.lower() for w in words.lower().split())]
        if rows:
            shown = True
            where = plugins.heading(section)
            if section == "voter" and voters is not None:
                where = "extra_voters or without_voters, under [detector]"
            print(f"\nFor {where}:", *rows, sep="\n")
    if not shown:
        print(f"Nothing in Muter names {words}.")
        show_kinds("If it has one of these built in", plugins.general(many_brands=True))
        show_kinds("For most devices", plugins.general())
    for section, part in exact:
        options = part.takes()
        if section == "detector":
            options = [name for name in options if name != "data_dir"]  # supplied by Settings.make_detector
        print(f"\n--- {plugins.heading(section)} kind = \"{words}\" ---\n\n{explain(part)}\n\n"
              f"Its settings: {', '.join(options) or 'none'}")


def show_kinds(title, kinds):
    drivers = plugins.devices()
    print(f"\n{title}:", *(f"{kind:28} {drivers[kind].about}  [{drivers[kind].status}]" for kind in kinds), sep="\n")


def explain(part):
    """How to set up one part, from its table, or from the top of its file."""
    table = getattr(part, "table", None)
    if table:
        details = [f"{key.capitalize()}: {table[key].strip()}" for key in ("cable", "setup", "notes") if key in table]
    else:
        details = [inspect.getdoc(sys.modules[part.__module__]) or part.about]
    if part.tested:
        details.append(f"Tested: {part.tested}")
    return "\n\n".join(details) or part.about


async def send(tv, command, *, raw=False):
    device = tv.devices[0]
    table = getattr(device, "table", None)
    if table is None and not hasattr(device, "press"):
        raise ValueError(f"{device.name} doesn't support ./muter send")
    if not raw:
        if table is not None:
            named = table.get("commands", {}).get(command) or table.get("inputs", {}).get(command)
            if named is None:
                raise ValueError(f"Unknown command or input {command!r} for {device.name}")
            command = named["send"] if isinstance(named, dict) else named
        elif command not in getattr(device, "codes", {}):
            raise ValueError(f"Unknown key {command!r} for {device.name}. Use --raw only for a verified remote key.")
    try:
        if table is None:
            await device.press(command)
            print(f"sent {command}")
            return
        reply = await device.send(command)
        print(f"sent {command}: {'done' if reply else 'nothing to change' if reply is False else 'sent'}")
    finally:
        await device.close()


async def find(use_cec):
    from drivers import discover
    print("Looking for a few seconds...")
    found = await discover.everything(use_cec=use_cec)
    from audio_input import line
    cards = line.cards()
    if cards:
        print("\nSound cards, for an audio cable from the TV:")
        for card, about in cards:
            print(f"  {about}{' (one channel, not stereo)' if line.channels(card) == 1 else ''}")
            print(indent(toml_section("[audio_input]", {"kind": "line", "card": card}), "    "))
    if not found:
        print("Found nothing. Devices that are off, on another network, or with network control turned off don't "
              "answer; ./muter setup asks about them instead.")
    roles = {"tv": "TVs", "audio": "Receivers, soundbars, and speakers", "projector": "Projectors",
             "box": "Streamers and boxes", "bridge": "Bridges", "": "Other"}
    for role, title in roles.items():
        group = [f for f in found if f.role == role]
        if group:
            print(f"\n{title}:")
        for item in group:
            where = f" at {item.host}" if item.host else ""
            print(f"  {item.name}{where} ({item.how})")
            if item.kind:
                print(indent(toml_section("[[device]]", item.device()), "    "))
            if item.note:
                print(f"    # {item.note}")


def show_plugins():
    found = plugins.plugins()
    if not found:
        print("No plug-ins. Muter looks in: " + ", ".join(str(f) for f in plugins.folders())
              + ", and installed packages with a muter.plugins entry point")
    for plugin in found:
        added = [f"{plugins.heading(part.section)} {part.kind}" for part in plugin.parts]
        added += [f"[[device]] {path.stem}" for path in plugin.tables] + ["infrared codes"] * bool(plugin.ir_codes)
        print(f"{plugin.name} ({plugin.where}): {', '.join(added) or 'nothing'}")
        for problem in plugin.problems:
            print(f"  problem: {problem}")


def run():
    logging.basicConfig(format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    log.setLevel(logging.INFO)
    args = sys.argv[1:]
    action = args.pop(0) if args and "=" not in args[0] else "run"
    try:
        if action == "run":
            log.info("Muter %s", VERSION)
        if action in ("run", "plan", "check"):
            config = settings_file.read(overrides=args)
            audio_input = config.make_audio_input()
            controls = config.make_controls(audio_input)
            on_off = config.make_on_off(audio_input)
            if action in ("plan", "check"):
                with tempfile.TemporaryDirectory() as folder:
                    detector = config.make_detector(Path(folder))
                    state = State(on_off, config.include_apps, config.exclude_apps)
                    tv = config.tv()
                    if action == "plan":
                        tryout.preview(tv, audio_input, controls, state, detector)
                    else:
                        asyncio.run(tryout.check(tv, audio_input, controls, state, detector))
                return
            plugins.find("detector", config.detector.get("kind", plugins.USUAL["detector"]))
            with only_one(config.data_dir):  # before config.tv() reads what was left changed
                asyncio.run(Muter(config.tv(), audio_input, config.make_detector, controls=controls, on_off=on_off,
                                  include_apps=config.include_apps, exclude_apps=config.exclude_apps,
                                  reread=partial(settings_file.change, args)).run())
        elif action == "try":
            config = settings_file.read(overrides=[a for a in args if "=" in a])
            seconds = settings_file.seconds(next((a for a in args if "=" not in a), 10), "The length of the break")
            with only_one(config.data_dir):
                asyncio.run(tryout.try_break(config.tv(), seconds, config.make_audio_input()))
        elif action == "listen":
            path = next((a for a in args if "=" not in a), None)
            config = settings_file.read(overrides=[a for a in args if "=" in a])
            with nullcontext() if path else only_one(config.data_dir):  # two programs would each get part of the sound
                listen(config, path)
        elif action == "card":
            show_card(settings_file.read(overrides=args).make_card())
        elif action == "list":
            show_list(args)
        elif action == "plugins":
            show_plugins()
        elif action == "find":
            asyncio.run(find("cec" in args))
        elif action == "setup":
            asyncio.run(setup(settings_path()))
        elif action == "pair":
            config = settings_file.read(overrides=args)
            audio_input = config.make_audio_input()
            things = tryout.pairs(audio_input, config.make_controls(audio_input), config.drivers())
            asyncio.run(tryout.pair(things))
        elif action in commands.WORDS:
            command = " ".join([action, *args])
            commands.check(command)
            try:
                print(command_line.ask(command))
            except OSError:
                sys.exit("Muter isn't running. To start it: systemctl --user start muter, or "
                         "./muter")
        elif action == "key":
            from controls import key
            key.show()
        elif action == "send":
            raw = args[:1] == ["--raw"]
            command = " ".join(args[1:] if raw else args)
            if not command.strip():
                sys.exit("Usage: ./muter send NAME or ./muter send --raw COMMAND")
            asyncio.run(send(settings_file.read().tv(), command, raw=raw))
        elif action in ("help", "-h", "--help"):
            print(__doc__)
        elif action in ("version", "--version"):
            print(f"Muter {VERSION}")
        else:
            sys.exit(f"There's no command {action}. ./muter help lists them all")
    except (ValueError, ImportError, OSError) as error:
        sys.exit(str(error) or repr(error))
    except EOFError:
        sys.exit("This asks questions, so run it in a terminal where you can type. Or, to set up Muter without that, "
                 "copy settings.example.toml to settings.toml in the settings folder, and change it")
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    run()
