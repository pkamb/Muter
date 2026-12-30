"""Drives devices that take short commands, over a serial cable or a plain network connection, from a table instead of
code.

Each table in tables/ describes one family of devices: how to connect, what commands look like, and how to read the
replies. TableTV turns a table into a driver. KEYS, below, explains the format. To write one, see
code/AGENTS.md.
"""
import asyncio
import importlib
import re
import time
import tomllib

from parts import POLL, PROBE, Abilities, Driver, Sound, Uncertain
from drivers import net, screen_layout
from drivers.links import NetworkLink, SerialLink

PARITY = {"none": "N", "odd": "O", "even": "E"}
CHECKSUMS = ("none", "sum", "neg-sum", "not-sum", "xor")

# Every key a table can have. Any other is an error, so a typo is caught when the table loads. Defaults are in brackets.
KEYS = {
    # The device
    "": {
        "name", "maker",   # what to call it, and who made it
        "brands",          # other names it was sold under, such as ["marantz"]
        "role",            # tv, audio, or projector [tv]
        "models",          # models it covers
        "years",           # when they were sold, such as "2007–2010"
        "match",           # regular expressions for more model numbers, so list and setup can find the table
        "status",          # tested, documented (from the maker's document), reported (by other projects), or guessed
        "tested",          # for tested: the model, when, and what worked
        "sources",         # where the commands are from
        "cable", "setup",  # which cable to use, and what to turn on first. ./muter list KIND shows these and the notes
        "notes",           # anything unusual
        "fields",          # values for the commands, which the settings can change: id = "01" fills in {id}
        "driver",          # module:Class, for a device that needs some Python too, such as drivers.fujitsu:Fujitsu
        "link", "format", "commands", "queries", "volume", "screen",  # the sections below
        "inputs",          # the command for each input: hdmi1 = "xb 01 90". With an input query: { send = ..., is = ... }.
                           # `is` is the query's value for it
        *screen_layout.KEYS},
    # How to connect
    "link": {
        "kind",            # serial or network [serial]
        "baud", "bits", "parity", "stop",  # [9600, 8, none, 1] parity is none, odd, or even
        "flow",            # none, rtscts, or xonxoff [none]
        "port",            # the TCP port, for network
        "network_port",    # for serial: the TCP port, if the device takes the same commands over the network
        "timeout",         # seconds to wait for a reply [1]
        "gap",             # seconds to leave between commands [0]
        "greeting",        # true if the device sends a line when a connection opens
        "login"},          # lines to send after connecting, such as ["{user}\r", "{password}\r"]
    # What commands and replies look like
    "format": {
        "kind",            # text, or hex for bytes written as "8C 00 06" [text]
        "before", "after",  # what goes around each command, such as "\r"
        "checksum",        # none, sum, neg-sum, not-sum, or xor [none]
        "checksum_from",   # the first byte it covers
        "reply_end",       # how a reply ends: with this text,
        "reply_size",      # or after this many bytes,
        "reply_length",    # or [at, plus]: its length is the byte at `at`, plus `plus`
        "strip",           # characters to remove from replies
        # Regular expressions for replies. {sent} is the command
        "done",            # it did it
        "already",         # it was like that already. With this, Muter can tell that the viewer unmuted
        "refused",         # it can't
        "replies",         # false if it never replies [true]
        "confirms",        # false if its replies don't prove that a command worked, as with most receivers. Muter then
                           # asks whether it's muted [true]
        "chatty",          # true if it also sends lines nobody asked for, as most receivers do
        "session_start", "session_end"},  # lines to send around each command
    # Leave out [commands] for a table that only reports the selected input.
    "commands": {
        "mute_on", "mute_off",  # or, if there's only one that flips:
        "mute_toggle",
        "volume",          # sets the level: "VOL{level:03d}", or {level:02X} in hex
        "volume_up", "volume_down",
        "blank_on", "blank_off",        # the screen off and on, with the sound on
        "messages_on", "messages_off",  # the TV's own on-screen messages
        "power_on", "power_off",
        "message"},        # shows {text} on the screen
    # What to ask. Leave out a question that shows something on the TV. Each is a section with QUERY_KEYS
    "queries": {"mute", "volume", "input", "blank", "power", "backlight", "dim"},
    "volume": {
        "range",           # such as [0, 60]
        "step_time"},      # seconds each step takes
    "screen": {
        "blank",           # what blank_on does: panel (the screen goes off) or video (the picture goes black)
        "dim",             # the command for off, and for any of low, medium, and high. With a dim query, { send, is }
        "backlight",       # the command to set it, with {level}. It needs a backlight query
        "backlight_range"},
    **screen_layout.KEYS,
}
# A query, such as mute = { send = "MU?", reply = '^MU(ON|OFF)$', on = "ON" }
QUERY_KEYS = {
    "send",                # the question
    "reply",               # a regular expression for the reply, with one group around the value
    "on", "off",           # the value that means on; or the one that means off, if any other means on
    "base",                # 16 for a hex number
    "size", "reply_length"}  # as in [format], for a reply that isn't like the others
FLOWS = ("none", "rtscts", "xonxoff")
ROLES = ("tv", "audio", "projector")
STATUSES = ("tested", "documented", "reported", "guessed")


class TableError(ValueError):
    """A table that can't be used. The message says what to fix."""


def load(path):
    """The table in a file, after checking it."""
    try:
        with open(path, "rb") as file:
            table = tomllib.load(file)
    except tomllib.TOMLDecodeError as error:
        raise TableError(f"{path.name}: {error}") from None
    check(table, path.stem)
    return table


def driver(table, kind=""):
    """The driver class for a table: a TableTV, or the class that the table names."""
    base = TableTV
    if "driver" in table:
        module, name = table["driver"].split(":")
        base = getattr(importlib.import_module(module), name)
        if not issubclass(base, TableTV):
            raise TableError(f"{kind}: driver must be a TableTV subclass")
    bases = (screen_layout.ScreenLayout, base) if set(screen_layout.KEYS) & set(table) else (base,)
    return type(base.__name__, bases, {
        "table": table, "kind": kind, "about": table["name"], "maker": table["maker"], "years": table.get("years", ""),
        "role": table.get("role", "tv"), "brands": tuple(b.lower() for b in (table["maker"], *table.get("brands", ()))),
        "match": (*table.get("match", ()), *(f"^{re.escape(model)}$" for model in table.get("models", ()))),
        "status": table.get("status", "guessed"), "tested": table.get("tested", "")})


def check(table, where="table"):
    """Raises TableError, saying what's wrong, if the table can't work."""
    def fail(problem):
        raise TableError(f"{where}: {problem}")

    for section, allowed in KEYS.items():
        part = table.get(section, {}) if section else table
        if not isinstance(part, dict):
            fail(f"[{section}] should be a section")
        unknown = set(part) - allowed
        if unknown:
            fail(f"unknown {'key' if len(unknown) == 1 else 'keys'} {', '.join(sorted(unknown))}"
                 + (f" in [{section}]" if section else "") + f": known ones are {', '.join(sorted(allowed))}")
    for key in ("name", "maker", "link", "format"):
        if key not in table:
            fail(f"needs {key}")
    for key in ("name", "maker"):
        if not isinstance(table[key], str) or not table[key].strip():
            fail(f"{key} must be text")
    for key in ("match", "models", "brands"):
        if key in table and not (isinstance(table[key], list) and all(isinstance(s, str) for s in table[key])):
            fail(f"{key} must be a list of strings")
    for pattern in table.get("match", []):
        try:
            re.compile(pattern, re.IGNORECASE)
        except re.error as error:
            fail(f"invalid model pattern {pattern!r}: {error}")
    if table.get("role", "tv") not in ROLES:
        fail(f"role is one of {', '.join(ROLES)}")
    if table.get("status", "guessed") not in STATUSES:
        fail(f"status is one of {', '.join(STATUSES)}")
    link, form = table["link"], table["format"]
    if link.get("kind", "serial") not in ("serial", "network"):
        fail("[link] kind is serial or network")
    if link.get("kind") == "network" and "port" not in link:
        fail("a network link needs a port")
    if link.get("parity", "none") not in PARITY:
        fail("[link] parity is none, odd, or even")
    if link.get("flow", "none") not in FLOWS:
        fail(f"[link] flow is one of {', '.join(FLOWS)}")
    if not isinstance(table.get("fields", {}), dict):
        fail("[fields] should be a section of values, such as id = \"01\"")
    if "driver" in table and not re.fullmatch(r"[\w.]+:\w+", table["driver"]):
        fail("driver is module:Class, such as drivers.fujitsu:Fujitsu")
    lengths = [form.get("reply_length")] + [q.get("reply_length") for q in table.get("queries", {}).values()
                                            if isinstance(q, dict)]
    if any(n is not None and not (isinstance(n, list) and len(n) == 2 and all(isinstance(i, int) for i in n))
           for n in lengths):
        fail("reply_length is [where, plus]: the reply's length is the byte at where, plus plus")
    if form.get("kind", "text") not in ("text", "hex"):
        fail("[format] kind is text or hex")
    if form.get("checksum", "none") not in CHECKSUMS:
        fail(f"[format] checksum is one of {', '.join(CHECKSUMS)}")
    commands = table.get("commands", {})
    screen = table.get("screen", {})
    if not ({"mute_on", "mute_toggle", "volume", "blank_on"} & commands.keys()
            or {"volume_up", "volume_down"} <= commands.keys()
            or "input" in table.get("queries", {}) or table.get("inputs")
            or screen.get("dim") or screen.get("backlight") or table.get("pip") or table.get("split")):
        fail("needs mute, volume, screen control, or an input query")
    if ("mute_on" in commands) != ("mute_off" in commands):
        fail("mute_on and mute_off go together (or use mute_toggle)")
    if ("blank_on" in commands) != ("blank_off" in commands):
        fail("blank_on and blank_off go together")
    if "volume" in commands and "range" not in table.get("volume", {}):
        fail("a volume command needs [volume] range, such as [0, 100]")
    for name, query in table.get("queries", {}).items():
        if not isinstance(query, dict) or "send" not in query or "reply" not in query:
            fail(f"query {name} needs send and reply")
        if set(query) - QUERY_KEYS:
            fail(f"query {name} has unknown keys {', '.join(sorted(set(query) - QUERY_KEYS))}: known ones are "
                 f"{', '.join(sorted(QUERY_KEYS))}")
        if re.compile(query["reply"]).groups != 1:
            fail(f"query {name}'s reply pattern needs one group, in brackets, around the value")
        if name in ("mute", "blank", "power") and not {"on", "off"} & set(query):
            fail(f"query {name} needs on: the value that means it's on (or off, when any other value does)")
    screen_layout.check(table, fail)
    if "dim" in screen and "off" not in screen["dim"]:
        fail("[screen] dim needs off, for full brightness")
    if "dim" in table.get("queries", {}) and not all(isinstance(v, dict) and "is" in v
                                                     for v in screen.get("dim", {}).values()):
        fail("with a dim query, each [screen] dim level is { send = ..., is = what the query gives for it }")
    if "backlight" in screen and ("backlight_range" not in screen or "backlight" not in table.get("queries", {})):
        fail("[screen] backlight needs backlight_range, and a backlight query so it can be put back")


def checksum(kind, data):
    if kind == "sum":
        return sum(data) & 0xFF
    if kind == "neg-sum":
        return -sum(data) & 0xFF
    if kind == "not-sum":
        return ~sum(data) & 0xFF
    if kind == "xor":
        value = 0
        for byte in data:
            value ^= byte
        return value
    raise ValueError(kind)


def hexed(data):
    return " ".join(f"{byte:02X}" for byte in data)


class TableTV(Driver):
    """A driver made from a table. Its settings are `port` (a serial port or pyserial URL) or `host`, and any values
    that the table's commands use, such as `id`, `user`, and `password`."""
    table = None

    @classmethod
    def takes(cls):
        logs_in = [name for line in cls.table["link"].get("login", []) for name in re.findall(r"{(\w+)}", line)]
        return [*super().takes(), *cls.table.get("fields", {}), *logs_in]

    @classmethod
    def setup(cls, asker, settings):
        link = cls.table["link"]
        if "port" not in settings and "host" not in settings:
            adapter = any(f.how == "serial" for f in asker.found)
            network = link.get("kind") == "network" or link.get("network_port") and asker.choose(
                "Over a serial cable or the network?", ["a serial cable", "the network"], 1 if adapter else 2) == 1
            if network:
                settings["host"] = asker.text(net.NetworkTV.setup_fields["host"])
            else:
                settings["port"] = asker.serial_port()
        return settings

    def __init__(self, port=None, host="", baud=None, name="", program_inputs=(), **fields):
        table = self.table
        link, self.form = table["link"], table["format"]
        self.commands, self.queries = table.get("commands", {}), table.get("queries", {})
        self.unanswered = set()  # questions the device ignored while it answered others
        # Values for the commands, such as {id}: the table's, then those in the settings.
        self.fields = {**table.get("fields", {}), **fields}
        self.program_inputs = net.program_inputs(program_inputs)
        self.gap, self.last_sent = link.get("gap", 0), 0.0
        self.timeout = link.get("timeout", 1)
        self.name = name or f"the {table['name']}"
        network = link.get("kind", "serial") == "network"
        if host and not network and "network_port" not in link:
            raise ValueError(f"{self.name} only supports a serial port with this driver. Remove host and set port.")
        if network or host:
            if not host:
                raise ValueError(f"{self.name} is reached over the network: give its host (IP address or name)")
            login = [self.format_text(line) for line in link.get("login", [])] if fields.get("user") else []
            port = port or (link["port"] if network else link["network_port"])
            self.link = NetworkLink(host, int(port), self.timeout,
                                    link.get("greeting", False), login, self.reply_end or b"\r")
        else:
            if not isinstance(port, str) or not port.strip():
                raise ValueError(f"{self.name} needs a serial port. Set port to the adapter path or run setup.")
            self.requires, self.install = ("pyserial",), '"pyserial>=3.5,<4"'
            self.link = SerialLink(port.strip(),
                                   int(baud or link.get("baud", 9600)), link.get("bits", 8),
                                   PARITY[link.get("parity", "none")], link.get("stop", 1), self.timeout,
                                   flow=link.get("flow", "none"))
        self.abilities = self.work_out_abilities()

    # Reading the table

    @property
    def reply_end(self):
        end = self.form.get("reply_end", "")
        return bytes.fromhex(end) if self.hex else end.encode("latin-1")

    @property
    def hex(self):
        return self.form.get("kind", "text") == "hex"

    def inputs(self):
        """Each input's name, its command, and what the input query answers for it."""
        found = {}
        for name, entry in self.table.get("inputs", {}).items():
            if isinstance(entry, dict):
                found[name] = (entry["send"], str(entry.get("is", "")))
            else:
                found[name] = (entry, "")
        return found

    def work_out_abilities(self):
        table, commands, queries = self.table, self.commands, set(self.queries) - self.unanswered
        replies = self.form.get("replies", True)
        volume = table.get("volume", {})
        if {"mute_on", "mute_off"} <= set(commands):
            mute = "set"
        else:
            mute = "toggle" if "mute_toggle" in commands else ""
        reads_mute = POLL if "mute" in queries else PROBE if mute == "set" and self.form.get("already") and replies \
            else ""
        low, high = volume.get("range", (0, 0))
        sound = Sound(mute=mute, levels=range(low, high + 1) if "volume" in commands else None,
                      steps={"volume_up", "volume_down"} <= set(commands), step_time=volume.get("step_time", 0),
                      reads_mute=reads_mute, reads_volume=POLL if "volume" in queries else "",
                      quiet="messages off" if "messages_off" in commands else "")
        screen_table = table.get("screen", {})
        low, high = screen_table.get("backlight_range", (0, 0))
        screen = dict(blank=screen_table.get("blank", "video") if "blank_on" in commands else "",
                       dim=tuple(k for k in screen_table.get("dim", {}) if k != "off"),
                       backlight=range(low, high + 1) if "backlight" in screen_table else None,
                       inputs=frozenset(self.inputs()), reads=POLL if "input" in queries else "")
        return Abilities(sound=sound, screen=screen, messages_off="messages_off" in commands,
                         knows_playing=bool(self.program_inputs) and "input" in queries,
                         message="message" in commands)

    async def plays_sound(self):
        """Whether it's on one of program_inputs, the inputs that carry the program. On a receiver, that's where the
        TV or cable box is plugged in. While it plays something else, Muter changes the TV's sound instead."""
        if not self.program_inputs or "input" not in self.queries:
            return None
        if "power" in self.queries and not await self.ask_on("power"):
            return False
        value = (await self.ask("input")).lower()
        names = {name for name, (_, code) in self.inputs().items() if str(code).lower() == value}
        return bool(self.program_inputs & (names | {value}))

    # Sending

    def format_text(self, template, **values):
        try:
            return template.format(**{**self.fields, **values})
        except (KeyError, ValueError, IndexError) as error:
            raise ValueError(f"{self.name}: can't fill in {template!r}: {error}") from None

    def frame(self, command, **values):
        """The bytes for a command, and the command as text, to recognize an echo."""
        text = self.format_text(command, **values)
        if not self.hex:
            data = (self.form.get("before", "") + text + self.form.get("after", "")).encode("latin-1")
            return data, text
        body = bytes.fromhex(self.form.get("before", "") + " " + text)
        kind = self.form.get("checksum", "none")
        if kind != "none":
            body += bytes([checksum(kind, body[self.form.get("checksum_from", 0):])])
        data = body + bytes.fromhex(self.form.get("after", ""))
        return data, hexed(data)

    def decode(self, reply):
        if self.hex:
            return hexed(reply)
        return reply.decode("latin-1").strip(self.form.get("strip", "\x02\x03\r\n "))

    async def exchange(self, data, size=0, length=None, reply=None, wait=None):
        if self.gap:
            left = self.last_sent + self.gap - time.monotonic()
            if left > 0:
                await asyncio.sleep(left)
        length = length or self.form.get("reply_length")
        try:
            return await self.link.ask(data, end=self.reply_end, size=size or self.form.get("reply_size", 0),
                                       reply=self.form.get("replies", True) if reply is None else reply, timeout=wait,
                                       length=tuple(length) if length else None)
        finally:
            self.last_sent = time.monotonic()

    async def replies_after(self, first, fits, size=0, length=None):
        """For a chatty device, which also sends lines of its own, as a receiver does when its knob is turned: returns
        the first reply that fits, skipping the rest until the timeout. For others, returns the first reply."""
        reply = self.decode(first)
        if not self.form.get("chatty") or fits(reply):
            return reply
        length = length or self.form.get("reply_length")
        deadline = time.monotonic() + self.link.timeout
        while (left := deadline - time.monotonic()) > 0:
            more = await self.link.more(self.reply_end, size or self.form.get("reply_size", 0), left,
                                        tuple(length) if length else None)
            if not more:
                break
            if fits(self.decode(more)):
                return self.decode(more)
        return reply

    async def session(self, lines):
        """Sends the lines that start or end a session, for TVs that need one around each command. It tries each line
        a few times, since some TVs answer the first with noise."""
        for line in lines:
            data, sent = self.frame(line)
            for attempt in range(3):
                try:
                    reply = await self.exchange(data)
                    if not self.form.get("replies", True) or self.understood(sent, self.decode(reply)) is not None:
                        break
                except OSError:
                    if attempt == 2:
                        raise

    async def send(self, command, wait=None, **values):
        """Sends a command, or a list of them, with numbers for seconds to wait in between. Returns True if the device
        did it, False if it says there was nothing to change, or None if it doesn't say. Raises Uncertain if no reply
        confirms it, or OSError if the device refuses. `wait` is how many seconds to wait for the reply, if not the
        usual."""
        result = None
        await self.session(self.form.get("session_start", []))
        try:
            for part in command if isinstance(command, list) else [command]:
                if isinstance(part, (int, float)):
                    await asyncio.sleep(part)
                    continue
                data, sent = self.frame(part, **values)
                confirms = self.form.get("replies", True) and self.form.get("confirms", True)
                reply = await self.exchange(data, reply=confirms, wait=wait)
                if not confirms:
                    result = None
                    continue
                try:
                    reply = await self.replies_after(reply, lambda text: self.fits(sent, text))
                    result = self.understood(sent, reply)
                except Uncertain:
                    await self.link.close()  # it opens again next time, in case it was unplugged or the TV restarted
                    raise
        finally:
            if self.form.get("session_end"):
                try:
                    await self.session(self.form["session_end"])
                except OSError:
                    pass  # the TV ends a session by itself after a while
        return result

    def fits(self, sent, reply):
        try:
            self.understood(sent, reply)
            return True
        except Uncertain:
            return False
        except OSError:
            return True

    def understood(self, sent, reply):
        def matches(key):
            pattern = self.form.get(key)
            return pattern and re.fullmatch(pattern.replace("{sent}", re.escape(sent)), reply, re.IGNORECASE)

        if matches("refused"):
            raise OSError(f"{self.name} refused {sent} (reply: {reply})")
        if matches("already"):
            return False
        if matches("done") or not self.form.get("done"):
            if reply or not self.form.get("done"):
                return True
        raise Uncertain(f"{self.name} didn't confirm {sent} (reply: {reply or 'none'}). Is it on, and the "
                        f"cable connected?")

    async def ask(self, name):
        """The answer to one of the table's queries, as text."""
        query = self.queries[name]
        data, sent = self.frame(query["send"])
        # Escape the values filled in, so only the chosen zone matches. Leave regex counts such as {2} alone.
        pattern = query["reply"]
        for field in self.table.get("fields", {}):
            pattern = pattern.replace("{" + field + "}", re.escape(str(self.fields[field])))
        match = re.compile(pattern, re.IGNORECASE).search
        try:
            await self.session(self.form.get("session_start", []))
            try:
                first = await self.exchange(data, size=query.get("size", 0), length=query.get("reply_length"))
                reply = await self.replies_after(first, match,
                                                 query.get("size", 0), query.get("reply_length"))
            finally:
                if self.form.get("session_end"):
                    await self.session(self.form["session_end"])
        except Uncertain as error:
            raise OSError(str(error)) from error  # not Uncertain, since a question changes nothing
        found = match(reply)
        if not found:
            raise OSError(f"{self.name} gave no {name} to {sent} (reply: {reply or 'none'})")
        return found.group(1)

    async def ask_number(self, name):
        query = self.queries[name]
        return int(await self.ask(name), query.get("base", 10))

    async def ask_on(self, name):
        query, value = self.queries[name], (await self.ask(name)).lower()
        if "on" in query:
            return value == self.format_text(str(query["on"])).lower()
        return value != self.format_text(str(query["off"])).lower()

    # The driver's commands

    async def set_mute(self, on):
        changed = await self.send(self.commands["mute_on" if on else "mute_off"])
        if changed is None and self.abilities.sound.reads_mute == POLL and await self.get_mute() != on:
            raise Uncertain(f"{self.name} didn't {'mute' if on else 'unmute'}")
        return changed

    async def toggle_mute(self):
        await self.send(self.commands["mute_toggle"])

    async def get_mute(self):
        return await self.ask_on("mute")

    async def set_volume(self, level, quiet=False):
        await self.send(self.commands["volume"], level=level)

    async def get_volume(self):
        level, levels = await self.ask_number("volume"), self.abilities.sound.levels
        if levels and level not in levels:  # a muted TV may answer with a flag instead of a level
            raise OSError(f"{self.name} gave a volume of {level}, outside {levels[0]} to {levels[-1]}")
        return level

    async def step_volume(self, steps, quiet=False):
        command = self.commands["volume_up" if steps > 0 else "volume_down"]
        done = 0
        try:
            for _ in range(abs(steps)):
                if await self.send(command) is False:
                    break  # it won't go any further
                done += 1
                if self.abilities.sound.step_time:
                    await asyncio.sleep(self.abilities.sound.step_time)
        except Uncertain as error:
            raise Uncertain(str(error), steps=(done + 1) * (1 if steps > 0 else -1)) from error
        except OSError as error:
            error.steps = done * (1 if steps > 0 else -1)
            raise
        return done * (1 if steps > 0 else -1)

    async def set_blank(self, on):
        await self.send(self.commands["blank_on" if on else "blank_off"])

    async def get_blank(self):
        return await self.ask_on("blank") if "blank" in self.queries else None

    async def set_dim(self, level):
        entry = self.table["screen"]["dim"][level or "off"]
        await self.send(entry["send"] if isinstance(entry, dict) else entry)

    async def get_dim(self):
        if "dim" in self.queries:
            value = (await self.ask("dim")).lower()
            for name, entry in self.table["screen"]["dim"].items():
                if str(entry["is"]).lower() == value:
                    return None if name == "off" else name
        return None

    async def set_backlight(self, level):
        await self.send(self.table["screen"]["backlight"], level=level)

    async def get_backlight(self):
        return await self.ask_number("backlight")

    async def set_input(self, source):
        await self.send(self.inputs()[source][0])

    @property
    def reports_input(self):
        return "input" in self.queries

    async def get_input(self):
        if "input" not in self.queries:
            raise NotImplementedError
        if self.only_input and "power" in self.queries and not await self.ask_on("power"):
            return ""  # a receiver in standby may still report its last input
        value = (await self.ask("input")).lower()
        for name, (_, code) in self.inputs().items():
            if code.lower() == value:
                return name
        return value

    async def set_messages(self, on):
        await self.send(self.commands["messages_on" if on else "messages_off"])

    async def show_message(self, text):
        await self.send(self.commands["message"], text=text)

    async def probe(self):
        """Run the table's queries. With no queries this sends nothing. If none get an answer, the device
        may be off, so keep all advertised abilities."""
        failed = set()
        for name in self.queries:
            try:
                await self.ask(name)
            except OSError:
                failed.add(name)
        self.unanswered = failed if failed != set(self.queries) else set()
        self.abilities = self.work_out_abilities()
        return self.abilities

    async def run(self):
        try:
            await asyncio.Event().wait()
        finally:
            await self.link.close()

    async def close(self):
        await self.link.close()
