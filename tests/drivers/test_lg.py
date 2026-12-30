"""Tests for LG's TVs and soundbars."""
import json
import sys
from unittest.mock import AsyncMock, patch

from tests.pretend import PretendWeb, PretendSocket, Keyed, BarTests, library, make
from pairing_keys import Keys
from parts import KEEP, Event, Program
from screen import DIM, ScreenEffect
from sound import Wanted
from tv import TV


class WebOSTests(Keyed):
    async def test_webos_saves_its_key_and_hears_the_viewer(self):
        calls = []

        class WebOsClient:
            def __init__(self, host, client_key=None):
                self.client_key, self.callbacks, self.connected = client_key or "new-key", [], False
                calls.append(("made", host, client_key))

            async def register_state_update_callback(self, callback):
                self.callbacks.append(callback)

            def is_connected(self):
                return self.connected

            async def connect(self):
                self.connected = True

            async def set_mute(self, mute):
                calls.append(("set_mute", mute))

            async def get_inputs(self):
                return [{"id": "HDMI_1"}, {"id": "HDMI_2"}]

            async def get_current_app(self):
                return self.tv_state.current_app_id

            async def launch_app(self, app):
                calls.append(("launch_app", app))

            async def set_input(self, input_id):
                calls.append(("set_input", input_id))

        with patch.dict(sys.modules, {"aiowebostv": library("aiowebostv", WebOsClient=WebOsClient)}):
            tv = make("lg-webos", {"host": "10.0.0.7"})
            heard = []
            tv.tell = heard.append
            await tv.set_mute(True)
            self.assertEqual(Keys.get("lg-webos 10.0.0.7"), "new-key")
            self.assertEqual(sorted((await tv.probe()).screen["inputs"]), ["hdmi1", "hdmi2"])
            await tv.set_input("hdmi2")
            state = type("State", (), {"muted": True, "volume": 12, "screen_state_reported": False})
            await tv.client.callbacks[0](state)
            state.muted = False
            await tv.client.callbacks[0](state)
            self.assertEqual(heard, [Event("mute", False)])
            tv.client.tv_state = state
            state.inputs = {"com.webos.app.hdmi1": {"id": "HDMI_1", "appId": "com.webos.app.hdmi1", "label": "Cable"}}
            state.apps = {"com.webos.app.livetv": {"title": "Live TV"}, "sports": {"title": "Sports"},
                          "com.webos.app.hdmi1": {"title": "HDMI 1"}}
            state.current_channel = {"channelName": "ESPN"}
            for app, source in (("sports", ""), ("sports", ""), ("com.webos.app.livetv", "antenna"),
                                ("com.webos.app.hdmi1", "hdmi1")):
                state.current_app_id = app
                await tv.client.callbacks[0](state)
                self.assertEqual(await tv.get_input(), source)
            await tv.set_input("antenna")
        self.assertEqual(calls[1:], [("set_mute", True), ("set_input", "HDMI_2"), ("launch_app", "com.webos.app.livetv")])
        self.assertEqual([event.value for event in heard[1:]],
                         [Program(app="Sports"), Program(channel="ESPN", app="Live TV"), Program()])


class WebOSDimTests(Keyed):
    """Dimming through an alert, which some models ignore."""

    def tv(self, saving, listens=True, **settings):
        self.saving, self.alerts = saving, []
        test = self

        class WebOsClient:
            client_key = "key"

            def __init__(self, host, client_key=None):
                pass

            async def register_state_update_callback(self, callback):
                pass

            def is_connected(self):
                return True

            async def get_inputs(self):
                return []

            async def request(self, uri, payload):
                if uri == "settings/getSystemSettings":
                    return {"settings": {"energySaving": test.saving} if test.saving else {}}
                test.alerts.append((uri, payload))
                if uri == "system.notifications/createAlert":
                    return {"alertId": "7"}
                if listens:
                    test.saving = test.alerts[-2][1]["onclose"]["params"]["settings"]["energySaving"]
                return {}

        self.enterContext(patch.dict(sys.modules, {"aiowebostv": library("aiowebostv", WebOsClient=WebOsClient)}))
        self.enterContext(patch("drivers.lg.asyncio.sleep", AsyncMock()))
        return make("lg-webos", {"host": "10.0.0.7", **settings})

    async def test_only_when_asked_for_and_readable(self):
        self.assertEqual((await self.tv("off").probe()).screen["dim"], ())
        self.assertEqual((await self.tv("off", dim_by_alert=True).probe()).screen["dim"], ("low", "medium", "high"))
        self.assertEqual((await self.tv("", dim_by_alert=True).probe()).screen["dim"], ())
        self.assertEqual(self.alerts, [])

    async def test_dims_and_goes_back(self):
        for before in ("off", "auto", "min"):
            unit = TV(self.tv(before, dim_by_alert=True), Wanted(sound=KEEP), ScreenEffect(DIM, dim="high"))
            await unit.hide(True)
            self.assertEqual(self.saving, "max")
            self.assertEqual(self.alerts[-1], ("system.notifications/closeAlert", {"alertId": "7"}))
            await unit.hide(False)
            self.assertEqual(self.saving, before)

    async def test_a_model_that_ignores_it_is_asked_once(self):
        unit = TV(self.tv("off", listens=False, dim_by_alert=True), Wanted(sound=KEEP), ScreenEffect(DIM))
        with self.assertRaisesRegex(OSError, "won't ask again"):
            await unit.hide(True)
        for hide in (True, False, True, False):
            await unit.hide(hide)
        self.assertEqual(len(self.alerts), 2)  # one alert, opened and closed


class NetCastTests(Keyed):
    async def asyncSetUp(self):
        self.sessions = iter(["1111", "2222"])
        self.web = PretendWeb({
            ("POST", "/roap/api/auth"): lambda body: (200, f"<envelope><session>{next(self.sessions)}</session>"
                                                           "</envelope>") if "AuthReq" in body else (200, ""),
            ("POST", "/roap/api/command"): (200, ""),
            ("GET", "/roap/api/data?target=volume_info"): (200, "<data><level>12</level><mute>false</mute></data>")})
        self.tv = make("lg-netcast", {"host": "127.0.0.1", "port": self.web.port, "key": "123456"})

    async def asyncTearDown(self):
        self.web.close()

    async def test_logs_in_and_presses_mute(self):
        await self.tv.toggle_mute()
        bodies = [h[2] for h in self.web.heard]
        self.assertIn("<value>123456</value>", bodies[0])
        self.assertIn("<session>1111</session><type>HandleKeyInput</type><value>26</value>", bodies[1])

    async def test_logs_in_again_when_the_tv_forgets(self):
        await self.tv.toggle_mute()
        answers = iter([(401, ""), (200, "")])
        self.web.answers[("POST", "/roap/api/command")] = lambda _: next(answers)
        await self.tv.toggle_mute()
        self.assertIn("<session>2222</session>", self.web.heard[-1][2])

    async def test_reads_volume_and_mute(self):
        self.assertEqual(await self.tv.get_volume(), 12)
        self.assertFalse(await self.tv.get_mute())

    async def test_without_a_key_says_to_pair(self):
        tv = make("lg-netcast", {"host": "127.0.0.1", "port": self.web.port})
        with self.assertRaisesRegex(OSError, "pair"):
            await tv.toggle_mute()


class SoundbarTests(BarTests):
    async def test_lg(self):
        from drivers.lg import LGSoundbar
        state = {"volume": 20, "muted": False}

        class Plain(LGSoundbar):  # without the encryption, which needs a library
            def crypt(self, data, way):
                return data

        def answer(data):
            replies = [bar.pack({"msg": "PLAY_INFO", "data": {"i_stream_type": 0}})]
            while data:
                size = int.from_bytes(data[1:5], "big")
                message, data = data[5:5 + size], data[5 + size:]
                message = json.loads(message[:-message[-1]])
                change = message.get("data", {})
                state["muted"], state["volume"] = change.get("b_mute", state["muted"]), change.get("i_vol", state["volume"])
                replies.append(bar.pack({"msg": message["msg"], "data": {
                    "b_mute": state["muted"], "i_vol": state["volume"], "i_vol_min": 0, "i_vol_max": 40}}))
            return replies

        server = PretendSocket(answer, None)
        await server.start()
        self.addAsyncCleanup(server.close)
        bar = Plain(host="127.0.0.1", port=server.port)
        await self.check(bar, state, top=40)
