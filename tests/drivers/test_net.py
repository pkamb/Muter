"""Tests for what the network drivers share: pairing keys, addresses, and HTTP."""
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from tests.pretend import PretendWeb, Keyed, make
from drivers.net import http
from pairing_keys import Keys
from parts import Uncertain


class KeysTests(Keyed):
    def test_keeps_keys_private(self):
        Keys.set("lg-webos 10.0.0.5", "abc")
        self.assertEqual(Keys.get("lg-webos 10.0.0.5"), "abc")
        self.assertEqual(Keys.path().stat().st_mode & 0o777, 0o600)

    def test_a_failed_save_keeps_the_old_keys(self):
        Keys.set("lg-webos 10.0.0.5", "abc")
        with patch("pathlib.Path.replace", side_effect=OSError("no power")), self.assertRaises(OSError):
            Keys.set("roku 10.0.0.6", "def")
        self.assertEqual(Keys.all(), {"lg-webos 10.0.0.5": "abc"})
        Keys.set("roku 10.0.0.6", "def")
        self.assertEqual(len(Keys.all()), 2)
        self.assertEqual([path.name for path in Keys.path().parent.iterdir()], ["keys.json"])

    def test_says_when_the_keys_are_damaged(self):
        Keys.path().write_text("{")
        with self.assertLogs("muter", "WARNING"):
            self.assertIsNone(Keys.get("roku 10.0.0.6"))

    def test_a_key_in_the_settings_wins(self):
        Keys.set("roku 10.0.0.5", "saved")
        self.assertEqual(make("roku", {"host": "10.0.0.5", "key": "given"}).key, "given")

    def test_needs_a_host(self):
        with self.assertRaisesRegex(ValueError, "host"):
            make("sony", {})

    def test_names_the_missing_library(self):
        with patch("plugins.missing", return_value=["aiowebostv"]):
            with self.assertRaisesRegex(ValueError, "pip install aiowebostv"):
                make("lg-webos", {"host": "10.0.0.5"})


class HTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_device_requests_ignore_system_proxies(self):
        web = PretendWeb({("GET", "/mute"): (200, "off")})
        self.addCleanup(web.close)
        with patch("urllib.request.getproxies", return_value={"http": "http://127.0.0.1:1"}), \
                patch("urllib.request.proxy_bypass", return_value=False):
            self.assertEqual(await http("GET", f"http://127.0.0.1:{web.port}/mute"), (200, b"off"))

    async def test_hanging_up_after_a_request_is_uncertain(self):
        web = PretendWeb({("GET", "/mute"): lambda _: None})
        self.addCleanup(web.close)
        with self.assertRaises(Uncertain):
            await http("GET", f"http://127.0.0.1:{web.port}/mute")

    async def test_a_redirect_takes_the_password_nowhere(self):
        """Not even to another port or page of the same device, since a redirected command would become a question."""
        reached = []

        class Elsewhere(BaseHTTPRequestHandler):
            def do_GET(self):
                reached.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()

            do_POST = do_GET

            def log_message(self, *_):
                pass

        class Device(Elsewhere):
            def do_GET(self):
                self.send_response(int(self.path[1:]))
                self.send_header("Location", f"http://localhost:{elsewhere.server_port}/page?secret=1")
                self.end_headers()

            do_POST = do_GET

        elsewhere, device = (HTTPServer(("127.0.0.1", 0), kind) for kind in (Elsewhere, Device))
        for server in (elsewhere, device):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        for method in ("GET", "POST"):
            for status in (301, 302, 303, 307, 308):
                with self.subTest(method=method, status=status), self.assertRaises(OSError) as caught:
                    await http(method, f"http://127.0.0.1:{device.server_port}/{status}",
                               headers={"Authorization": "Bearer abc"})
                self.assertNotIsInstance(caught.exception, Uncertain)  # the device did nothing
                self.assertIn(f"http://localhost:{elsewhere.server_port}", str(caught.exception))
                self.assertNotIn("secret", str(caught.exception))
        self.assertEqual(reached, [])
