"""./muter setup: finds devices, asks a few questions, and writes settings.toml.

It searches the network. HDMI-CEC polls, pairing, and the test break each need a separate yes.
"""
import asyncio
import json
import shutil
from dataclasses import replace
from pathlib import Path

import plugins
import tryout
from asker import Asker
from drivers import discover
from parts import PROBE, word_list
from paths import write_private
from process import only_one
from settings import Settings, read
from tv import TV

SOUND_OUT = ["the TV's own speakers", "a soundbar", "a receiver or amplifier, with its own speakers",
             "speakers or headphones plugged into the TV", "HomePods or other speakers that Apple TV plays to",
             "something else"]
# What makes the sound, if it isn't the TV, and the roles to look for
OWN_SOUND = {1: ("the soundbar", {"audio", ""}), 2: ("the receiver", {"audio", ""}), 4: ("the Apple TV", {"box"}),
             5: ("the device that makes the sound", {"audio", ""})}
HOMEPODS = 4
VOLUME_REMOTE = ["the TV's remote", "the soundbar's or receiver's remote", "the cable or satellite box's remote",
                 "a streaming box's remote (Apple TV, Roku, Fire TV, Google TV...)"]
SOUNDS = [("mute", "mute it"), ("lower", "turn it down"), ("keep", "leave it")]
SCREEN_CHOICES = [("keep", "leave it"), ("blank", "turn the screen off, sound on"), ("dim", "dim it"),
                  ("switch", "switch the TV to Muter's picture"),
                  ("art", "show art, on Samsung Frame"), ("pip", "the ad in a small picture, Muter's big"),
                  ("split", "the ad beside Muter's picture")]


def toml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k} = {toml_value(v)}" for k, v in value.items()) + " }"
    return json.dumps(str(value), ensure_ascii=False)


def toml_section(header, values):
    """One settings block, for both setup and find."""
    lines = [header]
    if comment := values.get("#"):
        lines.append(f"# {comment}")
    lines += [f"{name} = {toml_value(value)}" for name, value in values.items() if name != "#"]
    return "\n".join(lines)


def toml_text(top, sections, devices, notes=()):
    """The text of settings.toml: top-level settings, then the [section]s, then a [[device]] for each device."""
    lines = ["# Written by ./muter setup. settings.example.toml explains them all.", ""]
    lines += [f"# {note}" for note in notes] + ([""] if notes else [])
    lines += [f"{name} = {toml_value(value)}" for name, value in top.items() if not isinstance(value, dict)]
    for section, values in {**{n: v for n, v in top.items() if isinstance(v, dict)}, **sections}.items():
        lines += ["", toml_section(f"[{section}]", values)]
    for device in devices:
        lines += ["", toml_section("[[device]]", device)]
    return "\n".join(lines) + "\n"


class Wizard(Asker):
    """The questions about connections and preferences. Each part asks its own (Part.setup)."""
    knows_program = False  # whether a device can report what's on

    # Choosing a part

    def part(self, section, kind, settings=()):
        """The part's settings, after asking for what it needs, or None to leave it out."""
        part = plugins.find(section, kind)
        if lacking := plugins.needs(part):
            self.note(lacking)
        if section == "device":
            self.note(f"./muter list {kind}    Check what to connect or enable on this device.")
        settings = part.setup(self, dict(settings))
        return None if settings is None else {"kind": kind, **settings}

    def pick(self, what, roles):
        """A [[device]] for the TV, soundbar, or receiver, from the search or by asking."""
        candidates = [f for f in self.found if f.role in roles and f.how != "serial"]
        if candidates:
            options = []
            for found in candidates:
                address = f", {found.host}" if found.host else ""
                detail = f" [{plugins.find('device', found.kind).status}]" if found.kind else f": {found.note}"
                options.append(f"{found.name} ({found.how}{address}){detail}")
            options.append("It isn't listed")
            index = self.choose(f"Which is {what}?", options, default=1 if len(candidates) == 1 else None)
            if index < len(candidates):
                found = candidates[index]
                if found.kind:
                    if found.note:
                        self.say(f"Note: {found.note}")
                    return self.part("device", found.kind, found.settings)
                self.say(found.note)
                return self.by_model(what, roles, found.name)
        return self.by_model(what, roles)

    def by_model(self, what, roles=(), model=""):
        """A [[device]] by its model number or brand, for one the search didn't find or doesn't know."""
        drivers = plugins.devices(roles)
        while model := model or self.text(f"\n{what[0].upper() + what[1:]}'s brand and model number (Enter to skip)"):
            kinds = plugins.suggest(model, roles)
            if any(f.how == "serial" for f in self.found):  # with a serial adapter plugged in, offer those first
                kinds.sort(key=lambda kind: kind not in plugins.table_files())
            kinds = (kinds or plugins.general(roles, many_brands=True)) + plugins.general(roles)
            options = [(words, kind, settings) for kind in kinds for words, settings in
                       drivers[kind].offers(model) or [(f"{kind}: {drivers[kind].about}", {})]]
            labels = [f"{words} [{drivers[kind].status}]" for words, kind, _ in options]
            labels.append("Try another brand or model number")
            index = self.choose(f"How should Muter reach {what}?", labels, default=None)
            if index < len(options):
                _, kind, settings = options[index]
                return self.part("device", kind, settings)
            model = ""
        return None

    # The questions

    def app_source(self, devices):
        """Offers a separate device to report the app, however Muter hears the sound."""
        choices = []
        for found in self.found:
            if not found.kind or any(d["kind"] == found.kind and d.get("host") == found.settings.get("host")
                                     for d in devices):
                continue
            try:
                # Check what the driver says it can do, without contacting the device or needing its library yet.
                driver = plugins.find("device", found.kind)(**found.settings)
            except (ImportError, TypeError, ValueError):
                continue
            if driver.abilities.knows_program:
                choices.append(found)
        if not choices:
            return None
        default = "Use the device already selected" if self.knows_program else "Set this up later"
        labels = [f"{f.name} ({f.kind}, {f.host}) [{plugins.find('device', f.kind).status}]" for f in choices]
        index = self.choose("Which device runs those apps?", [default, *labels])
        if index:
            found = choices[index - 1]
            return self.part("device", found.kind, found.settings)

    def apps(self, devices):
        """The [apps] section and, if needed, a device that reports the current app."""
        where = self.choose("Which apps should Muter hide ads in?",
                            ["every app", "only some, such as YouTube TV", "every app but some, such as Netflix or Plex"])
        if not where:
            return {}
        names = self.text("Which, by their names on the screen, with commas between them")
        names = [name.strip() for name in names.split(",") if name.strip()]
        if not names:
            return {}
        if source := self.app_source(devices):
            # The TV's own app name could contradict the chosen device, so the TV doesn't report it.
            for device in devices:
                device["jobs"] = [job for job in device.get("jobs", ["sound", "screen"]) if job != "program"]
            devices.append({"#": "it only says which app is playing", **source, "jobs": ["program"]})
        elif not self.knows_program:
            effect = "never mute" if where == 1 else "hide ads in all of them"
            problem = (f"None of these devices says which app is playing, so with this list, Muter would {effect}. "
                       "Apple TV, Roku, LG, Vizio, Google TV, and Home Assistant can say (HARDWARE.md)")
            self.say(problem)
            if self.yes("Leave the list out for now?"):
                return {}
            self.note(problem)
        return {"apps": {"include" if where == 1 else "exclude": names}}

    def audio_input(self):
        """The [audio_input] section: how Muter hears the TV."""
        kinds = list(plugins.known("audio_input"))
        inputs = [plugins.find("audio_input", kind) for kind in kinds]
        options = [f"{part.about or part.kind} [{part.status}]" for part in inputs]
        self.say("AirPlay and Bluetooth need a separate speaker service. Setup doesn't install or enable one.")
        choice = self.choose("How will Muter hear the TV?", options, default=None)
        return self.part("audio_input", kinds[choice])

    def restrict_input(self, devices, units):
        """Only the device that switches sources can tell us when the box is on screen."""
        readers = [(device, unit) for device, unit in zip(devices, units) if unit.reports_input]
        if not readers:
            return
        choices = ["I'll turn detection on and off myself"] + [unit.name for _, unit in readers]
        which = self.choose("Which device selects the input you watch the box on?", choices)
        if not which:
            return
        device, unit = readers[which - 1]
        source = self.text("Input name, such as hdmi1 or SAT/CBL (Enter for manual control)")
        if source:
            device["only_input"] = unit.only_input = source

    def turning_on(self, audio_input, *, separate=False, only_input=""):
        """Choose [on_off] and an optional [control] for detection."""
        self.say("\nMuter can keep running with ad detection off.")
        controls = {kind: plugins.find("control", kind) for kind in plugins.known("control")}
        speaker = plugins.find("audio_input", audio_input["kind"]).speaker
        manual = separate and not only_input
        if manual:
            self.note("Turn detection off before switching away from the box. Check that the sound is back.")
            self.say("The box can keep playing, so turn detection off when you switch to another input.")
        if only_input:
            self.say(f"Detection must be on and the selected input must match {only_input}.")
        choices = {}
        if speaker:
            self.say("If the TV reconnects automatically, a separate control can keep detection off until you want it.")
            choices[""] = "choosing Muter as a speaker"
        for kind, control in controls.items():
            if (speaker or manual) and hasattr(control, "hears"):
                continue
            choices[kind] = f"{control.about or kind} [{control.status}]"
        choices[None] = "only commands on this computer, such as ./muter on"
        default = 1 if speaker and not manual else len(choices)
        if not speaker and not manual:
            choices["always"] = (f"automatically whenever the input is {only_input}" if only_input else
                                 "nothing: always on, though it will sometimes mute a film or show with no ads")
        how = list(choices)[self.choose("What will turn detection on?", list(choices.values()), default)]
        if how == "always":
            return {"on_off": {"turn_on": "always"}}
        if how == "":
            return {}  # The audio input already turns detection on.
        control = how and self.part("control", how)
        sections = {"control": control} if control else {}
        if speaker:
            if manual or not control or not self.yes("Should choosing the speaker also turn detection on?", True):
                sections["on_off"] = {"turn_on": "control"}
        return sections

    def screen(self, device):
        """The [screen] section, or None to leave the screen alone. It goes by what the driver says, since setup never
        tests a screen change on the TV."""
        from screen import can_do
        can = can_do(device)
        art, others = "art" in can.inputs, can.inputs - {"art"}
        inputs = {"switch": others if can.reads or len(others) > 1 else (), "art": others if art else (),
                  "pip": can.pip and can.pip.shows, "split": can.split and can.split.shows}
        supported = {"keep": True, "blank": can.blank, "dim": can.dim or can.backlight, **inputs}
        choices = [(kind, label) for kind, label in SCREEN_CHOICES
                   if supported[kind] and not (device.only_input and kind in inputs)]
        if len(choices) == 1:
            return None
        kind, _ = choices[self.choose("Optional screen effects (start with the picture unchanged)",
                                      [label for _, label in choices])]
        if kind == "keep":
            return None
        section = {"kind": kind}
        if kind in inputs:
            sources = sorted(inputs[kind])
            if kind == "art":
                section = {"kind": "switch", "show": "art"}
            else:
                section["muter_input"] = sources[self.choose("Which input shows Muter's picture?", sources)]
            if section["kind"] == "switch" and not can.reads:
                back = [name for name in sources if name != section.get("muter_input")]
                section["usual_input"] = back[self.choose("Which input should Muter return to?", back)]
        return section

    def run(self, separate=False):
        out = self.choose("Where does the TV's sound come out?", SOUND_OUT)
        remote = None
        if out != HOMEPODS:
            remote = self.choose("Which remote do you use to change the volume?", VOLUME_REMOTE)
        devices = []
        if out in OWN_SOUND:
            what, roles = OWN_SOUND[out]
            audio = self.pick(what, roles)
            if audio:
                audio["jobs"] = ["sound", "program"] if out == HOMEPODS else ["sound"]
                audio["#"] = f"{what[4:]}: it plays the sound, so Muter changes the sound here"
                devices.append(audio)
            elif self.yes(f"Have you checked that muting the TV itself silences {what}?"):
                self.note(f"Check that Muter's TV command also silences {what} during a test break.")
            else:
                self.say(f"First choose a way to control {what}. If it isn't listed, HDMI-CEC, infrared, or Home "
                         "Assistant may work (HARDWARE.md). No settings changed.")
                return {}, None
        if remote == 2:
            self.note("A cable or satellite box's remote sends the TV's or soundbar's own volume codes, so "
                              "Muter controls that device itself")
        if out == 3:
            self.note("With speakers or headphones on the TV's analog output, set that output to Variable "
                              "in the TV's sound menu, so muting the TV mutes them")
        if self.yes("\nDoes anyone listen through wireless headphones or a hearing-aid streamer at the same time?"):
            self.note("Headphones or a hearing-aid streamer on optical may keep playing during TV mute. "
                      "Check with whoever uses them, and keep Muter's own audio feed active (HARDWARE.md)")
        tv = None
        if not devices or self.yes("\nAdd the TV too? It can help check the selected input, report apps, "
                                   "or change the picture"):
            tv = self.pick("the TV", {"tv", "projector", ""})
        if tv:
            # The TV's separate mute commands must not win over the chosen soundbar, even if that can only flip mute.
            if devices:
                tv["jobs"] = ["screen"] if out == HOMEPODS else ["screen", "program"]
            tv["#"] = "the TV"
            devices.append(tv)
        top = {}
        sound = SOUNDS[self.choose("In ads, what should Muter do to the sound?", [s[1] for s in SOUNDS])][0]
        top["sound"] = sound
        if sound == "lower":
            top["lower"] = self.text("How much: such as 10 steps, 50%, or to 20%", "10 steps")
        try:
            config = Settings(devices=devices)
            units = config.drivers(check_packages=False)
        except (ImportError, ValueError) as error:
            self.note(str(error))
            return top, devices
        for unit in units:
            if missing := plugins.needs(unit):
                self.note(missing)
        self.knows_program = any(unit.abilities.knows_program and "program" in unit.jobs for unit in units)
        if separate:
            self.restrict_input(devices, units)
        if tv and units[-1].abilities.screen and (section := self.screen(units[-1])):
            top["screen"] = section
        if units and sound != "keep":
            try:
                unit = TV(units, replace(config.wanted, sound=sound, lower=top.get("lower", config.wanted.lower)))
            except ValueError as error:
                self.say(f"{error} No settings changed.")
                return {}, None
            if unit.sound and unit.sound[1] == "blind" and unit.sound[0].abilities.sound.reads_volume == PROBE:
                self.note("Run ./muter check to see whether the device reports mute. If it "
                          "doesn't, use ./muter show during a break, not the remote")
            elif unit.sound and unit.sound[1] == "blind":
                self.say("This device only toggles mute. Using the remote during ads can leave the show muted.")
                if not self.yes("Use this toggle anyway?"):
                    self.say("Setup cancelled. No settings changed.")
                    return {}, None
        return top, devices

    def save(self, path, top, devices, sections=None):
        path = Path(path)
        if path.exists():
            if not self.yes(f"\n{path} already exists. Replace it? (The old one is kept as {path.name}.bak)"):
                self.say("Nothing written.")
                return False
            write_private(path.with_name(path.name + ".bak"), path.read_bytes())
        write_private(path, toml_text(top, sections or {}, devices, self.notes).encode())
        self.say(f"\nWrote {path}.")
        return True

    def checklist(self, config, *, pair=True, hint=""):
        steps = ["./muter plan    Fix any settings or package errors before continuing.", *self.notes]
        if pair:
            steps.append("./muter pair    Pair devices and controls that need it.")
        source = next((d["only_input"] for d in config.devices if d.get("only_input")), "")
        if source:
            steps.append(f"./muter check   Expect 'matched' on {source}, 'waiting' on other inputs and in standby.")
        else:
            steps.append("./muter check   Check that the devices answer.")
        play = f"{hint} Play steady speech." if hint else "Play steady speech."
        steps += [f"./muter listen  {play} Stop with Ctrl-C.",
                  "./muter try 15  Start unmuted. Check that sound and picture return and Muter still hears audio.",
                  "./muter         Start Muter. Use ./muter status in another terminal."]
        self.say("\nNext steps (SETUP.md)")
        for number, step in enumerate(steps, 1):
            self.say(f"  {number}. {step}")


async def setup(path, ask=input):
    use_cec = False
    if shutil.which("cec-ctl") and (ports := discover.cec_ports()):
        use_cec = Wizard(ask).yes(f"Also look over HDMI-CEC? This sends polls on {', '.join(ports)}")
    print("Looking for devices for a few seconds...")
    found = await discover.everything(use_cec=use_cec)
    wizard = Wizard(lambda question: ask(question), found=found)

    def questions():
        audio_input = wizard.audio_input()
        separate = wizard.yes("Can Muter still hear a box after you switch to another input? Say yes if unsure.")
        top, devices = wizard.run(separate)
        if not devices:
            return top, devices, {}
        only_input = next((d["only_input"] for d in devices if "only_input" in d), "")
        sections = {"audio_input": audio_input} | wizard.apps(devices)
        sections.update(wizard.turning_on(audio_input, separate=separate, only_input=only_input))
        return top, devices, sections

    try:
        name = read(path).name  # the speaker may have it already
    except ValueError:
        name = Settings.name
    top, devices, sections = await asyncio.to_thread(questions)
    if devices is None:
        return False
    if not devices:
        print("No devices chosen, so nothing written. ./muter list shows every kind.")
        return False
    if not wizard.save(path, ({"name": name} if name != Settings.name else {}) | top, devices, sections):
        return False

    def yes(question):
        return asyncio.to_thread(wizard.yes, question)

    config = read(path)
    try:
        audio_input = config.make_audio_input()
        controls = config.make_controls(audio_input)
        things = tryout.pairs(audio_input, controls, config.drivers())
        activation = config.make_on_off(audio_input)
    except (ImportError, ValueError) as error:
        wizard.note(str(error))
        wizard.checklist(config)
        return True
    wizard.checklist(config, pair=bool(things), hint=audio_input.hint)
    print(activation.describe([control.how for control in controls]))
    print("\nPress Enter to leave pairing and testing for later. Only continue if the equipment is ready.")
    if things and await yes(f"\nPair with {word_list([thing.name for thing in things])} now?"):
        await tryout.pair(things)
    print("This test ignores app filters. Verify any input restriction with ./muter check first.")
    print(f"Start unmuted and play a show with steady sound. {audio_input.hint}".strip())
    if await yes("\nTry a 7-second break and check that Muter keeps hearing the show?"):
        with only_one(config.data_dir):
            await tryout.try_break(config.tv(), 7, audio_input)
        if not await yes("Did the sound change, and come back?"):
            raise OSError("Check the sound with the remote first. Then run ./muter check "
                          "to see what each device answered.")
    return True


__all__ = ["Wizard", "setup", "toml_section", "toml_text"]
