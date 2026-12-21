import copy
import unittest

from service import (
    Service,
    build_game_progress,
    infer_dlc_ownership,
    normalize_new_meta,
)
from steam_client import SteamAPIError

ME = "76561198000000000"
OTHER = "76561198000000001"


class FakeClient:
    def __init__(
        self,
        owned=None,
        recent=None,
        recent_error=None,
        metas=None,
        meta_errors=None,
        schemas=None,
        schema_errors=None,
        players=None,
        player_errors=None,
        users=None,
        user_errors=None,
        appdetails=None,
        appdetails_errors=None,
    ):
        self.owned = owned or []
        self.recent = recent or []
        self.recent_error = recent_error
        self.metas = metas or {}
        self.meta_errors = meta_errors or {}
        self.schemas = schemas or {}
        self.schema_errors = schema_errors or {}
        self.players = players or {}
        self.player_errors = player_errors or {}
        self.users = users or {}
        self.user_errors = user_errors or {}
        self.appdetails = appdetails or {}
        self.appdetails_errors = appdetails_errors or {}
        self.calls = []

    def get_owned_games(self, steamid, force=False):
        self.calls.append(("owned", steamid, force))
        return copy.deepcopy(self.owned)

    def get_recently_played_games(self, steamid, force=False):
        self.calls.append(("recent", steamid, force))
        if self.recent_error:
            raise self.recent_error
        return copy.deepcopy(self.recent)

    def get_game_achievements(self, appid, language=None, force=False):
        self.calls.append(("meta", appid, force))
        if appid in self.meta_errors:
            raise self.meta_errors[appid]
        return copy.deepcopy(self.metas.get(appid, {}))

    def get_schema_for_game(self, appid, language=None, force=False):
        self.calls.append(("schema", appid, force))
        if appid in self.schema_errors:
            raise self.schema_errors[appid]
        return copy.deepcopy(self.schemas.get(appid, []))

    def get_player_achievements(self, steamid, appid, language=None, force=False):
        self.calls.append(("player", appid, force))
        if appid in self.player_errors:
            raise self.player_errors[appid]
        return copy.deepcopy(self.players.get(appid, []))

    def get_user_achievements(self, steamid, appid, force=False):
        self.calls.append(("user", appid, force))
        if appid in self.user_errors:
            raise self.user_errors[appid]
        return copy.deepcopy(self.users.get(appid, {}))

    def get_app_details(self, appid, language=None, cc="cn", force=False):
        self.calls.append(("appdetails", appid, force))
        if appid in self.appdetails_errors:
            raise self.appdetails_errors[appid]
        return copy.deepcopy(self.appdetails.get(appid))


def make_meta(achievements, groups):
    return {"achievements": achievements, "groups": groups}


def ach(name, groupid=0, unlocked_key=None, internal_key=None, archived=False):
    return {
        "internal_name": name,
        "localized_name": name,
        "groupid": groupid,
        "internal_key": internal_key,
        "archived": archived,
        "hidden": False,
    }


def group(groupid, name="", dlcappid=0, order=0, archived=False, developeronly=False, ispublic=True):
    return {
        "groupid": groupid,
        "localized_name": name,
        "dlc_appid": dlcappid,
        "order": order,
        "archived": archived,
        "developeronly": developeronly,
        "ispublic": ispublic,
    }


def raw_group(groupid, name="", dlcappid=0, order=0, archived=False, developeronly=False, ispublic=True):
    return {
        "groupid": groupid,
        "localized_name": name,
        "dlcappid": dlcappid,
        "order": order,
        "archived": archived,
        "developeronly": developeronly,
        "ispublic": ispublic,
    }


def make_local(installed=None, local_apps=None, warnings=None):
    return {
        "detected_steamid": ME,
        "detected_persona": "Tester",
        "installed": installed or {},
        "local_apps": local_apps or {},
        "warnings": warnings or [],
    }


class ProgressTests(unittest.TestCase):
    def test_dlc_groups_counts_archived_and_ownership(self):
        meta = make_meta(
            [
                ach("a1"),
                ach("a2"),
                ach("b1", 1),
                ach("b2", 1),
                ach("c1", 2),
                ach("c2", 2),
                ach("d1", 3),
                ach("e1", 4),
                ach("f1", 5),
                ach("g1", 6),
                ach("h1", 7),
                ach("i1", 8),
                ach("arch", 0, archived=True),
            ],
            [
                group(0, "", 0, 0),
                group(1, "DLC One", 111, 1),
                group(2, "DLC Two", 222, 2),
                group(3, "DLC Three", 333, 3),
                group(4, "DLC Four", 444, 4),
                group(5, "DLC Five", 555, 5),
                group(6, "Archived DLC", 666, 6, archived=True),
                group(7, "Dev DLC", 777, 7, developeronly=True),
                group(8, "Hidden DLC", 888, 8, ispublic=False),
            ],
        )
        unlock = {
            "mode": "name",
            "values": {"a1": True, "b1": True, "c1": True, "a2": False, "b2": False, "c2": False},
        }
        context = {
            "owned_appids": {111},
            "installed": {333: {"last_owner": OTHER}},
            "local_apps": {444: {"playtime": 1}},
            "steamid": ME,
        }
        progress = build_game_progress(meta, unlock, context)
        self.assertEqual(progress["base"]["total"], 2)
        self.assertEqual(progress["base"]["completed"], 1)
        self.assertEqual(progress["base"]["percent"], 50.0)

        groups = progress["dlc_groups"]
        self.assertEqual([item["name"] for item in groups], [
            "DLC One",
            "DLC Two",
            "DLC Three",
            "DLC Four",
            "DLC Five",
        ])
        by_name = {item["name"]: item for item in groups}
        self.assertEqual(by_name["DLC One"]["ownership"]["status"], "owned")
        self.assertEqual(by_name["DLC Two"]["ownership"]["status"], "played")
        self.assertEqual(by_name["DLC Three"]["ownership"]["status"], "family_local")
        self.assertEqual(by_name["DLC Four"]["ownership"]["status"], "local")
        self.assertEqual(by_name["DLC Five"]["ownership"]["status"], "unknown")
        self.assertEqual(by_name["DLC One"]["completed"], 1)
        self.assertEqual(by_name["DLC One"]["total"], 2)
        self.assertEqual(by_name["DLC Two"]["completed"], 1)
        self.assertEqual(by_name["DLC Three"]["completed"], 0)
        self.assertEqual(
            progress["overall"],
            {"total": 9, "completed": 3, "percent": 33.3, "full_time": 0},
        )

    def test_unlock_by_internal_key(self):
        meta = make_meta(
            [ach("a", internal_key=10), ach("b", internal_key=20)],
            [group(0)],
        )
        unlock = {"mode": "key", "values": {10: True, 20: False}}
        progress = build_game_progress(meta, unlock, {})
        self.assertEqual(progress["base"]["total"], 2)
        self.assertEqual(progress["base"]["completed"], 1)
        self.assertEqual(progress["overall"]["percent"], 50.0)

    def test_full_achievement_times_use_latest_unlock_time(self):
        meta = make_meta(
            [
                ach("a1"),
                ach("a2"),
                ach("b1", 1),
                ach("b2", 1),
                ach("c1", 2),
                ach("c2", 2),
            ],
            [
                group(0, "", 0, 0),
                group(1, "DLC One", 111, 1),
                group(2, "DLC Two", 222, 2),
            ],
        )
        unlock = {
            "mode": "name",
            "values": {
                "a1": {"achieved": True, "unlocktime": 100},
                "a2": {"achieved": True, "unlocktime": 300},
                "b1": {"achieved": True, "unlocktime": 200},
                "b2": {"achieved": True, "unlocktime": 500},
                "c1": {"achieved": True, "unlocktime": 600},
                "c2": {"achieved": False, "unlocktime": 0},
            },
        }
        progress = build_game_progress(meta, unlock, {})
        self.assertEqual(progress["base"]["full_time"], 300)
        self.assertEqual(progress["dlc_groups"][0]["full_time"], 500)
        self.assertEqual(progress["dlc_groups"][1]["full_time"], 0)
        self.assertEqual(progress["overall"]["full_time"], 0)

        unlock["values"]["c2"] = {"achieved": True, "unlocktime": 700}
        completed = build_game_progress(meta, unlock, {})
        self.assertEqual(completed["base"]["full_time"], 300)
        self.assertEqual(completed["dlc_groups"][1]["full_time"], 700)
        self.assertEqual(completed["overall"]["full_time"], 700)

    def test_unknown_group_does_not_contaminate_base_full_time(self):
        meta = make_meta(
            [ach("a1"), ach("a2"), ach("dlc_unknown", 5)],
            [group(0, "", 0, 0)],
        )
        unlock = {
            "mode": "name",
            "values": {
                "a1": {"achieved": True, "unlocktime": 100},
                "a2": {"achieved": True, "unlocktime": 300},
                "dlc_unknown": {"achieved": True, "unlocktime": 900},
            },
        }
        progress = build_game_progress(meta, unlock, {})
        self.assertEqual(progress["base"]["total"], 2)
        self.assertEqual(progress["base"]["completed"], 2)
        self.assertEqual(progress["base"]["full_time"], 300)
        self.assertEqual(len(progress["dlc_groups"]), 1)
        extra = progress["dlc_groups"][0]
        self.assertEqual(extra["groupid"], 5)
        self.assertEqual(extra["name"], "扩展内容 5")
        self.assertEqual(extra["full_time"], 900)
        self.assertEqual(progress["overall"]["full_time"], 900)

    def test_ownership_inference_variants(self):
        context = {
            "owned_appids": {"111"},
            "installed": {222: {"last_owner": ME}, 333: {"last_owner": OTHER}},
            "local_apps": {444: {"playtime": 1}},
            "steamid": ME,
        }
        self.assertEqual(infer_dlc_ownership(111, 0, context)["status"], "owned")
        self.assertEqual(infer_dlc_ownership(999, 1, context)["status"], "played")
        self.assertEqual(infer_dlc_ownership(222, 0, context)["status"], "local")
        self.assertEqual(infer_dlc_ownership(333, 0, context)["status"], "family_local")
        self.assertEqual(infer_dlc_ownership(444, 0, context)["status"], "local")
        self.assertEqual(infer_dlc_ownership(555, 0, context)["status"], "unknown")
        self.assertEqual(infer_dlc_ownership(0, 0, context)["status"], "unknown")

    def test_normalize_new_meta_and_empty_schema(self):
        meta = normalize_new_meta(
            {
                "achievements": [
                    {
                        "internal_name": "a",
                        "localized_name": "A",
                        "groupid": 1,
                        "internal_key": 5,
                        "hidden": 0,
                    }
                ],
                "groups": [
                    {"groupid": 1, "localized_name": "DLC", "dlcappid": 99, "ispublic": True}
                ],
            }
        )
        self.assertEqual(meta["achievements"][0]["internal_key"], 5)
        self.assertEqual(meta["groups"][0]["dlc_appid"], 99)
        self.assertEqual(meta["source"], "grouped")


class ServiceListTests(unittest.TestCase):
    def test_list_games_merges_sources_and_filters_local_extras(self):
        owned = [
            {"appid": 10, "name": "Owned A", "playtime_forever": 100, "has_community_visible_stats": True},
            {"appid": 20, "name": "Owned B", "playtime_forever": 0, "has_community_visible_stats": False},
        ]
        recent = [
            {"appid": 10, "name": "Owned A", "playtime_forever": 120},
            {"appid": 30, "name": "Recent C", "playtime_forever": 50},
        ]
        local = make_local(
            installed={
                20: {"name": "Owned B", "last_owner": ME},
                40: {"name": "Family D", "last_owner": OTHER},
                50: {"name": "Installed E", "last_owner": ME},
            },
            local_apps={
                10: {"playtime": 200, "last_played": 1},
                30: {"playtime": 60, "last_played": 2},
                40: {"playtime": 20, "last_played": 3},
                50: {"playtime": 5, "last_played": 4},
                60: {"playtime": 70, "last_played": 5},
                61: {"playtime": 0, "last_played": 6},
                70: {"playtime": 0, "last_played": 0},
            },
        )
        client = FakeClient(
            owned=owned,
            recent=recent,
            metas={60: {"achievements": [ach("x")], "groups": [group(0)]}, 61: {}},
        )
        service = Service(client, local_scanner=lambda steamid=None: copy.deepcopy(local))
        result = service.list_games(ME)
        games = {item["appid"]: item for item in result["games"]}
        self.assertEqual(set(games), {10, 20, 30, 40, 50, 60})
        self.assertEqual(games[10]["sources"], ["owned", "recent"])
        self.assertEqual(games[10]["playtime_forever"], 120)
        self.assertEqual(games[20]["sources"], ["owned"])
        self.assertEqual(games[30]["sources"], ["recent", "local_played"])
        self.assertEqual(games[30]["playtime_forever"], 60)
        self.assertEqual(games[40]["sources"], ["local_installed", "family_local", "local_played"])
        self.assertEqual(games[40]["playtime_forever"], 20)
        self.assertEqual(games[50]["sources"], ["local_installed", "local_played"])
        self.assertEqual(games[50]["playtime_forever"], 5)
        self.assertEqual(games[60]["sources"], ["local_played"])
        self.assertEqual(games[60]["playtime_forever"], 70)
        self.assertEqual(games[60]["name"], "")
        meta_calls = {call[1] for call in client.calls if call[0] == "meta"}
        self.assertEqual(meta_calls, {60, 61})
        self.assertEqual(result["counts"], {"total": 6, "owned": 2, "extra": 4})

    def test_list_games_recent_and_local_warnings(self):
        local = make_local(warnings=["本地警告"])
        client = FakeClient(
            owned=[{"appid": 10, "name": "A", "playtime_forever": 5, "has_community_visible_stats": True}],
            recent_error=SteamAPIError("最近不可用"),
        )
        service = Service(client, local_scanner=lambda steamid=None: copy.deepcopy(local))
        result = service.list_games(ME)
        self.assertEqual(len(result["games"]), 1)
        joined = " ".join(result["warnings"])
        self.assertIn("最近不可用", joined)
        self.assertIn("本地警告", joined)


class ServiceDetailTests(unittest.TestCase):
    def make_detail_service(self, **kwargs):
        local = kwargs.pop("local", make_local())
        client = FakeClient(**kwargs)
        service = Service(client, local_scanner=lambda steamid=None: copy.deepcopy(local))
        return service, client

    def test_grouped_detail_progress_and_ownership(self):
        meta = make_meta(
            [
                ach("a1"),
                ach("b1", 1),
                ach("c1", 2),
            ],
            [
                raw_group(0, "", 0, 0),
                raw_group(1, "DLC One", 111, 1),
                raw_group(2, "DLC Two", 222, 2),
            ],
        )
        players = {
            10: [
                {"apiname": "a1", "achieved": True, "unlocktime": 100},
                {"apiname": "b1", "achieved": True, "unlocktime": 200},
                {"apiname": "c1", "achieved": False, "unlocktime": 0},
            ]
        }
        local = make_local(installed={222: {"name": "DLC Two", "last_owner": OTHER}})
        service, _ = self.make_detail_service(
            owned=[{"appid": 10, "name": "Game", "playtime_forever": 123, "has_community_visible_stats": True}],
            metas={10: meta},
            players=players,
            local=local,
        )
        detail = service.get_game_detail(ME, 10)
        self.assertEqual(detail["status"], "ok")
        self.assertTrue(detail["has_achievements"])
        self.assertEqual(detail["base"]["total"], 1)
        self.assertEqual(detail["base"]["completed"], 1)
        self.assertEqual(detail["base"]["full_time"], 100)
        self.assertEqual(len(detail["dlc_groups"]), 2)
        self.assertEqual(detail["dlc_groups"][0]["ownership"]["status"], "played")
        self.assertEqual(detail["dlc_groups"][1]["ownership"]["status"], "family_local")
        self.assertEqual(
            detail["overall"],
            {"total": 3, "completed": 2, "percent": 66.7, "full_time": 0},
        )
        self.assertEqual(detail["name"], "Game")
        self.assertIn("header.jpg", detail["header_image"])
        self.assertEqual(detail["sources"], ["owned"])

    def test_schema_fallback_when_grouped_endpoint_fails(self):
        service, _ = self.make_detail_service(
            owned=[{"appid": 10, "name": "Game", "playtime_forever": 0, "has_community_visible_stats": True}],
            meta_errors={10: SteamAPIError("HTTP 404")},
            schemas={
                10: [
                    {"name": "ACH_A", "displayName": "A", "hidden": 0},
                    {"name": "ACH_B", "displayName": "B", "hidden": 1},
                ]
            },
            players={
                10: [
                    {"apiname": "ACH_A", "achieved": True, "unlocktime": 0},
                    {"apiname": "ACH_B", "achieved": False, "unlocktime": 0},
                ]
            },
        )
        detail = service.get_game_detail(ME, 10)
        self.assertEqual(detail["status"], "ok")
        self.assertTrue(detail["has_achievements"])
        self.assertEqual(detail["base"]["total"], 2)
        self.assertEqual(detail["base"]["completed"], 1)
        self.assertEqual(detail["dlc_groups"], [])
        self.assertTrue(any("回退" in warning for warning in detail["warnings"]))

    def test_unlock_falls_back_to_new_user_achievements(self):
        meta = make_meta(
            [ach("a", internal_key=1), ach("b", internal_key=2)],
            [group(0)],
        )
        service, _ = self.make_detail_service(
            owned=[{"appid": 10, "name": "Game", "playtime_forever": 0, "has_community_visible_stats": True}],
            metas={10: meta},
            player_errors={10: SteamAPIError("Steam 个人资料或游戏详情未公开，无法读取成就")},
            users={
                10: {
                    "achievements": [
                        {"internal_key": 1, "unlocked": True, "unlock_time": 111},
                        {"internal_key": 2, "unlocked": True, "unlock_time": 222},
                    ]
                }
            },
        )
        detail = service.get_game_detail(ME, 10)
        self.assertEqual(detail["status"], "ok")
        self.assertTrue(detail["has_achievements"])
        self.assertEqual(detail["base"]["completed"], 2)
        self.assertEqual(detail["base"]["full_time"], 222)
        self.assertEqual(detail["overall"]["full_time"], 222)
        self.assertTrue(any("新接口" in warning for warning in detail["warnings"]))

    def test_unlock_partial_classic_uses_new_api_for_more_complete_data(self):
        meta = make_meta(
            [ach("a", internal_key=1), ach("b", 1, internal_key=2)],
            [raw_group(0), raw_group(1, "DLC One", 111, 1)],
        )
        service, _ = self.make_detail_service(
            owned=[{"appid": 10, "name": "Game", "playtime_forever": 0, "has_community_visible_stats": True}],
            metas={10: meta},
            players={10: [{"apiname": "a", "achieved": True}]},
            users={
                10: {
                    "achievements": [
                        {"internal_key": 1, "unlocked": True},
                        {"internal_key": 2, "unlocked": True},
                    ]
                }
            },
        )
        detail = service.get_game_detail(ME, 10)
        self.assertEqual(detail["status"], "ok")
        self.assertEqual(detail["base"]["completed"], 1)
        self.assertEqual(detail["dlc_groups"][0]["completed"], 1)
        self.assertEqual(detail["dlc_groups"][0]["ownership"]["status"], "played")
        self.assertTrue(any("新接口" in warning for warning in detail["warnings"]))

    def test_unlock_failure_reports_error(self):
        meta = make_meta([ach("a")], [group(0)])
        service, _ = self.make_detail_service(
            owned=[{"appid": 10, "name": "Game", "playtime_forever": 0, "has_community_visible_stats": True}],
            metas={10: meta},
            player_errors={10: SteamAPIError("Steam 个人资料或游戏详情未公开，无法读取成就")},
            users={10: {}},
        )
        detail = service.get_game_detail(ME, 10)
        self.assertEqual(detail["status"], "error")
        self.assertFalse(detail["has_achievements"])
        self.assertTrue(detail["errors"])
        self.assertIn("未公开", " ".join(detail["errors"]))

    def test_no_stats_owned_game_skips_api_calls(self):
        service, client = self.make_detail_service(
            owned=[{"appid": 10, "name": "No Ach", "playtime_forever": 0, "has_community_visible_stats": False}],
        )
        detail = service.get_game_detail(ME, 10)
        self.assertEqual(detail["status"], "ok")
        self.assertFalse(detail["has_achievements"])
        self.assertEqual([call for call in client.calls if call[0] in ("meta", "player")], [])

    def test_grouped_empty_response_falls_back_to_schema(self):
        service, client = self.make_detail_service(
            owned=[{"appid": 10, "name": "Game", "playtime_forever": 0, "has_community_visible_stats": True}],
            metas={10: {}},
            schemas={10: [{"name": "A", "displayName": "A"}]},
            players={10: [{"apiname": "A", "achieved": True}]},
        )
        detail = service.get_game_detail(ME, 10)
        self.assertEqual(detail["status"], "ok")
        self.assertTrue(detail["has_achievements"])
        self.assertEqual(detail["base"]["completed"], 1)
        self.assertTrue(any("回退" in warning for warning in detail["warnings"]))

    def test_extra_non_game_hidden_via_appdetails(self):
        local = make_local(
            local_apps={60: {"playtime": 70, "last_played": 1}},
        )
        service, client = self.make_detail_service(
            owned=[],
            metas={60: make_meta([ach("x")], [group(0)])},
            players={60: [{"apiname": "x", "achieved": True}]},
            appdetails={60: {"type": "dlc", "name": "Some DLC"}},
            local=local,
        )
        listed = service.list_games(ME)
        self.assertEqual([item["appid"] for item in listed["games"]], [60])
        detail = service.get_game_detail(ME, 60)
        self.assertFalse(detail["is_game"])
        self.assertEqual(detail["name"], "Some DLC")
        self.assertTrue(any(call[0] == "appdetails" and call[1] == 60 for call in client.calls))

    def test_extra_game_detail_uses_appdetails_name_and_cover(self):
        local = make_local(
            local_apps={60: {"playtime": 70, "last_played": 1}},
        )
        service, _ = self.make_detail_service(
            owned=[],
            metas={60: make_meta([ach("x")], [group(0)])},
            players={60: [{"apiname": "x", "achieved": True}]},
            appdetails={
                60: {
                    "type": "game",
                    "name": "Family Game",
                    "header_image": "https://example.com/header.jpg",
                }
            },
            local=local,
        )
        detail = service.get_game_detail(ME, 60)
        self.assertTrue(detail["is_game"])
        self.assertEqual(detail["name"], "Family Game")
        self.assertEqual(detail["header_image"], "https://example.com/header.jpg")
        self.assertEqual(detail["base"]["completed"], 1)

    def test_owned_game_does_not_call_appdetails(self):
        service, client = self.make_detail_service(
            owned=[{"appid": 10, "name": "Owned", "playtime_forever": 0, "has_community_visible_stats": True}],
            metas={10: make_meta([ach("x")], [group(0)])},
            players={10: [{"apiname": "x", "achieved": True}]},
        )
        detail = service.get_game_detail(ME, 10)
        self.assertFalse(any(call[0] == "appdetails" for call in client.calls))
        self.assertTrue(detail["is_owned"])


if __name__ == "__main__":
    unittest.main()
