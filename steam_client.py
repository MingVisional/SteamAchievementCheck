import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from steam_local import is_steamid64

API_BASE = "https://api.steampowered.com"
STORE_BASE = "https://store.steampowered.com"

GAMES_TTL = 600
PLAYER_TTL = 600
SCHEMA_TTL = 7 * 24 * 3600
DETAILS_TTL = 7 * 24 * 3600


class SteamAPIError(Exception):
    def __init__(self, message, status=None, retryable=False):
        super().__init__(message)
        self.message = message
        self.status = status
        self.retryable = retryable


def _build_ssl_context():
    default_paths = ssl.get_default_verify_paths()
    candidates = []
    try:
        import certifi

        candidates.append(certifi.where())
    except Exception:
        pass
    if default_paths.cafile:
        candidates.append(default_paths.cafile)
    candidates.extend(
        [
            "/etc/ssl/cert.pem",
            "/etc/ssl/certs/ca-certificates.crt",
            "/etc/pki/tls/certs/ca-bundle.crt",
        ]
    )
    for candidate in candidates:
        try:
            if candidate and os.path.isfile(candidate):
                return ssl.create_default_context(cafile=candidate)
        except (OSError, ssl.SSLError):
            continue
    return ssl.create_default_context()


def _default_opener():
    context = _build_ssl_context()
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=context)).open


class _RateLimiter:
    def __init__(self, min_interval):
        self.min_interval = max(0.0, float(min_interval))
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self):
        if self.min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            delay = self._last + self.min_interval - now
            if delay > 0:
                time.sleep(delay)
            self._last = time.monotonic()


def _friendly_player_error(raw_error):
    text = str(raw_error or "").strip()
    lower = text.lower()
    if "no stats" in lower:
        return "该游戏没有可读取的成就数据"
    if "not public" in lower or "private" in lower:
        return "Steam 个人资料或游戏详情未公开，无法读取成就"
    if "denied" in lower or "forbidden" in lower:
        return "Steam 拒绝访问，请检查 API Key 是否正确"
    return f"Steam 无法返回玩家成就：{text}" if text else "Steam 无法返回玩家成就"


def _parse_steamid_input(value):
    text = str(value or "").strip()
    if not text:
        return None, None
    if is_steamid64(text):
        return text, None
    patterns = [
        r"^https?://steamcommunity\.com/profiles/(\d{17})(?:/.*)?$",
        r"^steamcommunity\.com/profiles/(\d{17})(?:/.*)?$",
    ]
    for pattern in patterns:
        match = re.match(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(1), None
    vanity_patterns = [
        r"^https?://steamcommunity\.com/id/([^/?#]+)(?:[/?#].*)?$",
        r"^steamcommunity\.com/id/([^/?#]+)(?:[/?#].*)?$",
    ]
    for pattern in vanity_patterns:
        match = re.match(pattern, text, flags=re.IGNORECASE)
        if match:
            return None, match.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{2,64}", text) and not text.isdigit():
        return None, text
    return None, None


class SteamClient:
    def __init__(
        self,
        api_key,
        cache=None,
        language="schinese",
        opener=None,
        timeout=25,
        api_min_interval=0.05,
        store_min_interval=0.55,
    ):
        self.api_key = str(api_key or "").strip()
        self.cache = cache
        self.language = language or "schinese"
        self.timeout = timeout
        self._opener = opener or _default_opener()
        self._api_limiter = _RateLimiter(api_min_interval)
        self._store_limiter = _RateLimiter(store_min_interval)
        self._sleep = time.sleep

    def _cache_get(self, key, ttl, force):
        if force or self.cache is None:
            return None
        return self.cache.get(key, max_age=ttl)

    def _cache_set(self, key, data):
        if self.cache is not None:
            self.cache.set(key, data)

    def _request_json(
        self,
        url,
        params,
        limiter,
        attempts=3,
        base_backoff=0.8,
        key_auth=True,
        retry_forbidden=False,
    ):
        query = urllib.parse.urlencode(params)
        full_url = f"{url}?{query}" if query else url
        last_error = None
        for attempt in range(attempts):
            limiter.wait()
            request = urllib.request.Request(
                full_url,
                headers={
                    "User-Agent": "SteamAchievementCheck/1.0",
                    "Accept": "application/json",
                },
            )
            try:
                with self._opener(request, timeout=self.timeout) as response:
                    raw = response.read()
            except urllib.error.HTTPError as exc:
                status = exc.code
                try:
                    exc.read()
                except Exception:
                    pass
                if status == 401:
                    if key_auth:
                        raise SteamAPIError(
                            "Steam API Key 无效或没有权限，请检查 API Key 是否正确",
                            status=status,
                        )
                    raise SteamAPIError(f"Steam 商店接口拒绝访问（HTTP {status}）", status=status)
                if status == 403 and not retry_forbidden:
                    if key_auth:
                        raise SteamAPIError(
                            "Steam API Key 无效或没有权限，请检查 API Key 是否正确",
                            status=status,
                        )
                    raise SteamAPIError(f"Steam 商店接口拒绝访问（HTTP {status}）", status=status)
                if status == 404:
                    raise SteamAPIError("Steam 接口不存在或暂不可用（HTTP 404）", status=404)
                if status == 403:
                    last_error = SteamAPIError(
                        "Steam 接口暂时拒绝访问（HTTP 403），可能请求过于频繁，请稍后重试",
                        status=403,
                        retryable=True,
                    )
                elif status == 429:
                    last_error = SteamAPIError("Steam 接口请求过于频繁，请稍后重试", status=429, retryable=True)
                elif status >= 500:
                    last_error = SteamAPIError(f"Steam 服务暂时不可用（HTTP {status}）", status=status, retryable=True)
                else:
                    raise SteamAPIError(f"Steam 接口请求失败（HTTP {status}）", status=status)
                if attempt + 1 < attempts:
                    self._sleep(base_backoff * (2**attempt))
                    continue
                raise last_error
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                if isinstance(reason, ssl.SSLError) or isinstance(exc, ssl.SSLError):
                    last_error = SteamAPIError(
                        "连接 Steam 失败：HTTPS 证书校验不通过，请检查系统 CA 证书或系统时间",
                        retryable=False,
                    )
                    raise last_error from exc
                last_error = SteamAPIError("连接 Steam 接口失败，请检查网络后重试", retryable=True)
                if attempt + 1 < attempts:
                    self._sleep(base_backoff * (2**attempt))
                    continue
                raise last_error from exc
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise SteamAPIError("Steam 返回了无法解析的响应") from exc
            if not isinstance(payload, dict):
                raise SteamAPIError("Steam 返回了异常格式的数据")
            return payload
        raise last_error or SteamAPIError("Steam 接口请求失败")

    def _api(self, interface, method, version, params, limiter=None, retry_forbidden=False):
        url = f"{API_BASE}/{interface}/{method}/v{version}/"
        full_params = dict(params)
        full_params["key"] = self.api_key
        full_params.setdefault("format", "json")
        return self._request_json(
            url,
            full_params,
            limiter or self._api_limiter,
            retry_forbidden=retry_forbidden,
        )

    def resolve_steamid(self, value):
        steamid, vanity = _parse_steamid_input(value)
        if steamid:
            return steamid
        if not vanity:
            raise SteamAPIError("SteamID 格式不正确，请输入 SteamID64 或个人资料链接")
        payload = self._api(
            "ISteamUser",
            "ResolveVanityURL",
            1,
            {"vanityurl": vanity},
        )
        response = payload.get("response")
        if isinstance(response, dict) and response.get("success") == 1:
            resolved = str(response.get("steamid") or "")
            if is_steamid64(resolved):
                return resolved
        message = ""
        if isinstance(response, dict):
            message = str(response.get("message") or "")
        raise SteamAPIError(f"无法解析 SteamID：{message or '未找到该个性 URL'}")

    def get_player_summary(self, steamid, force=False):
        cache_key = f"player_summary_{steamid}"

        def load():
            payload = self._api(
                "ISteamUser",
                "GetPlayerSummaries",
                2,
                {"steamids": steamid},
            )
            players = (payload.get("response") or {}).get("players") or []
            return players[0] if players and isinstance(players[0], dict) else {}

        cached = self._cache_get(cache_key, GAMES_TTL, force)
        if cached is not None:
            return cached
        data = load()
        self._cache_set(cache_key, data)
        return data

    def get_owned_games(self, steamid, force=False):
        cache_key = f"owned_games_{steamid}"

        def load():
            payload = self._api(
                "IPlayerService",
                "GetOwnedGames",
                1,
                {
                    "steamid": steamid,
                    "include_appinfo": 1,
                    "include_played_free_games": 1,
                    "skip_unvetted_apps": 0,
                },
            )
            response = payload.get("response")
            if not isinstance(response, dict):
                raise SteamAPIError("Steam 返回了异常的游戏列表数据")
            games = response.get("games")
            if games is None:
                if response.get("game_count") == 0:
                    games = []
                else:
                    raise SteamAPIError(
                        "无法获取游戏列表：请确认 Steam 个人资料与“游戏详情”已设为公开"
                    )
            normalized = []
            for item in games:
                if not isinstance(item, dict):
                    continue
                try:
                    appid = int(item.get("appid"))
                except (TypeError, ValueError):
                    continue
                visible_stats = item.get("has_community_visible_stats")
                normalized.append(
                    {
                        "appid": appid,
                        "name": str(item.get("name") or ""),
                        "playtime_forever": int(item.get("playtime_forever") or 0),
                        "playtime_2weeks": int(item.get("playtime_2weeks") or 0),
                        "has_community_visible_stats": (
                            bool(visible_stats) if visible_stats is not None else None
                        ),
                        "rtime_last_played": int(item.get("rtime_last_played") or 0),
                    }
                )
            return normalized

        cached = self._cache_get(cache_key, GAMES_TTL, force)
        if cached is not None:
            return cached
        data = load()
        self._cache_set(cache_key, data)
        return data

    def get_recently_played_games(self, steamid, force=False):
        cache_key = f"recent_games_{steamid}"

        def load():
            payload = self._api(
                "IPlayerService",
                "GetRecentlyPlayedGames",
                1,
                {"steamid": steamid},
            )
            response = payload.get("response")
            if not isinstance(response, dict):
                return []
            games = response.get("games")
            if not isinstance(games, list):
                return []
            normalized = []
            for item in games:
                if not isinstance(item, dict):
                    continue
                try:
                    appid = int(item.get("appid"))
                except (TypeError, ValueError):
                    continue
                normalized.append(
                    {
                        "appid": appid,
                        "name": str(item.get("name") or ""),
                        "playtime_forever": int(item.get("playtime_forever") or 0),
                        "playtime_2weeks": int(item.get("playtime_2weeks") or 0),
                        "has_community_visible_stats": None,
                        "rtime_last_played": 0,
                    }
                )
            return normalized

        cached = self._cache_get(cache_key, GAMES_TTL, force)
        if cached is not None:
            return cached
        data = load()
        self._cache_set(cache_key, data)
        return data

    def get_game_achievements(self, appid, language=None, force=False):
        lang = language or self.language
        cache_key = f"game_achievements_{appid}_{lang}"

        def load():
            payload = self._api(
                "IPlayerService",
                "GetGameAchievements",
                1,
                {"appid": int(appid), "language": lang},
                retry_forbidden=True,
            )
            response = payload.get("response")
            return response if isinstance(response, dict) else {}

        cached = self._cache_get(cache_key, SCHEMA_TTL, force)
        if cached is not None:
            return cached
        data = load()
        self._cache_set(cache_key, data)
        return data

    def get_schema_for_game(self, appid, language=None, force=False):
        lang = language or self.language
        cache_key = f"game_schema_{appid}_{lang}"

        def load():
            payload = self._api(
                "ISteamUserStats",
                "GetSchemaForGame",
                2,
                {"appid": int(appid), "l": lang},
                retry_forbidden=True,
            )
            game = payload.get("game")
            if not isinstance(game, dict):
                return []
            stats = game.get("availableGameStats")
            if not isinstance(stats, dict):
                return []
            achievements = stats.get("achievements")
            return achievements if isinstance(achievements, list) else []

        cached = self._cache_get(cache_key, SCHEMA_TTL, force)
        if cached is not None:
            return cached
        data = load()
        self._cache_set(cache_key, data)
        return data

    def get_player_achievements(self, steamid, appid, language=None, force=False):
        lang = language or self.language
        cache_key = f"player_achievements_{steamid}_{appid}_{lang}"

        def load():
            payload = self._api(
                "ISteamUserStats",
                "GetPlayerAchievements",
                1,
                {"steamid": steamid, "appid": int(appid), "l": lang},
                retry_forbidden=True,
            )
            playerstats = payload.get("playerstats")
            if not isinstance(playerstats, dict):
                raise SteamAPIError("Steam 返回了异常的玩家成就数据")
            raw_error = playerstats.get("error")
            if playerstats.get("success") in (False, 0) or raw_error:
                raise SteamAPIError(_friendly_player_error(raw_error))
            achievements = playerstats.get("achievements")
            if not isinstance(achievements, list):
                achievements = []
            normalized = []
            for item in achievements:
                if not isinstance(item, dict):
                    continue
                normalized.append(
                    {
                        "apiname": str(item.get("apiname") or ""),
                        "achieved": bool(item.get("achieved")),
                        "unlocktime": int(item.get("unlocktime") or 0),
                    }
                )
            return normalized

        cached = self._cache_get(cache_key, PLAYER_TTL, force)
        if cached is not None:
            return cached
        data = load()
        self._cache_set(cache_key, data)
        return data

    def get_user_achievements(self, steamid, appid, force=False):
        cache_key = f"user_achievements_{steamid}_{appid}"

        def load():
            payload = self._api(
                "IPlayerService",
                "GetUserAchievements",
                1,
                {"steamid": steamid, "appid": int(appid)},
                retry_forbidden=True,
            )
            response = payload.get("response")
            return response if isinstance(response, dict) else {}

        cached = self._cache_get(cache_key, PLAYER_TTL, force)
        if cached is not None:
            return cached
        data = load()
        self._cache_set(cache_key, data)
        return data

    def get_app_details(self, appid, language=None, cc="cn", force=False):
        lang = language or self.language
        cache_key = f"app_details_{appid}_{lang}_{cc}"

        def load():
            url = f"{STORE_BASE}/api/appdetails"
            payload = self._request_json(
                url,
                {"appids": int(appid), "l": lang, "cc": cc},
                self._store_limiter,
                attempts=2,
                base_backoff=0.6,
                key_auth=False,
                retry_forbidden=True,
            )
            entry = payload.get(str(appid))
            if not isinstance(entry, dict) or not entry.get("success"):
                return None
            data = entry.get("data")
            return data if isinstance(data, dict) else None

        cached = self._cache_get(cache_key, DETAILS_TTL, force)
        if cached is not None:
            return cached
        data = load()
        if data is not None:
            self._cache_set(cache_key, data)
        return data
