import copy
import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import app
from config import load_config, load_state
from steam_client import SteamAPIError
from tests.test_service import FakeClient, ach, make_local, make_meta, raw_group

ME = "76561198000000000"


class FakeProbe:
    instances = []

    def __init__(self, api_key, cache=None, language=None):
        self.api_key = api_key
        self.language = language
        FakeProbe.instances.append(self)
        self.fail = getattr(FakeProbe, "fail", None)

    def resolve_steamid(self, value):
        if self.fail:
            raise self.fail
        if str(value).isdigit():
            return str(value)
        return ME

    def get_owned_games(self, steamid, force=False):
        if self.fail:
            raise self.fail
        return [{"appid": 10, "name": "A"}, {"appid": 20, "name": "B"}]

    def get_player_summary(self, steamid, force=False):
        if self.fail:
            raise self.fail
        return {"personaname": "Tester"}


class AppTests(unittest.TestCase):
    def setUp(self):
        FakeProbe.instances = []
        FakeProbe.fail = None
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.local_info = {
            "steam_root": "/tmp/steam",
            "detected_steamid": ME,
            "detected_persona": "Local User",
            "installed": {1: {"name": "Local"}},
            "local_apps": {1: {"playtime": 1}, 2: {"playtime": 2}},
            "warnings": [],
        }
        self.state = app.AppState(
            base_dir=self.base,
            local_scanner=lambda steamid=None: copy.deepcopy(self.local_info),
            config_path=self.base / "config.local.json",
        )
        self.server = app.create_server("127.0.0.1", 0, self.state)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        request_headers = dict(headers or {})
        payload = None
        if body is not None:
            if isinstance(body, (dict, list)):
                payload = json.dumps(body).encode("utf-8")
                request_headers.setdefault("Content-Type", "application/json")
            elif isinstance(body, str):
                payload = body.encode("utf-8")
            else:
                payload = body
        connection.request(method, path, body=payload, headers=request_headers)
        response = connection.getresponse()
        raw = response.read()
        status = response.status
        connection.close()
        return status, raw

    def test_static_and_health_and_default_config(self):
        status, raw = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("Steam 成就检查", raw.decode("utf-8"))

        status, raw = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("loadGames", raw.decode("utf-8"))

        status, raw = self.request("GET", "/static/../app.py")
        self.assertEqual(status, 403)

        status, raw = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["status"], "ok")

        status, raw = self.request("GET", "/api/config")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertFalse(data["has_api_key"])
        self.assertEqual(data["detected_steamid"], ME)
        self.assertEqual(data["detected_persona"], "Local User")
        self.assertEqual(data["installed_count"], 1)
        self.assertEqual(data["local_app_count"], 2)
        self.assertTrue(data["steam_root_found"])

    def test_games_requires_config(self):
        status, raw = self.request("GET", "/api/games")
        self.assertEqual(status, 400)
        self.assertIn("SteamID", json.loads(raw)["error"])
        status, raw = self.request("GET", "/api/game/10")
        self.assertEqual(status, 400)

    def test_unknown_api_returns_404(self):
        status, raw = self.request("GET", "/api/nope")
        self.assertEqual(status, 404)
        self.assertIn("error", json.loads(raw))
        status, raw = self.request("POST", "/api/nope", body={})
        self.assertEqual(status, 404)

    def test_save_config_validates_masks_and_persists(self):
        secret = "MY_SECRET_KEY_123456"
        with mock.patch("app.SteamClient", FakeProbe):
            status, raw = self.request(
                "POST",
                "/api/config",
                body={"api_key": secret, "steamid": "https://steamcommunity.com/id/me"},
            )
        self.assertEqual(status, 200, raw)
        body = raw.decode("utf-8")
        self.assertNotIn(secret, body)
        data = json.loads(body)
        self.assertTrue(data["config"]["has_api_key"])
        self.assertEqual(data["config"]["api_key_hint"], "••••3456")
        self.assertEqual(data["config"]["steamid"], ME)
        self.assertEqual(data["persona_name"], "Tester")
        self.assertEqual(data["owned_count"], 2)

        config_path = self.base / "config.local.json"
        self.assertTrue(config_path.is_file())
        saved = load_config(config_path)
        self.assertEqual(saved["api_key"], secret)
        self.assertEqual(saved["steamid"], ME)
        if os.name == "posix":
            self.assertEqual(config_path.stat().st_mode & 0o777, 0o600)

        status, raw = self.request("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertNotIn(secret, raw.decode("utf-8"))
        data = json.loads(raw)
        self.assertTrue(data["has_api_key"])
        self.assertEqual(data["steamid"], ME)

    def test_update_steamid_keeps_existing_key(self):
        secret = "MY_SECRET_KEY_123456"
        with mock.patch("app.SteamClient", FakeProbe):
            status, _ = self.request(
                "POST",
                "/api/config",
                body={"api_key": secret, "steamid": "someone"},
            )
            self.assertEqual(status, 200)
            FakeProbe.instances = []
            status, raw = self.request(
                "POST",
                "/api/config",
                body={"steamid": "76561198000000009"},
            )
            self.assertEqual(status, 200, raw)
            self.assertEqual(FakeProbe.instances[0].api_key, secret)
            data = json.loads(raw)
            self.assertEqual(data["config"]["steamid"], "76561198000000009")
            self.assertTrue(data["config"]["has_api_key"])
        saved = load_config(self.base / "config.local.json")
        self.assertEqual(saved["api_key"], secret)
        self.assertEqual(saved["steamid"], "76561198000000009")

    def test_invalid_config_does_not_save(self):
        FakeProbe.fail = SteamAPIError("Steam API Key 无效或没有权限")
        with mock.patch("app.SteamClient", FakeProbe):
            status, raw = self.request(
                "POST",
                "/api/config",
                body={"api_key": "BAD_KEY", "steamid": ME},
            )
        self.assertEqual(status, 400)
        self.assertIn("API Key", json.loads(raw)["error"])
        self.assertNotIn("BAD_KEY", raw.decode("utf-8"))
        self.assertFalse((self.base / "config.local.json").exists())

    def test_config_body_validation(self):
        status, raw = self.request("POST", "/api/config", body={})
        self.assertEqual(status, 400)
        self.assertIn("API Key", json.loads(raw)["error"])

        status, raw = self.request("POST", "/api/config", body="{bad json")
        self.assertEqual(status, 400)
        self.assertIn("JSON", json.loads(raw)["error"])

        status, raw = self.request("GET", "/")
        self.assertEqual(status, 200)

    def test_app_state_public_config_never_exposes_key(self):
        self.state.config = {"api_key": "SECRET_XYZ", "steamid": ME, "language": "schinese"}
        public = self.state.public_config()
        self.assertNotIn("SECRET_XYZ", json.dumps(public))

    def test_games_and_detail_endpoints_with_fake_client(self):
        meta10 = make_meta(
            [ach("a1"), ach("b1", 1)],
            [raw_group(0, "", 0, 0), raw_group(1, "DLC One", 111, 1)],
        )
        local = make_local(
            installed={30: {"name": "Installed Extra", "last_owner": "76561198000000001"}},
            local_apps={30: {"playtime": 10, "last_played": 1}, 40: {"playtime": 20, "last_played": 2}},
        )
        fake_client = FakeClient(
            owned=[
                {"appid": 10, "name": "Owned One", "playtime_forever": 60, "has_community_visible_stats": True},
                {"appid": 20, "name": "Owned Two", "playtime_forever": 0, "has_community_visible_stats": False},
            ],
            metas={
                10: meta10,
                40: make_meta([ach("x")], [raw_group(0)]),
            },
            players={
                10: [{"apiname": "a1", "achieved": True}, {"apiname": "b1", "achieved": True}],
                40: [{"apiname": "x", "achieved": True}],
            },
            appdetails={40: {"type": "game", "name": "Local Extra Game"}},
        )
        self.state._local_scanner = lambda steamid=None: copy.deepcopy(local)
        self.state.config = {"api_key": "SECRET_XYZ", "steamid": ME, "language": "schinese"}
        self.state._service = None
        self.state._service_signature = None
        self.state._local_info = None
        with mock.patch("app.SteamClient", return_value=fake_client):
            status, raw = self.request("GET", "/api/games")
            self.assertEqual(status, 200, raw)
            self.assertNotIn("SECRET_XYZ", raw.decode("utf-8"))
            games = json.loads(raw)["games"]
            by_id = {item["appid"]: item for item in games}
            self.assertEqual(set(by_id), {10, 20, 30, 40})
            self.assertEqual(by_id[10]["sources"], ["owned"])
            self.assertIn("family_local", by_id[30]["sources"])
            self.assertEqual(by_id[40]["sources"], ["local_played"])

            status, raw = self.request("GET", "/api/game/10")
            self.assertEqual(status, 200, raw)
            detail = json.loads(raw)
            self.assertEqual(detail["status"], "ok")
            self.assertEqual(
                detail["overall"],
                {"total": 2, "completed": 2, "percent": 100.0, "full_time": 0},
            )
            self.assertEqual(detail["dlc_groups"][0]["ownership"]["status"], "played")

            status, raw = self.request("GET", "/api/game/40")
            self.assertEqual(status, 200, raw)
            detail40 = json.loads(raw)
            self.assertEqual(detail40["name"], "Local Extra Game")
            self.assertEqual(detail40["base"]["completed"], 1)

            status, raw = self.request("GET", "/api/game/20")
            self.assertEqual(status, 200, raw)
            detail20 = json.loads(raw)
            self.assertFalse(detail20["has_achievements"])

    def test_snapshot_round_trip_over_http(self):
        meta10 = make_meta(
            [ach("a1"), ach("b1", 1)],
            [raw_group(0, "", 0, 0), raw_group(1, "DLC One", 111, 1)],
        )
        local = make_local(
            installed={30: {"name": "Installed Extra", "last_owner": "76561198000000001"}},
            local_apps={30: {"playtime": 10, "last_played": 1}, 40: {"playtime": 20, "last_played": 2}},
        )
        fake_client = FakeClient(
            owned=[
                {"appid": 10, "name": "Owned One", "playtime_forever": 60, "has_community_visible_stats": True},
                {"appid": 20, "name": "Owned Two", "playtime_forever": 0, "has_community_visible_stats": False},
            ],
            metas={
                10: meta10,
                40: make_meta([ach("x")], [raw_group(0)]),
            },
            players={
                10: [{"apiname": "a1", "achieved": True}, {"apiname": "b1", "achieved": True}],
                40: [{"apiname": "x", "achieved": True}],
            },
            appdetails={40: {"type": "game", "name": "Local Extra Game"}},
        )
        self.state._local_scanner = lambda steamid=None: copy.deepcopy(local)
        self.state.config = {"api_key": "SECRET_XYZ", "steamid": ME, "language": "schinese"}
        self.state.updated_at = 0
        self.state.snapshot = None
        self.state._service = None
        self.state._service_signature = None
        self.state._local_info = None
        self.state._pending = {}

        with mock.patch("app.SteamClient", return_value=fake_client):
            status, raw = self.request("GET", "/api/games")
            self.assertEqual(status, 200, raw)
            listed = json.loads(raw)
            self.assertTrue(listed["pending"])
            self.assertFalse(listed["from_snapshot"])
            self.assertEqual(len(listed["games"]), 4)
            self.assertTrue(all("detail" not in item for item in listed["games"]))

            for item in listed["games"]:
                status, raw = self.request("GET", f"/api/game/{item['appid']}")
                self.assertEqual(status, 200, raw)
                self.assertEqual(json.loads(raw)["status"], "ok")

            status, raw = self.request("POST", "/api/snapshot/complete", body={})
            self.assertEqual(status, 200, raw)
            completed = json.loads(raw)
            self.assertTrue(completed["saved"])
            self.assertEqual(completed["count"], 4)
            self.assertGreater(completed["updated_at"], 0)

        calls_before = len(fake_client.calls)
        with mock.patch("app.SteamClient", side_effect=AssertionError("不应调用 Steam API")):
            status, raw = self.request("GET", "/api/games")
            self.assertEqual(status, 200, raw)
            cached = json.loads(raw)
            self.assertTrue(cached["from_snapshot"])
            self.assertFalse(cached["pending"])
            self.assertEqual(cached["updated_at"], completed["updated_at"])
            self.assertEqual(len(cached["games"]), 4)
            self.assertTrue(all(item["detail"]["status"] == "ok" for item in cached["games"]))

            status, raw = self.request("GET", "/api/game/10")
            self.assertEqual(status, 200, raw)
            self.assertEqual(json.loads(raw)["base"]["completed"], 1)

            status, raw = self.request("GET", "/api/config")
            self.assertEqual(status, 200, raw)
            config_public = json.loads(raw)
            self.assertEqual(config_public["updated_at"], completed["updated_at"])
            self.assertTrue(config_public["snapshot_available"])
            self.assertTrue(config_public["snapshot_fresh"])
            self.assertNotIn("SECRET_XYZ", raw.decode("utf-8"))
        self.assertEqual(len(fake_client.calls), calls_before)

        disk_state = load_state(self.state.config_path)
        self.assertEqual(disk_state["api_key"], "SECRET_XYZ")
        self.assertEqual(disk_state["updated_at"], completed["updated_at"])
        self.assertEqual(len(disk_state["snapshot"]["games"]), 4)
        self.assertFalse((self.base / "cache").exists())


if __name__ == "__main__":
    unittest.main()
