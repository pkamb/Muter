"""Finds TVs, receivers, soundbars, and other devices, for ./muter find and setup. It runs only then: while Muter runs,
it contacts only the devices in its settings.

It asks on the network with SSDP, mDNS, and eISCP, and on HDMI-CEC only if told to. Serial ports are only listed.
discovery.toml says what each answer means, and plug-ins can add to it.
"""
import asyncio
import glob
import os
import random
import re
import socket
import struct
import tomllib
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from xml.etree import ElementTree

from drivers.links import cec_address, cec_ctl
from drivers.net import http

SSDP = ("239.255.255.250", 1900)
MDNS = ("224.0.0.251", 5353)
ISCP_PORT = 60128
ISCP_SEARCH = b"ISCP\0\0\0\x10\0\0\0\x0b\1\0\0\0!xECNQSTN\r\n"  # asks every receiver for its model
TABLE = Path(__file__).with_name("discovery.toml")
CEC_NAMES = {0: "TV", 1: "Recorder", 2: "Recorder", 3: "Tuner", 4: "Player", 5: "Audio System", 6: "Tuner",
             7: "Tuner", 8: "Player", 9: "Recorder", 10: "Tuner", 11: "Player", 14: "Specific"}


@dataclass
class Found:
    kind: str                       # the [[device]] kind to use, or "" if Muter can't control it directly
    name: str                       # what it calls itself
    how: str                        # how it was found: SSDP, mDNS, eISCP, HDMI-CEC, serial
    role: str = ""                  # tv, audio, projector, box, bridge, or "" if unknown
    settings: dict = field(default_factory=dict)  # its other [[device]] settings
    note: str = ""
    host: str = ""

    def device(self):
        """Its [[device]] section, as a dict."""
        return {"kind": self.kind, **self.settings}


def rules():
    """The [[find]] rules: plug-ins' first, then Muter's."""
    import plugins
    found = []
    for path in [p for plugin in plugins.plugins() for p in plugin.discovery] + [TABLE]:
        with path.open("rb") as file:
            found += tomllib.load(file).get("find", [])
    return found


def matches(rule, manufacturer="", model=""):
    return all(re.search(rule[key], text or "", re.I) for key, text in (("manufacturer", manufacturer),
                                                                          ("model", model)) if rule.get(key))


def found_by(rule, name, how, host, **settings):
    settings = {**({"host": host} if rule.get("host", True) else {}), **settings, **rule.get("settings", {})}
    return Found(rule.get("kind", ""), name, how, rule.get("role", ""), settings, rule.get("note", ""), host)


# SSDP (UPnP): asks for each search target in the rules, then reads each device's description to learn its maker.

async def ssdp(rules, timeout=3.0, address=SSDP):
    targets = list(dict.fromkeys(r["ssdp"] for r in rules if r.get("ssdp")))
    answers = {}  # (host, target) -> location

    class Replies(asyncio.DatagramProtocol):
        def datagram_received(self, data, sender):
            headers = dict(re.findall(rb"(?im)^([a-z-]+):\s*(.*?)\s*$", data))
            headers = {k.decode().lower(): v.decode(errors="replace") for k, v in headers.items()}
            if headers.get("st") in targets:
                answers.setdefault((sender[0], headers["st"]), headers.get("location", ""))

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(Replies, local_addr=("0.0.0.0", 0))
    try:
        for target in targets:
            message = (f"M-SEARCH * HTTP/1.1\r\nHOST: {address[0]}:{address[1]}\r\nMAN: \"ssdp:discover\"\r\n"
                       f"MX: 1\r\nST: {target}\r\n\r\n").encode()
            for _ in range(2):
                transport.sendto(message, address)
        await asyncio.sleep(timeout)
    finally:
        transport.close()
    descriptions = await asyncio.gather(*(describe(location) for location in answers.values()))
    found = []
    for (host, target), about in zip(answers, descriptions):
        for rule in rules:
            if rule.get("ssdp") == target and matches(rule, about.get("manufacturer"), about.get("model")):
                name = about.get("friendlyName") or about.get("model") or target
                found.append((rule, found_by(rule, name, "SSDP", host)))
                break
    return found


async def describe(location):
    """The name, maker, and model from a UPnP description, or nothing if it can't be read."""
    try:
        _, body = await asyncio.wait_for(http("GET", location), 3)
        root = ElementTree.fromstring(body)
    except (OSError, ValueError, asyncio.TimeoutError, ElementTree.ParseError):
        return {}
    values = {}
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag in ("friendlyName", "manufacturer", "modelName", "modelNumber") and tag not in values:
            values[tag] = (element.text or "").strip()
    values["model"] = " ".join(v for v in (values.pop("modelName", ""), values.pop("modelNumber", "")) if v)
    return values


# mDNS (Bonjour): asks one question for each service, from an ordinary port, so each device answers directly (RFC
# 6762).

def dns_name(name):
    return b"".join(bytes([len(part)]) + part.encode() for part in name.strip(".").split(".")) + b"\x00"


def read_name(data, at):
    """The name at `at`, following compression pointers, and where the next field starts."""
    parts, end, jumps = [], None, 0
    while True:
        length = data[at]
        if length & 0xC0 == 0xC0:
            if end is None:
                end = at + 2
            at = ((length & 0x3F) << 8) | data[at + 1]
            jumps += 1
            if jumps > 20:
                raise ValueError("a looping name")
        elif length == 0:
            return ".".join(parts), end if end is not None else at + 1
        else:
            parts.append(data[at + 1:at + 1 + length].decode(errors="replace"))
            at += 1 + length


def read_records(data):
    """Every record in a DNS message, as (name, type, value)."""
    _, _, questions, *counts = struct.unpack("!6H", data[:12])
    at = 12
    for _ in range(questions):
        at = read_name(data, at)[1] + 4
    records = []
    for _ in range(sum(counts)):
        name, at = read_name(data, at)
        kind, _, _, length = struct.unpack("!HHIH", data[at:at + 10])
        at += 10
        value = data[at:at + length]
        if kind == 12:  # PTR
            value = read_name(data, at)[0]
        elif kind == 33:  # SRV
            value = (struct.unpack("!H", data[at + 4:at + 6])[0], read_name(data, at + 6)[0])
        elif kind == 1:  # A
            value = socket.inet_ntoa(value)
        elif kind == 16:  # TXT
            texts, i = {}, 0
            while i < len(value):
                text = value[i + 1:i + 1 + value[i]].decode(errors="replace")
                key, _, val = text.partition("=")
                texts[key.lower()] = val
                i += 1 + value[i]
            value = texts
        records.append((name.lower(), kind, value))
        at += length
    return records


def mdns_query(service):
    header = struct.pack("!6H", random.randrange(1 << 16), 0, 1, 0, 0, 0)
    return header + dns_name(f"{service}.local") + struct.pack("!HH", 12, 0x8001)  # PTR, IN, and answer me directly


async def mdns(rules, timeout=3.0, address=MDNS):
    services = list(dict.fromkeys(r["mdns"].removesuffix(".local.").removesuffix(".local") for r in rules
                                  if r.get("mdns")))
    heard = []

    class Replies(asyncio.DatagramProtocol):
        def datagram_received(self, data, sender):
            try:
                heard.append((sender[0], read_records(data)))
            except (ValueError, IndexError, struct.error):
                pass

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(Replies, local_addr=("0.0.0.0", 0))
    try:
        for service in services:
            for _ in range(2):
                transport.sendto(mdns_query(service), address)
        await asyncio.sleep(timeout)
    finally:
        transport.close()
    found, seen = [], set()
    for sender, records in heard:
        addresses = {name: value for name, kind, value in records if kind == 1}
        targets = {name: value for name, kind, value in records if kind == 33}
        texts = {name: value for name, kind, value in records if kind == 16}
        for name, kind, instance in records:
            if kind != 12:
                continue
            service = name.removesuffix(".local")
            label = instance.split("._")[0] if "._" in instance else instance
            label = label.rsplit("@", 1)[-1]  # Sonos and others put an ID first, as in RINCON_...@Living Room
            txt = texts.get(instance.lower(), {})
            target = targets.get(instance.lower(), (0, ""))[1].lower()
            host = addresses.get(target, sender)
            about = " ".join([label, *txt.values()])
            for rule in rules:
                rule_service = rule.get("mdns", "").removesuffix(".local.").removesuffix(".local").lower()
                if rule_service == service and matches(rule, about, about) and (host, service) not in seen:
                    seen.add((host, service))
                    name_shown = txt.get("fn") or txt.get("md") or label
                    found.append((rule, found_by(rule, name_shown, "mDNS", host)))
                    break
    return found


# eISCP: Onkyo, Integra, and newer Pioneer receivers answer a broadcast with their model and port.

async def eiscp(timeout=2.0, address=("255.255.255.255", ISCP_PORT)):
    heard = {}

    class Replies(asyncio.DatagramProtocol):
        def datagram_received(self, data, sender):
            answer = re.search(rb"ECN([^/]+)/(\d+)/(\w+)/([0-9A-Fa-f]{12})", data)
            if answer:
                heard[sender[0]] = (answer.group(1).decode(errors="replace"), int(answer.group(2)))

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(Replies, local_addr=("0.0.0.0", 0), allow_broadcast=True)
    try:
        transport.sendto(ISCP_SEARCH, address)
        await asyncio.sleep(timeout)
    except OSError:
        pass
    finally:
        transport.close()
    return [Found("onkyo", model, "eISCP", "audio", {"host": host, **({"port": port} if port != ISCP_PORT else {})},
                  host=host) for host, (model, port) in heard.items()]


# HDMI-CEC: what's on the HDMI cable. This shows whether a receiver or soundbar is playing the TV's sound.

def read_topology(text):
    """The devices in cec-ctl --show-topology's report, as dicts of address, name, vendor, osd, and physical."""
    devices = []
    for block in re.split(r"(?m)^System Information for device ", text)[1:]:
        address = re.match(r"(\d+)", block)
        if not address:
            continue
        number = int(address.group(1))
        vendor = re.search(r"Vendor ID\s*:\s*0x[0-9a-fA-F]+(?:\s*\(([^)]*)\))?", block)
        osd = re.search(r"OSD Name\s*:\s*'([^']*)'", block)
        physical = re.search(r"Physical Address\s*:\s*([0-9a-f.]+)", block)
        power = re.search(r"Power Status\s*:\s*(\S+)", block)
        devices.append({"address": number, "name": CEC_NAMES.get(number, f"Device {number}"),
                        "vendor": (vendor.group(1) or "").strip() if vendor else "",
                        "osd": osd.group(1).strip() if osd else "",
                        "physical": physical.group(1) if physical else "", "power": power.group(1) if power else ""})
    return devices


def cec_ports():
    return sorted(glob.glob("/dev/cec[0-9]*"))


async def cec(device="/dev/cec0", timeout=15):
    if not os.path.exists(device):
        return []
    run_ctl = partial(cec_ctl, device)
    try:
        await cec_address(run_ctl)
        text = await run_ctl("--show-topology", timeout=timeout)
    except OSError:
        return []
    found = []
    for item in read_topology(text):
        if item["address"] not in (0, 5):
            continue  # players and recorders don't play the sound themselves
        role = "tv" if item["address"] == 0 else "audio"
        label = " ".join(v for v in (item["vendor"], item["osd"]) if v) or item["name"]
        note = ("a receiver or soundbar on the HDMI cable: the TV's sound goes through it, so it owns the volume"
                if role == "audio" else "")
        found.append(Found("cec", f"{label} ({item['name']}, HDMI {item['physical']}, {device})", "HDMI-CEC", role,
                           {"device": device, "to": item["address"]}, note))
    return found


# Serial ports are only listed, since there's no safe way to ask what's at the other end.

def serial_ports():
    paths = sorted(glob.glob("/dev/serial/by-id/*")) or sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*")
                                                              + glob.glob("/dev/cu.usbserial*"))
    found = []
    for path in paths:
        real = os.path.realpath(path)
        label = Path(path).name.removeprefix("usb-").rsplit("-if", 1)[0].replace("_", " ")
        found.append(Found("", f"{label} at {real}" if real != path else label, "serial", "",
                           {"port": path}, "a serial port: ./muter list MODEL finds the table "
                           "for the TV, receiver, or projector on its other end"))
    return found


async def everything(timeout=3.0, use_cec=False):
    """Everything Muter can find: each network device once, then what's on the HDMI cable, then serial ports."""
    table = rules()
    ports = cec_ports() if use_cec else ()
    results = await asyncio.gather(ssdp(table, timeout), mdns(table, timeout), eiscp(min(timeout, 2.0)),
                                   *(cec(port) for port in ports), return_exceptions=True)
    results = [result if isinstance(result, list) else [] for result in results]
    hdmi = [item for port in results[3:] for item in port]
    return merge(table, results[0] + results[1], results[2]) + hdmi + serial_ports()


def merge(table, matched, others=()):
    """One Found for each address that answered, from the first rule that matched it, or the first whose kind Muter
    can control. `matched` holds (rule, Found) pairs, and `others` Founds without a rule."""
    order = {id(rule): i for i, rule in enumerate(table)}
    ranked = [(order.get(id(rule), len(table)), found) for rule, found in matched]
    ranked += [(len(table), found) for found in others]
    kept, seen = [], set()
    for _, found in sorted(ranked, key=lambda pair: (pair[1].host, not pair[1].kind, pair[0])):
        if found.host not in seen:
            seen.add(found.host)
            kept.append(found)
    return kept


__all__ = ["Found", "cec", "cec_ports", "eiscp", "everything", "mdns", "merge", "read_topology", "rules", "serial_ports",
           "ssdp"]
