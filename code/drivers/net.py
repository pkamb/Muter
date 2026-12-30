"""What the network drivers share: HTTP and UPnP requests, finding a TV's volume service, and a base class for a device
with an address.

OSError means that nothing reached the device. Uncertain means that a request was sent but no answer came, so the device
may have acted on it.
"""
import asyncio
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from http.client import HTTPException
from xml.sax.saxutils import escape

from pairing_keys import Keys
from parts import Driver, Uncertain

RENDERING = "urn:schemas-upnp-org:service:RenderingControl:1"


# HTTP and UPnP

class NoRedirects(urllib.request.HTTPRedirectHandler):
    """Never follows a device to another address. A password or token would go there too, and a command would arrive
    as a question."""

    def redirect_request(self, *_):
        return None


def _request(method, url, body, headers, timeout, insecure=False):
    request = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    context = None
    if insecure:  # a home device that made its own certificate, so it can't be checked
        import ssl
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(NoRedirects, urllib.request.ProxyHandler({}),
                                          urllib.request.HTTPSHandler(context=context))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        with error:
            if error.code in (301, 302, 303, 307, 308):
                to = urllib.parse.urlsplit(urllib.parse.urljoin(url, error.headers.get("Location", "")))
                raise OSError(f"{url} redirects to {to.scheme}://{to.netloc}, and Muter doesn't follow redirects. If "
                              "that's the right address, put it in the settings") from None
            return error.code, error.read()
    except urllib.error.URLError as error:
        if isinstance(error.reason, (TimeoutError, socket.timeout)):
            raise Uncertain(f"no answer from {url}") from error
        raise OSError(f"can't reach {url}: {error.reason}") from error
    except (OSError, HTTPException) as error:  # it got the request, then hung up or sent a broken answer
        raise Uncertain(f"no answer from {url}") from error


async def http(method, url, body=None, headers=None, timeout=3, insecure=False):
    """Sends one request, and returns (status, body). A dict is sent as JSON. `insecure` accepts a certificate that
    the device made itself."""
    if isinstance(body, dict):
        body = json.dumps(body).encode()
        headers = {"Content-Type": "application/json", **(headers or {})}
    elif isinstance(body, str):
        body = body.encode()
    return await asyncio.to_thread(_request, method, url, body, headers, timeout, insecure)


async def soap(url, service, action, arguments=None, timeout=3):
    """Calls a UPnP action, and returns the values in its answer, by name. Raises OSError for a UPnP fault."""
    inner = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in (arguments or {}).items())
    body = ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{service}">{inner}</u:{action}></s:Body></s:Envelope>')
    status, answer = await http("POST", url, body, {"Content-Type": 'text/xml; charset="utf-8"',
                                                     "SOAPACTION": f'"{service}#{action}"'}, timeout)
    try:
        root = ElementTree.fromstring(answer)
    except ElementTree.ParseError:
        root = None
    if status != 200 or root is None:
        fault = re.search(rb"<errorDescription>(.*?)</errorDescription>", answer or b"")
        raise OSError(f"{action} at {url} failed: {fault.group(1).decode() if fault else status}")
    found = {}
    for element in root.iter():
        name = element.tag.rsplit("}", 1)[-1]
        if len(element) == 0 and element.text is not None:
            found[name] = element.text
    return found


def mute_state(value):
    """Reads whether it's muted. A missing or unfamiliar answer is an error, since a guess could flip mute the wrong
    way."""
    token = str(value).lower()
    if token in ("true", "1", "on", "muted"):
        return True
    if token in ("false", "0", "off", "unmuted"):
        return False
    raise OSError("The device didn't report a recognizable mute state")


class Renderer:
    """A device's UPnP volume service (RenderingControl), which can set and read mute and volume. Many TVs have one,
    such as Samsung, Panasonic, Sony, and LG, and so do Sonos speakers and many receivers."""

    def __init__(self, url):
        self.url = url

    async def call(self, action, **arguments):
        return await soap(self.url, RENDERING, action, {"InstanceID": 0, "Channel": "Master", **arguments})

    async def get_volume(self):
        return int((await self.call("GetVolume"))["CurrentVolume"])

    async def set_volume(self, level):
        await self.call("SetVolume", DesiredVolume=int(level))

    async def get_mute(self):
        return mute_state((await self.call("GetMute")).get("CurrentMute"))

    async def set_mute(self, on):
        await self.call("SetMute", DesiredMute=1 if on else 0)


async def find_renderer(host, timeout=2.0, port=1900):
    """The control URL of the volume service of the device at `host`, or None. It asks only that device, not the whole
    network."""
    loop = asyncio.get_running_loop()
    found = loop.create_future()
    try:
        address = (await loop.getaddrinfo(host, None, family=socket.AF_INET))[0][4][0]
    except OSError:
        return None

    class Replies(asyncio.DatagramProtocol):
        def datagram_received(self, data, sender):
            location = re.search(rb"(?im)^location:\s*(\S+)", data)
            if sender[0] == address and location and not found.done():
                found.set_result(location.group(1).decode())

    search = (f"M-SEARCH * HTTP/1.1\r\nHOST: {address}:{port}\r\nMAN: \"ssdp:discover\"\r\n"
              f"ST: {RENDERING}\r\n\r\n").encode()
    transport, _ = await loop.create_datagram_endpoint(Replies, local_addr=("0.0.0.0", 0))
    try:
        for _ in range(2):
            transport.sendto(search, (address, port))
        location = await asyncio.wait_for(found, timeout)
    except (asyncio.TimeoutError, OSError):
        return None
    finally:
        transport.close()
    # Both URLs come from the device. Keep the description and the commands on that device.
    def on_device(url):
        target = urllib.parse.urlsplit(url)
        return target.scheme in ("http", "https") and target.hostname in (address, host.lower())

    if on_device(location):
        url = await control_url(location, RENDERING)
        if url and on_device(url):
            return url
    return None


async def control_url(location, service):
    """The control URL for `service` in the UPnP description at `location`, or None."""
    try:
        status, description = await http("GET", location)
        root = ElementTree.fromstring(description)
    except (OSError, ElementTree.ParseError):
        return None
    for element in root.iter():
        if element.tag.endswith("service"):
            values = {child.tag.rsplit("}", 1)[-1]: (child.text or "").strip() for child in element}
            if values.get("serviceType") == service and values.get("controlURL"):
                return urllib.parse.urljoin(location, values["controlURL"])
    return None


class NetworkTV(Driver):
    """A device with an address. A driver with more settings takes them in its own __init__, and passes the rest on.
    One that pairs keeps what the device gives it under `self.key`, saved in keys.json."""
    label = "the TV"
    port = None  # the usual port, for a driver whose settings can change it
    setup_fields = {"host": "Its network address, such as 192.168.1.40, from its network settings or the router"}

    def __init__(self, host="", port=None, name="", key=""):
        self.host = str(host).strip()
        if not self.host:
            raise ValueError(f"{self.label} is reached over the network: give its host (an IP address or name) in "
                             "the settings file")
        if port and not self.port:
            raise ValueError(f"{self.label} always answers at the same port: leave port out")
        self.port = int(port or self.port or 0)
        self.name, self.given_key = name or f"{self.label} at {self.host}", key

    @property
    def key_name(self):
        return f"{self.kind} {self.host}"

    @property
    def key(self):
        return self.given_key or Keys.get(self.key_name)

    def save_key(self, value):
        if value and value != self.key:
            Keys.set(self.key_name, value)


def program_inputs(found):
    """The program_inputs setting (one input or a list), in lower case: the inputs that carry the program."""
    return {str(s).strip().lower() for s in ([found] if isinstance(found, str) else found)}


def playing(abilities):
    """These abilities, plus being able to tell whether the device is playing the program."""
    import dataclasses
    return dataclasses.replace(abilities, knows_playing=True)


def raise_unless(status, what):
    if not 200 <= status < 300:
        raise OSError(f"{what} failed (HTTP {status})")
