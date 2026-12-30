"""Tests for finding what's on the network and on the HDMI cable."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from tests.pretend import PretendWeb
import drivers
import drivers.discover
import plugins


def dns_answer(records):
    """A DNS message with these answers, each (name, type, value), names written out in full."""
    import struct
    from drivers.discover import dns_name
    body = b""
    for name, kind, value in records:
        if kind == 12:
            data = dns_name(value)
        elif kind == 33:
            data = struct.pack("!HHH", 0, 0, value[0]) + dns_name(value[1])
        elif kind == 1:
            data = bytes(int(part) for part in value.split("."))
        else:
            data = b"".join(bytes([len(t)]) + t.encode() for t in value)
        body += dns_name(name) + struct.pack("!HHIH", kind, 1, 120, len(data)) + data
    return struct.pack("!6H", 0, 0x8400, 0, len(records), 0, 0) + body


class Responder(asyncio.DatagramProtocol):
    """A pretend device on the network that answers searches."""

    def __init__(self, answer):
        self.answer = answer
        self.heard = []

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, sender):
        self.heard.append(data)
        reply = self.answer(data)
        if reply:
            self.transport.sendto(reply, sender)


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def responder(self, answer):
        loop = asyncio.get_running_loop()
        transport, protocol = await loop.create_datagram_endpoint(lambda: Responder(answer),
                                                                  local_addr=("127.0.0.1", 0))
        self.addCleanup(transport.close)
        return protocol, transport.get_extra_info("sockname")

    async def test_finds_devices_that_answer_ssdp(self):
        web = PretendWeb({("GET", "/denon.xml"): (200, (
            '<root xmlns="urn:schemas-upnp-org:device-1-0"><device><friendlyName>Living Room</friendlyName>'
            '<manufacturer>Denon</manufacturer><modelName>AVR-X3700H</modelName></device></root>'))})
        self.addCleanup(web.close)

        def answer(search):
            if b"ST: urn:schemas-upnp-org:device:MediaRenderer:1" in search:
                return (b"HTTP/1.1 200 OK\r\nST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n"
                        b"LOCATION: http://127.0.0.1:%d/denon.xml\r\n\r\n" % web.port)
            if b"ST: roku:ecp" in search:
                return b"HTTP/1.1 200 OK\r\nst: roku:ecp\r\nLocation: http://127.0.0.1:1/\r\n\r\n"
        _, address = await self.responder(answer)
        rules = drivers.discover.rules()
        found = await drivers.discover.ssdp(rules, 0.3, address)
        kinds = {f.kind: f for _, f in found}
        self.assertEqual(kinds["denon"].name, "Living Room")
        self.assertEqual(kinds["denon"].settings, {"host": "127.0.0.1"})
        self.assertEqual(kinds["denon"].role, "audio")
        self.assertIn("roku", kinds)
        merged = drivers.discover.merge(rules, found)
        self.assertEqual(len(merged), 1)  # one address, so one device: the rule that came first

    async def test_asks_only_the_device_for_its_volume_service(self):
        from drivers.net import find_renderer
        web = PretendWeb({("GET", "/tv.xml"): (200, (
            '<root><device><serviceList><service><serviceType>urn:schemas-upnp-org:service:RenderingControl:1'
            '</serviceType><controlURL>/upnp/control/RenderingControl1</controlURL></service></serviceList>'
            '</device></root>'))})
        self.addCleanup(web.close)
        protocol, (_, port) = await self.responder(
            lambda search: b"HTTP/1.1 200 OK\r\nLOCATION: http://127.0.0.1:%d/tv.xml\r\n\r\n" % web.port)
        url = await find_renderer("127.0.0.1", 0.5, port)
        self.assertEqual(url, f"http://127.0.0.1:{web.port}/upnp/control/RenderingControl1")
        self.assertIn(b"HOST: 127.0.0.1:%d" % port, protocol.heard[0])  # sent to the TV, not the multicast group

    async def test_volume_service_urls_must_stay_on_the_configured_host(self):
        from drivers.net import find_renderer
        for host in ("192.0.2.1", "127.0.0.1"):
            reply = f"HTTP/1.1 200 OK\r\nLOCATION: http://{host}/tv.xml\r\n\r\n".encode()
            _, (_, port) = await self.responder(lambda search: reply)
            with patch("drivers.net.control_url", return_value="http://192.0.2.1/volume") as lookup:
                self.assertIsNone(await find_renderer("127.0.0.1", 0.5, port))
                self.assertEqual(lookup.await_count, int(host == "127.0.0.1"))

    async def test_finds_devices_that_answer_mdns(self):
        def answer(query):
            if b"\x06_sonos\x04_tcp" not in query:
                return None
            return dns_answer([("_sonos._tcp.local", 12, "Beam._sonos._tcp.local"),
                               ("Beam._sonos._tcp.local", 33, (1443, "sonos-beam.local")),
                               ("Beam._sonos._tcp.local", 16, ["info=/api/v1/players", "vers=3"]),
                               ("sonos-beam.local", 1, "10.0.0.30")])
        protocol, address = await self.responder(answer)
        found = await drivers.discover.mdns(drivers.discover.rules(), 0.3, address)
        self.assertEqual([(f.kind, f.name, f.settings) for _, f in found],
                         [("sonos", "Beam", {"host": "10.0.0.30"})])
        self.assertTrue(any(b"_androidtvremote2" in q for q in protocol.heard))

    def test_reads_names_with_pointers(self):
        import struct
        from drivers.discover import dns_name, read_records
        value = b"\x04Beam\xc0\x0c"  # Beam, then the name at offset 12
        message = (struct.pack("!6H", 0, 0x8400, 0, 1, 0, 0) + dns_name("_sonos._tcp.local")
                   + struct.pack("!HHIH", 12, 1, 120, len(value)) + value)
        self.assertEqual(read_records(message), [("_sonos._tcp.local", 12, "Beam._sonos._tcp.local")])

    async def test_finds_onkyo_receivers_by_their_broadcast(self):
        _, address = await self.responder(
            lambda data: b"ISCP\x00\x00\x00\x10\x00\x00\x00\x20\x01\x00\x00\x00!1ECNTX-NR686/60128/DX/0009B0123456\x19"
            if b"!xECNQSTN" in data else None)
        found = await drivers.discover.eiscp(0.3, address)
        self.assertEqual([(f.kind, f.name, f.settings) for f in found], [("onkyo", "TX-NR686", {"host": "127.0.0.1"})])

    async def test_cec_search_preserves_an_existing_player_address(self):
        run = AsyncMock(side_effect=["Physical Address : 1.0.0.0\nLogical Addresses : 1",
                                     "System Information for device 0 (TV) from device 4 (Playback Device 1):\n"])
        with patch("drivers.discover.cec_ctl", run), patch("drivers.discover.os.path.exists", return_value=True):
            found = await drivers.discover.cec()
        self.assertEqual([f.role for f in found], ["tv"])
        self.assertEqual([c.args for c in run.await_args_list], [("/dev/cec0",), ("/dev/cec0", "--show-topology")])

    async def test_only_explicit_cec_discovery_checks_both_ports_and_keeps_the_right_one(self):
        async def ctl(port, *args, **kwargs):
            if port == "/dev/cec0":
                raise OSError("No screen connected")
            if not args:
                return "Physical Address : 2.0.0.0\nLogical Addresses : 1"
            return "System Information for device 0 (TV) from device 4 (Playback Device 1):\n"

        with (patch("drivers.discover.cec_ports", return_value=["/dev/cec0", "/dev/cec1"]),
              patch("drivers.discover.os.path.exists", return_value=True),
              patch("drivers.discover.cec_ctl", side_effect=ctl) as run,
              patch("drivers.discover.ssdp", return_value=[]), patch("drivers.discover.mdns", return_value=[]),
              patch("drivers.discover.eiscp", return_value=[]), patch("drivers.discover.serial_ports", return_value=[])):
            self.assertEqual(await drivers.discover.everything(), [])
            run.assert_not_called()
            found, = await drivers.discover.everything(use_cec=True)
        self.assertEqual([call.args[0] for call in run.await_args_list], ["/dev/cec0", "/dev/cec1", "/dev/cec1"])
        self.assertIn("/dev/cec1", found.name)
        self.assertEqual(found.device(), {"kind": "cec", "device": "/dev/cec1", "to": 0})

    def test_reads_who_is_on_the_hdmi_cable(self):
        devices = drivers.discover.read_topology(
            "Driver Info:\n\tDriver Name                : vc4_hdmi\n"
            "System Information for device 0 (TV) from device 4 (Playback Device 1):\n"
            "\tCEC Version                : 2.0\n\tPhysical Address           : 0.0.0.0\n"
            "\tVendor ID                  : 0x00e091 (LG)\n\tOSD Name                   : 'TV'\n"
            "\tPower Status               : On\n"
            "System Information for device 5 (Audio System) from device 4 (Playback Device 1):\n"
            "\tPhysical Address           : 1.0.0.0\n\tVendor ID                  : 0x0005cd (Denon)\n"
            "\tOSD Name                   : 'AVR-X3700H'\n")
        self.assertEqual([(d["address"], d["vendor"], d["osd"], d["physical"]) for d in devices],
                         [(0, "LG", "TV", "0.0.0.0"), (5, "Denon", "AVR-X3700H", "1.0.0.0")])

    def test_rules_all_name_real_kinds(self):
        kinds = set(plugins.known("device"))
        for rule in drivers.discover.rules():
            self.assertTrue(rule.get("ssdp") or rule.get("mdns"), rule)
            self.assertTrue(rule["kind"] == "" or rule["kind"] in kinds, rule)
            self.assertTrue(rule["kind"] or rule.get("note"), f"a rule with no kind needs a note: {rule}")
            self.assertIn(rule.get("role", ""), ("", "tv", "audio", "projector", "box", "bridge"), rule)
