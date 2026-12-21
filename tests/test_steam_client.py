import io
import json
import tempfile
import unittest
import urllib.error
from collections import deque
from pathlib import Path

from cache import Cache
from steam_client import SteamAPIError, SteamClient, _parse_steamid_input


class FakeResponse:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeOpener:
    def __init__(self, responses):
        self.responses = deque(responses)
        self.requests = []
        self.timeouts = []

    def __call__(self, request, timeout=None):
        self.requests.append(request.full_url)
        self.timeouts.append(timeout)
        item = self.responses.popleft()
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(request)
        return FakeResponse(item)


def http_error(url, code):
    return urllib.error.HTTPError(url, code, "error", {}, io.BytesIO(b""))


class SteamClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cache = Cache(Path(self.temp.name) / "cache")

    def tearDown(self):
        self.temp.cleanup()

    def make_client(self, responses, api_key="KEY123456789"):
        opener = FakeOpener(responses)
        sleeps = []
        client = SteamClient(
            api_key,
            cache=self.cache,
            opener=opener,
            api_min_interval=0,
            store_min_interval=0,
        )
        client._sleep = sleeps.append
        return client, opener, sleeps

    def test_parse_steamid_input(self):
        self.assertEqual(_parse_steamid_input("76561198000000000"), ("76561198000000000", None))
        self.assertEqual(
            _parse_steamid_input("https://steamcommunity.com/profiles/76561198000000000/games"),
            ("76561198000000000", None),
        )
        self.assertEqual(
            _parse_steamid_input("https://steamcommunity.com/id/someone/?tab=all"),
            (None, "someone"),
        )
        self.assertEqual(_parse_steamid_input("someone"), (None, "someone"))
        self.assertEqual(_parse_steamid_input("not a valid input!"), (None, None))
        self.assertEqual(_parse_steamid_input(""), (None, None))

    def test_resolve_steamid_numeric_and_vanity(self):
        client, opener, _ = self.make_client(
            [{"response": {"success": 1, "steamid": "76561198000000001"}}]
        )
        self.assertEqual(client.resolve_steamid("76561198000000000"), "76561198000000000")
        self.assertEqual(opener.requests, [])
        self.assertEqual(client.resolve_steamid("vanity"), "76561198000000001")
        self.assertIn("ISteamUser/ResolveVanityURL/v1/", opener.requests[0])
        self.assertIn("vanityurl=vanity", opener.requests[0])
        with self.assertRaises(SteamAPIError):
            client.resolve_steamid("bad id!")

    def test_resolve_vanity_not_found(self):
        client, _, _ = self.make_client(
            [{"response": {"success": 42, "message": "No match"}}]
        )
        with self.assertRaises(SteamAPIError) as ctx:
            client.resolve_steamid("missing")
        self.assertIn("No match", str(ctx.exception))

    def test_owned_games_normalization_cache_and_force(self):
        payload = {
            "response": {
                "game_count": 2,
                "games": [
                    {
                        "appid": 10,
                        "name": "Game A",
                        "playtime_forever": 30,
                        "has_community_visible_stats": True,
                    },
                    {"appid": 20, "name": "Game B"},
                ],
            }
        }
        client, opener, _ = self.make_client([payload, payload])
        games = client.get_owned_games("76561198000000000")
        self.assertEqual([game["appid"] for game in games], [10, 20])
        self.assertEqual(games[0]["has_community_visible_stats"], True)
        self.assertIsNone(games[1]["has_community_visible_stats"])
        client.get_owned_games("76561198000000000")
        self.assertEqual(len(opener.requests), 1)
        client.get_owned_games("76561198000000000", force=True)
        self.assertEqual(len(opener.requests), 2)
        self.assertIn("include_appinfo=1", opener.requests[0])

    def test_private_profile_owned_games_raises(self):
        client, _, _ = self.make_client([{"response": {}}])
        with self.assertRaises(SteamAPIError) as ctx:
            client.get_owned_games("76561198000000000")
        self.assertIn("游戏详情", str(ctx.exception))

    def test_recently_played_empty_response(self):
        client, _, _ = self.make_client([{"response": {}}])
        self.assertEqual(client.get_recently_played_games("76561198000000000"), [])

    def test_game_achievements_cached_by_language(self):
        payload = {"response": {"achievements": [{"internal_name": "a"}], "groups": []}}
        client, opener, _ = self.make_client([payload, payload])
        first = client.get_game_achievements(100)
        second = client.get_game_achievements(100)
        self.assertEqual(first, payload["response"])
        self.assertEqual(second, payload["response"])
        self.assertEqual(len(opener.requests), 1)
        client.get_game_achievements(100, language="english")
        self.assertEqual(len(opener.requests), 2)
        self.assertIn("language=schinese", opener.requests[0])
        self.assertIn("language=english", opener.requests[1])

    def test_schema_and_player_achievements(self):
        schema = {
            "game": {
                "availableGameStats": {
                    "achievements": [{"name": "ACH_1", "displayName": "One"}]
                }
            }
        }
        player = {
            "playerstats": {
                "success": True,
                "achievements": [{"apiname": "ACH_1", "achieved": 1, "unlocktime": 123}],
            }
        }
        client, opener, _ = self.make_client([schema, player])
        raw = client.get_schema_for_game(100)
        self.assertEqual(raw[0]["name"], "ACH_1")
        rows = client.get_player_achievements("76561198000000000", 100)
        self.assertEqual(rows, [{"apiname": "ACH_1", "achieved": True, "unlocktime": 123}])
        self.assertIn("l=schinese", opener.requests[0])
        self.assertIn("l=schinese", opener.requests[1])

    def test_player_achievements_error_mapping(self):
        client, _, _ = self.make_client(
            [{"playerstats": {"success": False, "error": "Profile is not public"}}]
        )
        with self.assertRaises(SteamAPIError) as ctx:
            client.get_player_achievements("76561198000000000", 100)
        self.assertIn("未公开", str(ctx.exception))
        self.assertIn("未公开", ctx.exception.message)

        client2, _, _ = self.make_client(
            [{"playerstats": {"success": False, "error": "Requested app has no stats"}}]
        )
        with self.assertRaises(SteamAPIError) as ctx2:
            client2.get_player_achievements("76561198000000000", 100)
        self.assertIn("没有可读取", str(ctx2.exception))

    def test_user_achievements_raw(self):
        payload = {"response": {"achievements": [{"internal_key": 1, "unlocked": True}]}}
        client, _, _ = self.make_client([payload])
        result = client.get_user_achievements("76561198000000000", 100)
        self.assertEqual(result["achievements"][0]["internal_key"], 1)

    def test_retry_on_server_error_and_rate_limit(self):
        ok_payload = {"response": {"achievements": [], "groups": []}}
        url = "https://api.steampowered.com/x"
        client, opener, sleeps = self.make_client(
            [http_error(url, 429), http_error(url, 503), ok_payload]
        )
        result = client.get_game_achievements(100)
        self.assertEqual(result, ok_payload["response"])
        self.assertEqual(len(opener.requests), 3)
        self.assertEqual(len(sleeps), 2)
        self.assertGreater(sleeps[1], sleeps[0])

    def test_transient_forbidden_on_player_achievements_is_retried(self):
        url = "https://api.steampowered.com/x"
        payload = {
            "playerstats": {
                "success": True,
                "achievements": [{"apiname": "A", "achieved": 1, "unlocktime": 0}],
            }
        }
        client, opener, sleeps = self.make_client(
            [http_error(url, 403), http_error(url, 403), payload]
        )
        rows = client.get_player_achievements("76561198000000000", 100)
        self.assertEqual(rows[0]["apiname"], "A")
        self.assertEqual(len(opener.requests), 3)
        self.assertEqual(len(sleeps), 2)

        client2, opener2, sleeps2 = self.make_client(
            [http_error(url, 403), http_error(url, 403), http_error(url, 403)]
        )
        with self.assertRaises(SteamAPIError) as ctx:
            client2.get_player_achievements("76561198000000000", 101)
        self.assertIn("403", str(ctx.exception))
        self.assertNotIn("API Key", str(ctx.exception))
        self.assertEqual(len(opener2.requests), 3)

    def test_invalid_key_fails_without_retry_and_hides_key(self):
        secret = "SUPERSECRETKEY"
        client, opener, sleeps = self.make_client(
            [http_error("https://api.steampowered.com/x", 403)], api_key=secret
        )
        with self.assertRaises(SteamAPIError) as ctx:
            client.get_owned_games("76561198000000000")
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(sleeps, [])
        self.assertIn("API Key", str(ctx.exception))
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn(f"key={secret}", opener.requests[0])

    def test_network_error_message_and_retry(self):
        url = "https://api.steampowered.com/x"
        client, opener, sleeps = self.make_client(
            [urllib.error.URLError("offline"), urllib.error.URLError("offline"), {"response": {}}]
        )
        result = client.get_game_achievements(100)
        self.assertEqual(result, {})
        self.assertEqual(len(opener.requests), 3)
        self.assertEqual(len(sleeps), 2)

    def test_app_details(self):
        payload = {
            "123": {
                "success": True,
                "data": {"type": "game", "name": "Store Game", "header_image": "https://img"},
            }
        }
        client, opener, _ = self.make_client([payload])
        data = client.get_app_details(123)
        self.assertEqual(data["name"], "Store Game")
        self.assertIn("store.steampowered.com/api/appdetails", opener.requests[0])
        self.assertNotIn("key=", opener.requests[0])
        client.get_app_details(123)
        self.assertEqual(len(opener.requests), 1)

    def test_app_details_unsuccessful(self):
        client, _, _ = self.make_client([{"123": {"success": False}}])
        self.assertIsNone(client.get_app_details(123))


if __name__ == "__main__":
    unittest.main()
