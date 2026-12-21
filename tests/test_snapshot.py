import copy
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import app
from config import SNAPSHOT_TTL_SECONDS, SNAPSHOT_VERSION, load_state, save_state
from tests.test_service import FakeClient, ach, make_local as make_local_data, make_meta, raw_group

ME = "76561198000000000"
OTHER = "76561198000000001"


def make_local(include_non_game=False):
    local_apps = {
        30: {"playtime": 10, "last_played": 1},
        40: {"playtime": 20, "last_played": 2},
    }
    if include_non_game:
        local_apps[50] = {"playtime": 30, "last_played": 3}
    return make_local_data(
        installed={30: {"name": "Installed Extra", "last_owner": OTHER}},
        local_apps=local_apps,
    )


def make_client(include_non_game=False):
    meta10 = make_meta(
        [ach("a1"), ach("b1", 1)],
        [raw_group(0, "", 0, 0), raw_group(1, "DLC One", 111, 1)],
    )
    metas = {
        10: meta10,
        40: make_meta([ach("x")], [raw_group(0)]),
    }
    players = {
        10: [{"apiname": "a1", "achieved": True}, {"apiname": "b1", "achieved": False}],
        40: [{"apiname": "x", "achieved": True}],
    }
    appdetails = {
        40: {"type": "game", "name": "Local Extra Game"},
    }
    if include_non_game:
        metas[50] = make_meta([ach("z")], [raw_group(0)])
        players[50] = [{"apiname": "z", "achieved": True}]
        appdetails[50] = {"type": "dlc", "name": "Some DLC"}
    return FakeClient(
        owned=[
            {"appid": 10, "name": "Owned One", "playtime_forever": 60, "has_community_visible_stats": True},
            {"appid": 20, "name": "Owned Two", "playtime_forever": 0, "has_community_visible_stats": False},
        ],
        metas=metas,
        players=players,
        appdetails=appdetails,
    )


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.config_path = self.base / "config.local.json"
        save_state(
            {
                "api_key": "SECRET_KEY_1234",
                "steamid": ME,
                "language": "schinese",
                "updated_at": 0,
                "snapshot": None,
            },
            self.config_path,
        )

    def tearDown(self):
        self.temp.cleanup()

    def make_state(self, local, write_config=False):
        if write_config:
            save_state(
                {
                    "api_key": "SECRET_KEY_1234",
                    "steamid": ME,
                    "language": "schinese",
                    "updated_at": 0,
                    "snapshot": None,
                },
                self.config_path,
            )
        return app.AppState(
            base_dir=self.base,
            local_scanner=lambda steamid=None: copy.deepcopy(local),
            config_path=self.config_path,
        )

    def run_refresh(self, state, fake_client, force=False):
        with mock.patch("app.SteamClient", return_value=fake_client):
            listed = state.get_games(ME, force=force)
            for game in listed["games"]:
                state.get_game_detail(ME, game["appid"], force=force)
            completed = state.complete_snapshot(ME)
        return listed, completed

    def test_refresh_saves_single_archive_and_restart_reads_snapshot(self):
        local = make_local(include_non_game=True)
        state = self.make_state(local)
        fake_client = make_client(include_non_game=True)
        listed, completed = self.run_refresh(state, fake_client)
        self.assertFalse(listed["from_snapshot"])
        self.assertTrue(listed["pending"])
        self.assertEqual(len(listed["games"]), 5)
        self.assertTrue(all("detail" not in game for game in listed["games"]))
        self.assertTrue(completed["saved"])
        self.assertEqual(completed["count"], 4)
        self.assertEqual(completed["missing"], 0)

        disk_state = load_state(self.config_path)
        self.assertEqual(disk_state["api_key"], "SECRET_KEY_1234")
        self.assertEqual(disk_state["steamid"], ME)
        self.assertEqual(disk_state["updated_at"], completed["updated_at"])
        self.assertIsNotNone(disk_state["snapshot"])
        self.assertEqual(
            [game["appid"] for game in disk_state["snapshot"]["games"]],
            [10, 20, 30, 40],
        )
        self.assertEqual(disk_state["snapshot"]["games"][0]["detail"]["status"], "ok")
        self.assertEqual(disk_state["snapshot"]["games"][0]["detail"]["base"]["completed"], 1)
        self.assertEqual(disk_state["snapshot"]["games"][0]["detail"]["base"]["total"], 1)
        self.assertEqual(disk_state["snapshot"]["games"][1]["detail"]["has_achievements"], False)
        self.assertEqual(disk_state["snapshot"]["games"][2]["detail"]["status"], "ok")
        self.assertEqual(disk_state["snapshot"]["games"][3]["name"], "Local Extra Game")
        self.assertEqual(disk_state["snapshot"]["games"][3]["detail"]["has_achievements"], True)
        self.assertFalse((self.base / "cache").exists())
        self.assertIn("SECRET_KEY_1234", self.config_path.read_text(encoding="utf-8"))

        restarted = app.AppState(
            base_dir=self.base,
            local_scanner=lambda steamid=None: copy.deepcopy(local),
            config_path=self.config_path,
        )
        with mock.patch("app.SteamClient", side_effect=AssertionError("不应调用 Steam API")):
            cached = restarted.get_games(ME, force=False)
            self.assertTrue(cached["from_snapshot"])
            self.assertFalse(cached["pending"])
            self.assertEqual(cached["updated_at"], completed["updated_at"])
            self.assertEqual(len(cached["games"]), 4)
            self.assertIn("detail", cached["games"][0])
            detail = restarted.get_game_detail(ME, 10, force=False)
            self.assertEqual(detail["base"]["completed"], 1)
            self.assertEqual(detail["base"]["total"], 1)
            self.assertEqual(
                detail["overall"],
                {"total": 2, "completed": 1, "percent": 50.0, "full_time": 0},
            )
            self.assertFalse((self.base / "cache").exists())

    def test_incomplete_refresh_saves_error_placeholders_and_retry_updates_snapshot(self):
        local = make_local()
        state = self.make_state(local)
        fake_client = make_client()
        with mock.patch("app.SteamClient", return_value=fake_client):
            listed = state.get_games(ME)
            appids = [game["appid"] for game in listed["games"]]
            state.get_game_detail(ME, appids[0])
            completed = state.complete_snapshot(ME)
            self.assertTrue(completed["saved"])
            self.assertEqual(completed["incomplete"], 3)
            self.assertEqual(completed["count"], 4)
            saved_timestamp = completed["updated_at"]

            disk_state = load_state(self.config_path)
            saved_games = {game["appid"]: game for game in disk_state["snapshot"]["games"]}
            self.assertEqual(saved_games[appids[0]]["detail"]["status"], "ok")
            for appid in appids[1:]:
                self.assertEqual(saved_games[appid]["detail"]["status"], "error")
                self.assertTrue(saved_games[appid]["detail"]["errors"])

            fresh = state.get_games(ME, force=False)
            self.assertTrue(fresh["from_snapshot"])
            error_detail = state.get_game_detail(ME, appids[1], force=False)
            self.assertEqual(error_detail["status"], "error")

            retried = state.get_game_detail(ME, appids[1], force=True)
            self.assertEqual(retried["status"], "ok")
            disk_state = load_state(self.config_path)
            self.assertEqual(disk_state["updated_at"], saved_timestamp)
            saved_games = {game["appid"]: game for game in disk_state["snapshot"]["games"]}
            self.assertEqual(saved_games[appids[1]]["detail"]["status"], "ok")

        second = state.complete_snapshot(ME)
        self.assertFalse(second["saved"])
        self.assertEqual(second["reason"], "没有进行中的更新")

    def test_expired_snapshot_reloads_from_steam(self):
        local = make_local()
        state = self.make_state(local)
        _, completed = self.run_refresh(state, make_client())
        old_timestamp = int(time.time()) - SNAPSHOT_TTL_SECONDS - 60
        disk_state = load_state(self.config_path)
        disk_state["updated_at"] = old_timestamp
        save_state(disk_state, self.config_path)

        restarted = self.make_state(local)
        fake_client = make_client()
        with mock.patch("app.SteamClient", return_value=fake_client):
            refreshed = restarted.get_games(ME, force=False)
            self.assertFalse(refreshed["from_snapshot"])
            self.assertTrue(refreshed["pending"])
            self.assertEqual(refreshed["updated_at"], old_timestamp)
            self.assertIn(("owned", ME, False), fake_client.calls)
            for game in refreshed["games"]:
                restarted.get_game_detail(ME, game["appid"], force=False)
            saved = restarted.complete_snapshot(ME)
            self.assertTrue(saved["saved"])
            self.assertGreater(saved["updated_at"], old_timestamp)
            self.assertGreater(saved["updated_at"], 0)

    def test_snapshot_ttl_and_identity_rules(self):
        local = make_local()
        state = self.make_state(local)
        state.snapshot = {
            "version": SNAPSHOT_VERSION,
            "steamid": ME,
            "language": "schinese",
            "games": [],
            "warnings": [],
        }
        state.updated_at = int(time.time()) - SNAPSHOT_TTL_SECONDS + 60
        self.assertTrue(state._snapshot_fresh(ME))
        state.updated_at = int(time.time()) - SNAPSHOT_TTL_SECONDS - 60
        self.assertFalse(state._snapshot_fresh(ME))
        state.updated_at = int(time.time())
        self.assertFalse(state._snapshot_fresh(OTHER))
        state.config["language"] = "english"
        self.assertFalse(state._snapshot_fresh(ME))
        state.config["language"] = "schinese"
        state.snapshot["version"] = 1
        self.assertFalse(state._snapshot_fresh(ME))

    def test_manual_force_refresh_bypasses_fresh_snapshot_and_updates_timestamp(self):
        local = make_local()
        state = self.make_state(local)
        self.run_refresh(state, make_client())
        disk_state = load_state(self.config_path)
        old_timestamp = int(time.time()) - 3600
        disk_state["updated_at"] = old_timestamp
        save_state(disk_state, self.config_path)

        restarted = self.make_state(local)
        with mock.patch("app.SteamClient", side_effect=AssertionError("不应调用 Steam API")):
            fresh_snapshot = restarted.get_games(ME, force=False)
        self.assertTrue(fresh_snapshot["from_snapshot"])
        fake_client = make_client()
        with mock.patch("app.SteamClient", return_value=fake_client):
            refreshed = restarted.get_games(ME, force=True)
            self.assertTrue(refreshed["pending"])
            self.assertFalse(refreshed["from_snapshot"])
            self.assertIn(("owned", ME, True), fake_client.calls)
            for game in refreshed["games"]:
                restarted.get_game_detail(ME, game["appid"], force=True)
            saved = restarted.complete_snapshot(ME)
        self.assertTrue(saved["saved"])
        self.assertGreater(saved["updated_at"], old_timestamp)
        reloaded = load_state(self.config_path)
        self.assertEqual(reloaded["updated_at"], saved["updated_at"])
        self.assertTrue(reloaded["snapshot"]["games"][0]["detail"]["has_achievements"])

    def test_config_update_keeps_snapshot_for_same_steamid_and_clears_for_other(self):
        local = make_local()
        state = self.make_state(local)
        self.run_refresh(state, make_client())
        saved_snapshot = state.snapshot
        saved_updated_at = state.updated_at

        class FakeProbe:
            def __init__(self, api_key, cache=None, language=None):
                self.api_key = api_key

            def resolve_steamid(self, value):
                return str(value)

            def get_owned_games(self, steamid, force=False):
                return []

            def get_player_summary(self, steamid, force=False):
                return {"personaname": "Tester"}

        with mock.patch("app.SteamClient", FakeProbe):
            result = state.update_config(None, ME)
            self.assertEqual(result["config"]["steamid"], ME)
            self.assertIs(state.snapshot, saved_snapshot)
            self.assertEqual(state.updated_at, saved_updated_at)
            result = state.update_config(None, OTHER)
            self.assertIsNone(state.snapshot)
            self.assertEqual(state.updated_at, 0)
            self.assertEqual(result["config"]["steamid"], OTHER)
        disk_state = load_state(self.config_path)
        self.assertIsNone(disk_state["snapshot"])
        self.assertEqual(disk_state["updated_at"], 0)
        self.assertEqual(disk_state["api_key"], "SECRET_KEY_1234")


if __name__ == "__main__":
    unittest.main()
