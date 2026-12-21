import threading
import time
from concurrent.futures import ThreadPoolExecutor

from steam_client import SteamAPIError

HEADER_IMAGE_BASE = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"
SOURCE_ORDER = ["owned", "recent", "local_installed", "family_local", "local_played"]
DEFAULT_WORKERS = 6


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _percent(completed, total):
    if not total:
        return 0.0
    return round(completed / total * 100, 1)


def _header_image(appid):
    return HEADER_IMAGE_BASE.format(appid=appid)


def _find_item(container, key):
    if not container:
        return None
    if key in container:
        return container[key]
    if str(key) in container:
        return container[str(key)]
    try:
        return container[int(key)]
    except (TypeError, ValueError, KeyError):
        return None


def normalize_new_meta(response):
    achievements = []
    raw_achievements = response.get("achievements") if isinstance(response, dict) else None
    if isinstance(raw_achievements, list):
        for item in raw_achievements:
            if not isinstance(item, dict):
                continue
            achievements.append(
                {
                    "internal_name": str(item.get("internal_name") or ""),
                    "localized_name": str(item.get("localized_name") or item.get("internal_name") or ""),
                    "localized_desc": str(item.get("localized_desc") or ""),
                    "hidden": bool(item.get("hidden")),
                    "icon": str(item.get("icon") or ""),
                    "icon_gray": str(item.get("icon_gray") or ""),
                    "internal_key": item.get("internal_key"),
                    "groupid": _int(item.get("groupid"), 0),
                    "archived": bool(item.get("archived")),
                    "player_percent_unlocked": item.get("player_percent_unlocked"),
                    "progress_type": _int(item.get("progress_type"), 0),
                }
            )
    groups = []
    raw_groups = response.get("groups") if isinstance(response, dict) else None
    if isinstance(raw_groups, list):
        for item in raw_groups:
            if not isinstance(item, dict):
                continue
            groups.append(
                {
                    "groupid": _int(item.get("groupid"), 0),
                    "localized_name": str(item.get("localized_name") or ""),
                    "dlc_appid": _int(item.get("dlcappid"), 0),
                    "archived": bool(item.get("archived")),
                    "developeronly": bool(item.get("developeronly")),
                    "order": _int(item.get("order"), 0),
                    "ispublic": item.get("ispublic") is not False,
                    "total_achievements": _int(item.get("total_achievements"), 0),
                }
            )
    return {"achievements": achievements, "groups": groups, "source": "grouped"}


def normalize_schema_meta(raw_achievements):
    achievements = []
    if isinstance(raw_achievements, list):
        for item in raw_achievements:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            if not name:
                continue
            achievements.append(
                {
                    "internal_name": name,
                    "localized_name": str(item.get("displayName") or name),
                    "localized_desc": str(item.get("description") or ""),
                    "hidden": bool(_int(item.get("hidden"), 0)),
                    "icon": str(item.get("icon") or ""),
                    "icon_gray": str(item.get("icongray") or ""),
                    "internal_key": None,
                    "groupid": 0,
                    "archived": False,
                    "player_percent_unlocked": None,
                    "progress_type": 0,
                }
            )
    groups = [
        {
            "groupid": 0,
            "localized_name": "",
            "dlc_appid": 0,
            "archived": False,
            "developeronly": False,
            "order": 0,
            "ispublic": True,
            "total_achievements": len(achievements),
        }
    ]
    return {"achievements": achievements, "groups": groups, "source": "schema"}


def _key_value(value):
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return str(value)


def _unlock_entry(achievement, unlock):
    if not unlock:
        return {"achieved": False, "unlocktime": 0}
    mode = unlock.get("mode")
    values = unlock.get("values") or {}
    raw = None
    if mode == "name":
        raw = values.get(str(achievement.get("internal_name") or ""))
    elif mode == "key":
        key = _key_value(achievement.get("internal_key"))
        if key is not None:
            raw = values.get(key)
    if isinstance(raw, dict):
        return {
            "achieved": bool(raw.get("achieved")),
            "unlocktime": _int(raw.get("unlocktime"), 0),
        }
    return {"achieved": bool(raw), "unlocktime": 0}


def infer_dlc_ownership(dlc_appid, completed, context):
    context = context or {}
    owned_appids = context.get("owned_appids") or set()
    installed = context.get("installed") or {}
    local_apps = context.get("local_apps") or {}
    steamid = str(context.get("steamid") or "")
    if dlc_appid and (dlc_appid in owned_appids or str(dlc_appid) in {str(item) for item in owned_appids}):
        return {
            "status": "owned",
            "label": "已拥有",
            "reason": "Steam 拥有的游戏/应用列表包含该 DLC",
        }
    if completed > 0:
        return {
            "status": "played",
            "label": "有游玩记录",
            "reason": "已解锁该 DLC 的成就，说明账号可访问该内容（包括家庭库共享）",
        }
    if dlc_appid:
        installed_info = _find_item(installed, dlc_appid)
        if isinstance(installed_info, dict):
            owner = str(installed_info.get("last_owner") or "")
            if owner and steamid and owner != steamid:
                return {
                    "status": "family_local",
                    "label": "家庭库（本地）",
                    "reason": "本机 Steam 已安装清单中存在该 DLC，且 LastOwner 非当前账号",
                }
            return {
                "status": "local",
                "label": "本地发现",
                "reason": "本机 Steam 已安装清单中发现该 DLC",
            }
        local_info = _find_item(local_apps, dlc_appid)
        if isinstance(local_info, dict):
            return {
                "status": "local",
                "label": "本地发现",
                "reason": "本机 Steam 游玩记录中发现该 DLC",
            }
    return {
        "status": "unknown",
        "label": "未知",
        "reason": "Steam Web API 无法可靠判断该 DLC 是否拥有",
    }


def build_game_progress(meta, unlock, context):
    group_meta = {}
    excluded = set()
    for group in meta.get("groups") or []:
        groupid = _int(group.get("groupid"), 0)
        if groupid != 0 and (
            group.get("archived") or group.get("developeronly") or group.get("ispublic") is False
        ):
            excluded.add(groupid)
            continue
        group_meta[groupid] = group
    if 0 not in group_meta:
        group_meta[0] = {
            "groupid": 0,
            "localized_name": "",
            "dlc_appid": 0,
            "order": 0,
        }

    counts = {groupid: {"total": 0, "completed": 0, "latest_unlock": 0} for groupid in group_meta}
    overall_latest_unlock = 0
    base_latest_unlock = 0
    for achievement in meta.get("achievements") or []:
        if achievement.get("archived"):
            continue
        groupid = _int(achievement.get("groupid"), 0)
        if groupid not in counts:
            if groupid in excluded:
                continue
            group_meta[groupid] = {
                "groupid": groupid,
                "localized_name": f"扩展内容 {groupid}",
                "dlc_appid": 0,
                "order": 9999,
            }
            counts[groupid] = {"total": 0, "completed": 0, "latest_unlock": 0}
        counts[groupid]["total"] += 1
        entry = _unlock_entry(achievement, unlock)
        if entry["achieved"]:
            counts[groupid]["completed"] += 1
            unlock_time = _int(entry.get("unlocktime"), 0)
            if unlock_time > counts[groupid]["latest_unlock"]:
                counts[groupid]["latest_unlock"] = unlock_time
            if groupid == 0 and unlock_time > base_latest_unlock:
                base_latest_unlock = unlock_time
            if unlock_time > overall_latest_unlock:
                overall_latest_unlock = unlock_time

    base_counts = counts[0]
    base_full_time = 0
    if base_counts["total"] > 0 and base_counts["completed"] >= base_counts["total"]:
        base_full_time = base_latest_unlock
    base = {
        "groupid": 0,
        "name": "本体",
        "dlc_appid": 0,
        "total": base_counts["total"],
        "completed": base_counts["completed"],
        "percent": _percent(base_counts["completed"], base_counts["total"]),
        "full_time": base_full_time,
    }

    dlc_items = []
    for groupid, group in group_meta.items():
        if groupid == 0:
            continue
        group_counts = counts.get(groupid)
        if not group_counts or group_counts["total"] <= 0:
            continue
        dlc_appid = _int(group.get("dlc_appid"), 0)
        name = str(group.get("localized_name") or "").strip()
        if not name:
            name = f"DLC {dlc_appid}" if dlc_appid else f"扩展内容 {groupid}"
        ownership = infer_dlc_ownership(dlc_appid, group_counts["completed"], context)
        dlc_full_time = 0
        if group_counts["total"] > 0 and group_counts["completed"] >= group_counts["total"]:
            dlc_full_time = group_counts["latest_unlock"]
        dlc_items.append(
            {
                "groupid": groupid,
                "name": name,
                "dlc_appid": dlc_appid,
                "total": group_counts["total"],
                "completed": group_counts["completed"],
                "percent": _percent(group_counts["completed"], group_counts["total"]),
                "full_time": dlc_full_time,
                "ownership": ownership,
                "_order": _int(group.get("order"), 0),
            }
        )
    dlc_items.sort(key=lambda item: (item["_order"], item["groupid"]))
    for item in dlc_items:
        item.pop("_order", None)

    overall_total = base["total"] + sum(item["total"] for item in dlc_items)
    overall_completed = base["completed"] + sum(item["completed"] for item in dlc_items)
    overall_full_time = 0
    if overall_total > 0 and overall_completed >= overall_total:
        overall_full_time = overall_latest_unlock
    overall = {
        "total": overall_total,
        "completed": overall_completed,
        "percent": _percent(overall_completed, overall_total),
        "full_time": overall_full_time,
    }
    return {"base": base, "dlc_groups": dlc_items, "overall": overall}


class Service:
    def __init__(self, client, local_scanner=None, language="schinese", max_workers=DEFAULT_WORKERS):
        self.client = client
        self.language = language or "schinese"
        self._local_scanner = local_scanner
        self._max_workers = max(1, int(max_workers))
        self._local_lock = threading.Lock()
        self._local_cache = {}
        self._snapshots_lock = threading.Lock()
        self._snapshots = {}

    def _scan_local(self, steamid=None, force=False):
        key = str(steamid or "")
        if not force:
            with self._local_lock:
                cached = self._local_cache.get(key)
            if cached is not None:
                return cached
        if self._local_scanner is not None:
            info = self._local_scanner(steamid=steamid)
        else:
            from steam_local import scan_local_steam

            info = scan_local_steam(steamid=steamid)
        if not isinstance(info, dict):
            info = {}
        with self._local_lock:
            self._local_cache[key] = info
        return info

    def _base_context(self, steamid, owned, recent, local):
        warnings = list(local.get("warnings") or [])
        installed = {}
        for key, value in (local.get("installed") or {}).items():
            if str(key).isdigit() and isinstance(value, dict):
                installed[int(key)] = value
        local_apps = {}
        for key, value in (local.get("local_apps") or {}).items():
            if str(key).isdigit() and isinstance(value, dict):
                local_apps[int(key)] = value
        owned_appids = {int(item["appid"]) for item in owned}
        games = {}

        for item in owned:
            appid = int(item["appid"])
            games[appid] = {
                "appid": appid,
                "name": str(item.get("name") or ""),
                "playtime_forever": _int(item.get("playtime_forever"), 0),
                "sources": ["owned"],
                "has_community_visible_stats": item.get("has_community_visible_stats"),
                "is_owned": True,
            }

        for item in recent:
            appid = int(item["appid"])
            existing = games.get(appid)
            if existing is None:
                playtime = _int(item.get("playtime_forever"), 0)
                local_playtime = _int((local_apps.get(appid) or {}).get("playtime"), 0)
                games[appid] = {
                    "appid": appid,
                    "name": str(item.get("name") or ""),
                    "playtime_forever": max(playtime, local_playtime),
                    "sources": ["recent"],
                    "has_community_visible_stats": None,
                    "is_owned": False,
                }
            else:
                if "recent" not in existing["sources"]:
                    existing["sources"].append("recent")
                existing["playtime_forever"] = max(
                    existing["playtime_forever"], _int(item.get("playtime_forever"), 0)
                )

        for appid, manifest in installed.items():
            local_playtime = _int((local_apps.get(appid) or {}).get("playtime"), 0)
            existing = games.get(appid)
            if existing is not None and existing.get("is_owned"):
                continue
            owner = str(manifest.get("last_owner") or "")
            is_shared = bool(owner and steamid and owner != str(steamid))
            if existing is None:
                sources = ["local_installed"]
                if is_shared:
                    sources.append("family_local")
                games[appid] = {
                    "appid": appid,
                    "name": str(manifest.get("name") or ""),
                    "playtime_forever": local_playtime,
                    "sources": sources,
                    "has_community_visible_stats": None,
                    "is_owned": False,
                }
            else:
                if "local_installed" not in existing["sources"]:
                    existing["sources"].append("local_installed")
                if is_shared and "family_local" not in existing["sources"]:
                    existing["sources"].append("family_local")
                if not existing.get("name"):
                    existing["name"] = str(manifest.get("name") or "")
                existing["playtime_forever"] = max(existing["playtime_forever"], local_playtime)

        return {
            "steamid": str(steamid),
            "owned_appids": owned_appids,
            "installed": installed,
            "local_apps": local_apps,
            "games": games,
            "warnings": warnings,
        }

    def _filter_extras_with_achievements(self, appids, force=False):
        if not appids:
            return [], 0
        errors = 0
        lock = threading.Lock()

        def check(appid):
            nonlocal errors
            try:
                response = self.client.get_game_achievements(
                    appid, language=self.language, force=force
                )
            except SteamAPIError:
                with lock:
                    errors += 1
                return False
            achievements = response.get("achievements") if isinstance(response, dict) else None
            return isinstance(achievements, list) and len(achievements) > 0

        workers = min(self._max_workers, len(appids))
        with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
            results = list(executor.map(check, appids))
        kept = [appid for appid, ok in zip(appids, results) if ok]
        return kept, errors

    def _build_context(self, steamid, force=False, include_local_extras=False):
        owned = self.client.get_owned_games(steamid, force=force)
        recent = []
        recent_warning = None
        try:
            recent = self.client.get_recently_played_games(steamid, force=force)
        except SteamAPIError as exc:
            recent_warning = f"最近游玩列表获取失败：{exc}"
        local = self._scan_local(steamid, force=force)
        context = self._base_context(steamid, owned, recent, local)
        if recent_warning:
            context["warnings"].append(recent_warning)

        if include_local_extras:
            games = context["games"]
            local_apps = context["local_apps"]
            candidates = []
            for appid, info in local_apps.items():
                if appid in games:
                    existing = games[appid]
                    if not existing.get("is_owned"):
                        if _int(info.get("playtime"), 0) > 0 or _int(info.get("last_played"), 0) > 0:
                            if "local_played" not in existing["sources"]:
                                existing["sources"].append("local_played")
                        existing["playtime_forever"] = max(
                            existing["playtime_forever"], _int(info.get("playtime"), 0)
                        )
                    continue
                if _int(info.get("playtime"), 0) > 0 or _int(info.get("last_played"), 0) > 0:
                    candidates.append(appid)
            kept, error_count = self._filter_extras_with_achievements(candidates, force=force)
            for appid in kept:
                info = local_apps.get(appid) or {}
                games[appid] = {
                    "appid": appid,
                    "name": "",
                    "playtime_forever": _int(info.get("playtime"), 0),
                    "sources": ["local_played"],
                    "has_community_visible_stats": None,
                    "is_owned": False,
                }
            if error_count:
                context["warnings"].append(
                    f"本机记录中有 {error_count} 个非自有应用未能确认是否包含成就，已跳过"
                )
        return context

    def _context_for_detail(self, steamid):
        with self._snapshots_lock:
            snapshot = self._snapshots.get(str(steamid))
        if snapshot is not None:
            return snapshot
        context = self._build_context(steamid, force=False, include_local_extras=False)
        with self._snapshots_lock:
            self._snapshots.setdefault(str(steamid), context)
        return context

    def list_games(self, steamid, force=False):
        context = self._build_context(steamid, force=force, include_local_extras=True)
        games = context["games"]
        ordered = []
        for game in games.values():
            game["sources"] = [source for source in SOURCE_ORDER if source in game["sources"]]
            ordered.append(
                {
                    "appid": game["appid"],
                    "name": game.get("name") or "",
                    "playtime_forever": _int(game.get("playtime_forever"), 0),
                    "sources": game["sources"],
                    "has_community_visible_stats": game.get("has_community_visible_stats"),
                    "is_owned": bool(game.get("is_owned")),
                }
            )
        with self._snapshots_lock:
            self._snapshots[str(steamid)] = context
        return {
            "steamid": str(steamid),
            "games": ordered,
            "warnings": list(context.get("warnings") or []),
            "counts": {
                "total": len(ordered),
                "owned": len(context["owned_appids"]),
                "extra": len(ordered) - len(context["owned_appids"]),
            },
        }

    def _fetch_unlock(self, steamid, appid, meta, force):
        achievements = meta.get("achievements") or []
        names = {item.get("internal_name") for item in achievements if item.get("internal_name")}
        keys = {
            _key_value(item.get("internal_key"))
            for item in achievements
            if item.get("internal_key") is not None
        }
        classic_map = None
        classic_matched = 0
        classic_error = None
        try:
            rows = self.client.get_player_achievements(
                steamid, appid, language=self.language, force=force
            )
        except SteamAPIError as exc:
            classic_error = exc
        else:
            by_name = {
                str(row.get("apiname")): {
                    "achieved": bool(row.get("achieved")),
                    "unlocktime": _int(row.get("unlocktime"), 0),
                }
                for row in rows
                if row.get("apiname")
            }
            matched = len(names & set(by_name))
            if not names or matched == len(names):
                return {"mode": "name", "values": by_name}, None
            if matched > 0:
                classic_map = by_name
                classic_matched = matched
            else:
                classic_error = SteamAPIError("Steam 返回的玩家成就与成就定义不匹配")

        new_matched = 0
        new_error = None
        try:
            response = self.client.get_user_achievements(steamid, appid, force=force)
        except SteamAPIError as exc:
            new_error = exc
        else:
            rows = response.get("achievements") if isinstance(response, dict) else None
            by_key = {}
            if isinstance(rows, list):
                for row in rows:
                    if not isinstance(row, dict) or row.get("internal_key") is None:
                        continue
                    by_key[_key_value(row.get("internal_key"))] = {
                        "achieved": bool(row.get("unlocked")),
                        "unlocktime": _int(
                            row.get("unlock_time", row.get("unlocktime")), 0
                        ),
                    }
            new_matched = len(keys & set(by_key)) if keys else 0
            if by_key and new_matched > 0 and (
                classic_map is None or new_matched > classic_matched
            ):
                if classic_map is not None:
                    warning = "经典玩家成就接口未返回全部成就，已改用新接口获取完整解锁状态"
                else:
                    warning = "经典玩家成就接口不可用，已改用新接口获取解锁状态"
                return {"mode": "key", "values": by_key}, warning
            new_error = SteamAPIError("Steam 未返回可匹配的玩家成就数据")

        if classic_map is not None:
            return (
                {"mode": "name", "values": classic_map},
                "经典玩家成就接口只返回了部分成就，缺失的成就按未解锁处理",
            )
        if classic_error and new_error:
            raise SteamAPIError(f"{classic_error}（备用接口：{new_error}）")
        raise classic_error or new_error or SteamAPIError("Steam 未返回玩家成就数据")

    def _empty_detail(self, appid, info, sources):
        return {
            "appid": int(appid),
            "name": str(info.get("name") or ""),
            "header_image": _header_image(appid),
            "sources": sources,
            "playtime_forever": _int(info.get("playtime_forever"), 0),
            "is_game": True,
            "is_owned": bool(info.get("is_owned")),
            "has_achievements": False,
            "base": {"groupid": 0, "name": "本体", "dlc_appid": 0, "total": 0, "completed": 0, "percent": 0.0, "full_time": 0},
            "dlc_groups": [],
            "overall": {"total": 0, "completed": 0, "percent": 0.0, "full_time": 0},
            "status": "ok",
            "errors": [],
            "warnings": [],
            "fetched_at": int(time.time()),
        }

    def get_game_detail(self, steamid, appid, force=False):
        appid = int(appid)
        context = self._context_for_detail(steamid)
        info = context["games"].get(appid)
        if info is None:
            local_apps = context.get("local_apps") or {}
            local_info = _find_item(local_apps, appid) or {}
            is_owned = appid in context.get("owned_appids", set())
            info = {
                "appid": appid,
                "name": "",
                "playtime_forever": _int(local_info.get("playtime"), 0) if isinstance(local_info, dict) else 0,
                "sources": ["owned"] if is_owned else (["local_played"] if isinstance(local_info, dict) and local_info else []),
                "has_community_visible_stats": None,
                "is_owned": is_owned,
            }
        sources = [source for source in SOURCE_ORDER if source in (info.get("sources") or [])]
        owned = bool(info.get("is_owned")) or "owned" in sources
        detail = self._empty_detail(appid, info, sources)
        detail["is_owned"] = owned

        if not owned:
            try:
                store_data = self.client.get_app_details(
                    appid, language=self.language, force=force
                )
            except SteamAPIError as exc:
                detail["warnings"].append(f"获取商店信息失败：{exc}")
            else:
                if isinstance(store_data, dict):
                    app_type = str(store_data.get("type") or "")
                    if app_type and app_type != "game":
                        return {
                            "appid": appid,
                            "is_game": False,
                            "name": str(store_data.get("name") or info.get("name") or f"App {appid}"),
                            "header_image": str(store_data.get("header_image") or _header_image(appid)),
                            "sources": sources,
                            "status": "ok",
                            "errors": [],
                            "warnings": list(detail["warnings"]),
                        }
                    if store_data.get("name"):
                        detail["name"] = str(store_data["name"])
                    if store_data.get("header_image"):
                        detail["header_image"] = str(store_data["header_image"])
                else:
                    detail["warnings"].append("Steam 商店未返回该应用的信息")

        if info.get("has_community_visible_stats") is False:
            return detail

        meta = None
        fallback_reason = None
        response = None
        try:
            response = self.client.get_game_achievements(
                appid, language=self.language, force=force
            )
        except SteamAPIError as exc:
            fallback_reason = f"分组成就接口不可用（{exc}），已回退基础接口"
        else:
            meta = normalize_new_meta(response)
            if not response and not meta["achievements"]:
                fallback_reason = "分组成就接口未返回数据，已回退基础接口"

        if meta is None or (fallback_reason and not meta["achievements"]):
            try:
                raw_achievements = self.client.get_schema_for_game(
                    appid, language=self.language, force=force
                )
            except SteamAPIError as exc:
                if meta is not None and not fallback_reason:
                    detail["status"] = "error"
                    detail["errors"].append(f"无法获取成就数据：{exc}")
                    return detail
                if response is not None and not meta["achievements"]:
                    detail["has_achievements"] = False
                    return detail
                detail["status"] = "error"
                detail["errors"].append(f"无法获取成就数据：{exc}")
                return detail
            schema_meta = normalize_schema_meta(raw_achievements)
            if schema_meta["achievements"] or not meta or not meta["achievements"]:
                meta = schema_meta
                schema_was_used = True
            else:
                schema_was_used = False
        else:
            schema_was_used = False

        if not meta or not meta["achievements"]:
            return detail
        if schema_was_used and fallback_reason:
            detail["warnings"].append(fallback_reason + "（可能无法按 DLC 拆分）")

        try:
            unlock, unlock_warning = self._fetch_unlock(steamid, appid, meta, force)
        except SteamAPIError as exc:
            detail["status"] = "error"
            detail["errors"].append(f"无法读取玩家成就：{exc}")
            return detail
        if unlock_warning:
            detail["warnings"].append(unlock_warning)

        progress = build_game_progress(meta, unlock, context)
        if progress["overall"]["total"] <= 0:
            return detail
        detail["has_achievements"] = True
        detail["base"] = progress["base"]
        detail["dlc_groups"] = progress["dlc_groups"]
        detail["overall"] = progress["overall"]
        detail["status"] = "ok"
        return detail
