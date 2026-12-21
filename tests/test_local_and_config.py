import tempfile
import unittest
from pathlib import Path

import steam_local
from config import load_config, mask_api_key, public_config, save_config
from cache import Cache
from vdf import get_ci, parse_vdf


class VdfTests(unittest.TestCase):
    def test_nested_objects_quotes_and_comments(self):
        text = r'''
        // line comment
        "root"
        {
            "name" "Hello \"Steam\""
            "path" "C:\\Games\\Steam"
            "nested"
            {
                "value" "42"
                unquoted value
            }
        }
        '''
        data = parse_vdf(text)
        root = data["root"]
        self.assertEqual(root["name"], 'Hello "Steam"')
        self.assertEqual(root["path"], "C:\\Games\\Steam")
        self.assertEqual(root["nested"]["value"], "42")
        self.assertEqual(root["nested"]["unquoted"], "value")
        self.assertEqual(get_ci(root, "NAME"), 'Hello "Steam"')
        self.assertIsNone(get_ci(root, "missing"))


class SteamLocalTests(unittest.TestCase):
    def _make_fixture(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        config_dir = root / "config"
        config_dir.mkdir(parents=True)
        steamapps = root / "steamapps"
        steamapps.mkdir()
        account_id = 123
        steamid = str(steam_local.STEAMID64_BASE + account_id)
        other_owner = "76561198000000001"

        (config_dir / "loginusers.vdf").write_text(
            '"users"\n{\n'
            f'  "{steamid}"\n  {{\n    "PersonaName" "Tester"\n    "MostRecent" "1"\n  }}\n'
            "}\n",
            encoding="utf-8",
        )
        second = root / "SecondLibrary"
        (second / "steamapps").mkdir(parents=True)
        (steamapps / "libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n'
            f'  "0"\n  {{\n    "path" "{root}"\n  }}\n'
            f'  "1"\n  {{\n    "path" "{second}"\n  }}\n'
            "}\n",
            encoding="utf-8",
        )
        (steamapps / "appmanifest_100.acf").write_text(
            '"AppState"\n{\n  "appid" "100"\n  "name" "Owned Local"\n'
            f'  "LastOwner" "{steamid}"\n  "SizeOnDisk" "1234"\n'
            '  "LastPlayed" "1700000000"\n}\n',
            encoding="utf-8",
        )
        (second / "steamapps" / "appmanifest_200.acf").write_text(
            '"AppState"\n{\n  "appid" "200"\n  "name" "Family Local"\n'
            f'  "LastOwner" "{other_owner}"\n  "SizeOnDisk" "5678"\n}}\n',
            encoding="utf-8",
        )
        user_config = root / "userdata" / str(account_id) / "config"
        user_config.mkdir(parents=True)
        (user_config / "localconfig.vdf").write_text(
            '"UserLocalConfigStore"\n{\n'
            '  "Software"\n  {\n    "Valve"\n    {\n      "Steam"\n      {\n        "apps"\n        {\n'
            '          "100"\n          {\n            "Playtime" "120"\n            "LastPlayed" "1700000001"\n          }\n'
            '          "300"\n          {\n            "Playtime" "45"\n            "LastPlayed" "1700000002"\n          }\n'
            '          "760"\n          {\n            "cloud"\n            {\n              "quota_bytes" "1"\n            }\n          }\n'
            "        }\n      }\n    }\n  }\n}\n",
            encoding="utf-8",
        )
        return temp, root, steamid, other_owner

    def test_scan_local_steam(self):
        temp, root, steamid, other_owner = self._make_fixture()
        try:
            info = steam_local.scan_local_steam(root=root)
            self.assertEqual(info["detected_steamid"], steamid)
            self.assertEqual(info["detected_persona"], "Tester")
            self.assertEqual(set(info["installed"]), {100, 200})
            self.assertEqual(info["installed"][100]["last_owner"], steamid)
            self.assertEqual(info["installed"][200]["last_owner"], other_owner)
            self.assertEqual(info["installed"][200]["name"], "Family Local")
            self.assertEqual(info["local_apps"][100]["playtime"], 120)
            self.assertEqual(info["local_apps"][300]["playtime"], 45)
            self.assertIn(760, info["local_apps"])
            self.assertEqual(info["local_apps"][760]["playtime"], 0)
            self.assertEqual(info["warnings"], [])
            self.assertEqual(
                steam_local.scan_localconfig_apps(root, "76561198000000009"), {}
            )
        finally:
            temp.cleanup()

    def test_scan_missing_root_is_graceful(self):
        info = steam_local.scan_local_steam(root="/tmp/definitely-missing-steam-root-xyz")
        self.assertEqual(info["installed"], {})
        self.assertEqual(info["local_apps"], {})
        self.assertTrue(info["warnings"])


class ConfigAndCacheTests(unittest.TestCase):
    def test_config_round_trip_and_public_masking(self):
        temp = tempfile.TemporaryDirectory()
        try:
            path = Path(temp.name) / "config.local.json"
            self.assertEqual(load_config(path)["api_key"], "")
            saved = save_config(
                {"api_key": "ABCDEF1234567890", "steamid": "76561198000000000", "language": "schinese"},
                path,
            )
            self.assertEqual(saved["api_key"], "ABCDEF1234567890")
            loaded = load_config(path)
            self.assertEqual(loaded["steamid"], "76561198000000000")
            public = public_config(
                loaded,
                {
                    "steam_root": "/tmp/steam",
                    "detected_steamid": "76561198000000000",
                    "detected_persona": "Tester",
                    "installed": {"1": {}},
                    "local_apps": {"1": {}, "2": {}},
                },
            )
            self.assertTrue(public["has_api_key"])
            self.assertNotIn("ABCDEF1234567890", str(public))
            self.assertEqual(public["api_key_hint"], "••••7890")
            self.assertTrue(public["steam_root_found"])
            self.assertEqual(public["installed_count"], 1)
            self.assertEqual(public["local_app_count"], 2)
            self.assertEqual(mask_api_key("short"), "已保存")
            self.assertEqual(mask_api_key(""), "")
        finally:
            temp.cleanup()

    def test_cache_ttl_and_clear(self):
        temp = tempfile.TemporaryDirectory()
        try:
            cache = Cache(temp.name)
            cache.set("some/key:1", {"value": 1})
            self.assertEqual(cache.get("some/key:1"), {"value": 1})
            self.assertIsNone(cache.get("some/key:1", max_age=-1))
            cache.delete("some/key:1")
            self.assertIsNone(cache.get("some/key:1"))
            cache.set("a", 1)
            cache.set("b", 2)
            cache.clear()
            self.assertIsNone(cache.get("a"))
            self.assertIsNone(cache.get("b"))
        finally:
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
