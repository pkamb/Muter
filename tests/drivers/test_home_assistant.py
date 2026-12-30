"""Tests for Home Assistant."""
import json
from unittest.mock import AsyncMock, patch

from tests.pretend import PretendWeb, Keyed, make
from parts import MUTE, Program
from tv import TV
from sound import Wanted


class HomeAssistantTests(Keyed):
    async def asyncSetUp(self):
        self.state = {"state": "on", "attributes": {"is_volume_muted": False, "volume_level": 0.35, "source": "TV",
                                                    "source_list": ["TV", "Spotify", "CBL/SAT"],
                                                    "supported_features": 4 | 8 | 1024 | 2048}}

        def service(name):
            def answer(body):
                data = json.loads(body)
                if name == "volume_mute":
                    self.state["attributes"]["is_volume_muted"] = data["is_volume_muted"]
                elif name == "volume_set":
                    self.state["attributes"]["volume_level"] = data["volume_level"]
                elif name == "select_source":
                    self.state["attributes"]["source"] = data["source"]
                return 200, "[]"
            return answer
        entity = "media_player.receiver"
        self.web = PretendWeb({("GET", f"/api/states/{entity}"): lambda _: (200, json.dumps(self.state)),
                               **{("POST", f"/api/services/media_player/{name}"): service(name)
                                  for name in ("volume_mute", "volume_set", "select_source")},
                               ("POST", "/api/services/remote/send_command"): (200, "[]")})
        self.tv = make("home-assistant", {"host": f"127.0.0.1:{self.web.port}", "entity": entity,
                                             "key": "secret", "program_inputs": ["TV", "CBL/SAT"]})

    async def asyncTearDown(self):
        self.web.close()

    async def test_mutes_and_reads_through_home_assistant(self):
        abilities = await self.tv.probe()
        self.assertEqual((abilities.sound.mute, abilities.sound.levels), ("set", range(0, 101)))
        self.assertEqual(abilities.screen["inputs"], {"tv", "spotify", "cbl/sat"})
        await self.tv.set_mute(True)
        self.assertTrue(await self.tv.get_mute())
        method, path, body, headers = self.web.heard[1]
        self.assertEqual(headers["Authorization"], "Bearer secret")
        self.assertEqual(json.loads(body), {"entity_id": "media_player.receiver", "is_volume_muted": True})
        self.assertEqual(await self.tv.get_volume(), 35)
        self.assertEqual(await self.tv.step_volume(-5), -5)
        self.assertEqual(self.state["attributes"]["volume_level"], 0.3)

    async def test_knows_when_the_receiver_plays_something_else(self):
        self.assertTrue(await self.tv.plays_sound())
        await self.tv.probe()
        await self.tv.set_input("spotify")
        self.assertFalse(await self.tv.plays_sound())
        self.state["attributes"].pop("source")
        self.assertFalse(await self.tv.plays_sound())
        self.state["state"] = "off"
        self.assertFalse(await self.tv.plays_sound())

    async def test_a_read_only_speaker_is_not_a_mute_target(self):
        self.state["attributes"]["supported_features"] = 0
        sound = (await self.tv.probe()).sound
        self.assertFalse(sound.mute or sound.levels or sound.steps or sound.reads_mute or sound.reads_volume)
        self.assertEqual([call[0] for call in self.web.heard], ["GET"])

    async def test_volume_only_speaker_restores_its_level_and_leaves_a_manual_change_alone(self):
        self.state["attributes"]["supported_features"] = 4
        tv = TV(self.tv)
        await tv.probe()
        self.assertEqual(tv.sound[1], "zero")
        await tv.hide(True)
        self.assertEqual(await self.tv.get_volume(), 0)
        await tv.hide(False)
        self.assertEqual(await self.tv.get_volume(), 35)
        await tv.hide(True)
        self.state["attributes"]["volume_level"] = 0.17
        await tv.hide(False)
        self.assertEqual(await self.tv.get_volume(), 17)

    async def test_an_unavailable_speaker_does_not_lose_its_abilities(self):
        tv = TV(self.tv)
        self.state = {"state": "unavailable", "attributes": {}}
        await tv.probe()
        self.assertIsNone(tv.sound)
        self.assertTrue(tv.sounds)

    async def test_rejected_token_leaves_the_working_token_alone(self):
        tv = make("home-assistant", {"host": self.tv.host, "entity": self.tv.entity})
        with patch("builtins.print"):
            await tv.pair(AsyncMock(return_value="working"))
        self.web.answers[("GET", f"/api/states/{tv.entity}")] = 401, "Unauthorized"
        with self.assertRaisesRegex(OSError, "refused"):
            await tv.pair(AsyncMock(return_value="invalid"))
        self.assertEqual(self.web.heard[-1][3]["Authorization"], "Bearer invalid")
        self.assertEqual(tv.key, "working")
        with self.assertRaisesRegex(OSError, "long-lived"):
            await tv.pair(AsyncMock(return_value=""))
        self.assertEqual(tv.key, "working")

    async def test_says_whats_on(self):
        self.state["attributes"].update(media_title="TV")
        self.assertEqual(await self.tv.get_program(), Program())  # its input isn't a title
        self.state["attributes"].update(media_title="Episode 3", media_series_title="The Show", media_channel="ESPN",
                                        app_name="Sports", media_content_type="tvshow")
        self.assertEqual(await self.tv.get_program(),
                         Program(title="The Show", channel="ESPN", app="Sports", more={"type": "tvshow"}))
        self.state["attributes"].update(source="Tuner")  # the radio isn't the program
        self.assertEqual(await self.tv.get_program(), Program())
        self.state["attributes"].update(source="TV")
        self.state["state"] = "off"
        self.assertEqual(await self.tv.get_program(), Program())

    async def test_presses_learned_codes_on_a_remote(self):
        tv = make("home-assistant", {"host": f"http://127.0.0.1:{self.web.port}", "entity": "remote.room",
                                        "key": "secret", "device": "TV", "commands": {"mute": "mute"}})
        self.assertEqual(TV(tv, Wanted(sound=MUTE)).sound[1], "blind")
        await tv.toggle_mute()
        self.assertEqual(json.loads(self.web.heard[-1][2]), {"entity_id": "remote.room", "command": "mute",
                                                             "device": "TV"})

    async def test_asks_for_a_token(self):
        tv = make("home-assistant", {"host": f"127.0.0.1:{self.web.port}", "entity": "media_player.receiver"})
        with self.assertRaisesRegex(OSError, "long-lived access token"):
            await tv.get_mute()
