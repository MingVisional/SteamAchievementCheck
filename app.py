import argparse
import json
import mimetypes
import os
import re
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cache import MemoryCache
from config import (
    BASE_DIR,
    ConfigError,
    DEFAULT_CONFIG_PATH,
    SNAPSHOT_TTL_SECONDS,
    SNAPSHOT_VERSION,
    load_state,
    public_config,
    save_state,
)
from service import HEADER_IMAGE_BASE, Service
from steam_client import SteamAPIError, SteamClient
from steam_local import scan_local_steam

STATIC_DIR = BASE_DIR / "static"
MAX_BODY_BYTES = 8192


def _make_error_detail(appid, info, message):
    info = info if isinstance(info, dict) else {}
    appid = int(appid)
    sources = info.get("sources")
    if not isinstance(sources, list):
        sources = []
    return {
        "appid": appid,
        "name": str(info.get("name") or ""),
        "header_image": HEADER_IMAGE_BASE.format(appid=appid),
        "sources": list(sources),
        "playtime_forever": int(info.get("playtime_forever") or 0),
        "is_game": True,
        "is_owned": bool(info.get("is_owned")),
        "has_achievements": False,
        "base": {"groupid": 0, "name": "本体", "dlc_appid": 0, "total": 0, "completed": 0, "percent": 0.0, "full_time": 0},
        "dlc_groups": [],
        "overall": {"total": 0, "completed": 0, "percent": 0.0, "full_time": 0},
        "status": "error",
        "errors": [message],
        "warnings": [],
        "fetched_at": int(time.time()),
    }


class AppState:
    def __init__(self, base_dir=None, local_scanner=None, config_path=None):
        self.base_dir = Path(base_dir) if base_dir else BASE_DIR
        self.config_path = Path(config_path) if config_path else self.base_dir / "config.local.json"
        self.cache = MemoryCache()
        initial_state = load_state(self.config_path)
        self.config = {
            "api_key": initial_state["api_key"],
            "steamid": initial_state["steamid"],
            "language": initial_state["language"],
        }
        self.updated_at = int(initial_state.get("updated_at") or 0)
        self.snapshot = initial_state.get("snapshot")
        self._local_scanner = local_scanner or scan_local_steam
        self._lock = threading.RLock()
        self._service = None
        self._service_signature = None
        self._local_info = None
        self._local_info_at = 0.0
        self._pending = {}

    def _snapshot_fresh(self, steamid, now=None):
        if not steamid or not isinstance(self.snapshot, dict) or not self.updated_at:
            return False
        if str(self.snapshot.get("steamid") or "") != str(steamid):
            return False
        language = self.config.get("language") or "schinese"
        if (self.snapshot.get("language") or "schinese") != language:
            return False
        if int(self.snapshot.get("version") or 1) != SNAPSHOT_VERSION:
            return False
        age = (time.time() if now is None else now) - float(self.updated_at)
        return 0 <= age <= SNAPSHOT_TTL_SECONDS

    def _save_state(self):
        save_state(
            {
                **self.config,
                "updated_at": self.updated_at,
                "snapshot": self.snapshot,
            },
            self.config_path,
        )

    @staticmethod
    def _counts_for_rows(rows):
        owned = 0
        for row in rows:
            if row.get("is_owned") or "owned" in (row.get("sources") or []):
                owned += 1
        return {"total": len(rows), "owned": owned, "extra": len(rows) - owned}

    def local_info(self, force=False):
        with self._lock:
            if (
                not force
                and self._local_info is not None
                and time.time() - self._local_info_at < 15
            ):
                return self._local_info
        steamid = self.config.get("steamid") or None
        info = self._local_scanner(steamid=steamid)
        if not isinstance(info, dict):
            info = {}
        with self._lock:
            self._local_info = info
            self._local_info_at = time.time()
        return info

    def public_config(self):
        result = public_config(self.config, self.local_info())
        result["updated_at"] = int(self.updated_at or 0)
        result["snapshot_available"] = bool(self.snapshot)
        result["snapshot_fresh"] = self._snapshot_fresh(self.config.get("steamid") or "")
        return result

    def steamid(self):
        steamid = str(self.config.get("steamid") or "").strip()
        if not steamid:
            raise ConfigError("请先在上方配置 SteamID")
        return steamid

    def get_service(self):
        with self._lock:
            api_key = str(self.config.get("api_key") or "").strip()
            if not api_key:
                raise ConfigError("请先在上方配置 Steam API Key")
            language = self.config.get("language") or "schinese"
            signature = (api_key, language)
            if self._service is None or self._service_signature != signature:
                client = SteamClient(api_key, cache=self.cache, language=language)
                self._service = Service(
                    client, local_scanner=self._local_scanner, language=language
                )
                self._service_signature = signature
            return self._service

    def get_games(self, steamid, force=False):
        steamid = str(steamid or "").strip()
        if not steamid:
            raise ConfigError("请先在上方配置 SteamID")
        if not str(self.config.get("api_key") or "").strip():
            raise ConfigError("请先在上方配置 Steam API Key")
        with self._lock:
            if not force and self._snapshot_fresh(steamid):
                self._pending.pop(steamid, None)
                snapshot = self.snapshot or {}
                rows = snapshot.get("games") or []
                return {
                    "steamid": steamid,
                    "games": rows,
                    "warnings": list(snapshot.get("warnings") or []),
                    "updated_at": int(self.updated_at or 0),
                    "from_snapshot": True,
                    "pending": False,
                    "counts": self._counts_for_rows(rows),
                }
            self._pending.pop(steamid, None)

        service = self.get_service()
        result = service.list_games(steamid, force=force)
        game_rows = result.get("games") or []
        with self._lock:
            self._pending[steamid] = {
                "games": game_rows,
                "details": {},
                "warnings": list(result.get("warnings") or []),
                "started_at": time.time(),
            }
            previous_updated = int(self.updated_at or 0)
        return {
            "steamid": result.get("steamid", steamid),
            "games": game_rows,
            "warnings": list(result.get("warnings") or []),
            "updated_at": previous_updated,
            "from_snapshot": False,
            "pending": True,
            "counts": result.get("counts") or self._counts_for_rows(game_rows),
        }

    def _update_snapshot_detail(self, steamid, appid, detail):
        if not isinstance(self.snapshot, dict):
            return False
        if str(self.snapshot.get("steamid") or "") != str(steamid):
            return False
        for game in self.snapshot.get("games") or []:
            try:
                game_appid = int(game.get("appid"))
            except (TypeError, ValueError):
                continue
            if game_appid != appid:
                continue
            game["detail"] = detail
            if detail.get("name"):
                game["name"] = detail["name"]
            if isinstance(detail.get("sources"), list) and detail["sources"]:
                game["sources"] = detail["sources"]
            if detail.get("playtime_forever") is not None:
                game["playtime_forever"] = int(detail.get("playtime_forever") or 0)
            if detail.get("is_owned") is not None:
                game["is_owned"] = bool(detail.get("is_owned"))
            return True
        return False

    def get_game_detail(self, steamid, appid, force=False):
        steamid = str(steamid or "").strip()
        if not str(self.config.get("api_key") or "").strip():
            raise ConfigError("请先在上方配置 Steam API Key")
        appid = int(appid)
        with self._lock:
            pending = self._pending.get(steamid)
            snapshot_fresh = self._snapshot_fresh(steamid)
            if pending is None and not force and snapshot_fresh:
                for game in (self.snapshot or {}).get("games") or []:
                    try:
                        game_appid = int(game.get("appid"))
                    except (TypeError, ValueError):
                        continue
                    if game_appid == appid and isinstance(game.get("detail"), dict):
                        return game["detail"]
        service = self.get_service()
        detail = service.get_game_detail(steamid, appid, force=force)
        with self._lock:
            if pending is not None:
                current_pending = self._pending.get(steamid)
                if current_pending is not None:
                    current_pending["details"][appid] = detail
            elif snapshot_fresh and detail.get("status") != "error":
                if self._update_snapshot_detail(steamid, appid, detail):
                    self._save_state()
        return detail

    def complete_snapshot(self, steamid):
        steamid = str(steamid or "").strip()
        with self._lock:
            pending = self._pending.get(steamid)
            if pending is None:
                return {
                    "saved": False,
                    "missing": 0,
                    "updated_at": int(self.updated_at or 0),
                    "reason": "没有进行中的更新",
                }
            games = pending.get("games") or []
            details = pending.get("details") or {}
            incomplete = 0
            rows = []
            for game in games:
                try:
                    game_appid = int(game.get("appid"))
                except (TypeError, ValueError):
                    incomplete += 1
                    continue
                detail = details.get(game_appid)
                if not isinstance(detail, dict):
                    detail = _make_error_detail(
                        game_appid, game, "本次更新未能读取该游戏的详情，可在列表中点击重试"
                    )
                    incomplete += 1
                if detail.get("is_game") is False:
                    continue
                row = dict(game)
                row["appid"] = game_appid
                row["detail"] = detail
                if detail.get("name"):
                    row["name"] = detail["name"]
                if isinstance(detail.get("sources"), list) and detail["sources"]:
                    row["sources"] = detail["sources"]
                if detail.get("playtime_forever") is not None:
                    row["playtime_forever"] = int(detail.get("playtime_forever") or 0)
                if detail.get("is_owned") is not None:
                    row["is_owned"] = bool(detail.get("is_owned"))
                rows.append(row)
            now = int(time.time())
            self.snapshot = {
                "version": SNAPSHOT_VERSION,
                "steamid": steamid,
                "language": self.config.get("language") or "schinese",
                "games": rows,
                "warnings": list(pending.get("warnings") or []),
            }
            self.updated_at = now
            self._save_state()
            self._pending.pop(steamid, None)
            return {
                "saved": True,
                "missing": 0,
                "incomplete": incomplete,
                "updated_at": now,
                "count": len(rows),
            }

    def update_config(self, api_key_input, steamid_input):
        with self._lock:
            current = dict(self.config)
            api_key = str(api_key_input or "").strip() or current.get("api_key", "")
            steamid_text = str(steamid_input or "").strip()
            if not api_key:
                raise ConfigError("请输入 Steam Web API Key")
            if not steamid_text:
                raise ConfigError("请输入 SteamID64 或个人资料链接")
            language = current.get("language") or "schinese"
            probe_cache = MemoryCache()
            probe = SteamClient(api_key, cache=probe_cache, language=language)
            try:
                resolved = probe.resolve_steamid(steamid_text)
                owned = probe.get_owned_games(resolved, force=True)
            except SteamAPIError as exc:
                raise ConfigError(str(exc)) from exc
            persona_name = ""
            try:
                summary = probe.get_player_summary(resolved, force=True)
            except SteamAPIError:
                summary = {}
            if isinstance(summary, dict):
                persona_name = str(summary.get("personaname") or "")
            keep_snapshot = (
                bool(self.snapshot)
                and bool(self.updated_at)
                and isinstance(self.snapshot, dict)
                and str(self.snapshot.get("steamid") or "") == str(resolved)
            )
            self.config = {
                "api_key": api_key,
                "steamid": resolved,
                "language": language,
            }
            self.updated_at = int(self.updated_at or 0) if keep_snapshot else 0
            self.snapshot = self.snapshot if keep_snapshot else None
            self.cache = probe_cache
            self._pending.clear()
            self._save_state()
            self._service = None
            self._service_signature = None
            self._local_info = None
            self._local_info_at = 0.0
            return {
                "config": self.public_config(),
                "persona_name": persona_name,
                "owned_count": len(owned),
                "warnings": [],
            }


def _content_type(path):
    guessed, _ = mimetypes.guess_type(str(path))
    if not guessed:
        return "application/octet-stream"
    if guessed.startswith("text/") or guessed in ("application/javascript", "application/json"):
        return f"{guessed}; charset=utf-8"
    return guessed


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        server_version = "SteamAchievementCheck/1.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            sys.stdout.write(f"[{time.strftime('%H:%M:%S')}] {self.address_string()} {fmt % args}\n")
            sys.stdout.flush()

        def _send_bytes(self, status, body, content_type, extra_headers=None):
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                if extra_headers:
                    for key, value in extra_headers.items():
                        self.send_header(key, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _send_json(self, status, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(
                status,
                body,
                "application/json; charset=utf-8",
                {"Cache-Control": "no-store"},
            )

        def _send_error_json(self, status, message):
            self.close_connection = True
            self._send_json(status, {"error": message})

        def _serve_static(self, path):
            if path == "/":
                relative = "index.html"
            elif path.startswith("/static/"):
                relative = urllib.parse.unquote(path[len("/static/"):])
            else:
                return False
            if not relative or relative.endswith("/"):
                return False
            static_root = STATIC_DIR.resolve()
            try:
                candidate = (static_root / relative).resolve()
            except OSError:
                return False
            if candidate != static_root and static_root not in candidate.parents:
                self._send_error_json(403, "禁止访问")
                return True
            if not candidate.is_file():
                return False
            try:
                body = candidate.read_bytes()
            except OSError:
                self._send_error_json(404, "文件不存在")
                return True
            self._send_bytes(
                200,
                body,
                _content_type(candidate),
                {"Cache-Control": "no-cache"},
            )
            return True

        def _read_query(self):
            parsed = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            refresh_values = query.get("refresh", ["0"])
            refresh = str(refresh_values[0]).lower() in ("1", "true", "yes")
            return parsed.path, refresh

        def _read_body_length(self, allow_empty=True):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ConfigError("请求格式不正确")
            if length < 0 or length > MAX_BODY_BYTES:
                raise ConfigError("请求内容过大")
            if length == 0 and not allow_empty:
                return 0
            return length

        def _handle_api_get(self, path, refresh):
            if path == "/api/health":
                self._send_json(200, {"status": "ok"})
                return True
            if path == "/api/config":
                self._send_json(200, state.public_config())
                return True
            if path == "/api/games":
                steamid = state.steamid()
                result = state.get_games(steamid, force=refresh)
                self._send_json(200, result)
                return True
            match = re.fullmatch(r"/api/game/(\d+)", path)
            if match:
                steamid = state.steamid()
                appid = int(match.group(1))
                detail = state.get_game_detail(steamid, appid, force=refresh)
                self._send_json(200, detail)
                return True
            return False

        def _handle_api_post(self, path):
            if path == "/api/config":
                length = self._read_body_length(allow_empty=False)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as exc:
                    raise ConfigError("请求 JSON 格式不正确") from exc
                if not isinstance(body, dict):
                    raise ConfigError("请求 JSON 格式不正确")
                result = state.update_config(body.get("api_key"), body.get("steamid"))
                self._send_json(200, result)
                return True
            if path == "/api/snapshot/complete":
                length = self._read_body_length(allow_empty=True)
                if length:
                    self.rfile.read(length)
                steamid = state.steamid()
                result = state.complete_snapshot(steamid)
                self._send_json(200, result)
                return True
            return False

        def do_GET(self):
            path, refresh = self._read_query()
            try:
                if path == "/favicon.ico":
                    self._send_bytes(204, b"", "image/x-icon")
                    return
                if path.startswith("/api/"):
                    if not self._handle_api_get(path, refresh):
                        self._send_error_json(404, "接口不存在")
                    return
                if self._serve_static(path):
                    return
                self._send_error_json(404, "页面不存在")
            except ConfigError as exc:
                self._send_error_json(400, str(exc))
            except SteamAPIError as exc:
                self._send_error_json(502, str(exc))
            except Exception:
                traceback.print_exc()
                self._send_error_json(500, "服务器内部错误，请查看终端日志")

        def do_HEAD(self):
            path, _ = self._read_query()
            try:
                if self._serve_static(path):
                    return
                self._send_bytes(404, b"", "text/plain; charset=utf-8")
            except Exception:
                traceback.print_exc()

        def do_POST(self):
            path, _ = self._read_query()
            try:
                if path.startswith("/api/"):
                    if not self._handle_api_post(path):
                        self._send_error_json(404, "接口不存在")
                    return
                self._send_error_json(404, "接口不存在")
            except ConfigError as exc:
                self._send_error_json(400, str(exc))
            except SteamAPIError as exc:
                self._send_error_json(502, str(exc))
            except Exception:
                traceback.print_exc()
                self._send_error_json(500, "服务器内部错误，请查看终端日志")

    return Handler


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_server(host, port, state):
    return ReusableThreadingHTTPServer((host, port), make_handler(state))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Steam 成就检查本地工具")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)

    state = AppState(base_dir=BASE_DIR, config_path=args.config)
    server = create_server(args.host, args.port, state)
    display_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    url = f"http://{display_host}:{args.port}/"
    print("Steam 成就检查已启动")
    print(f"打开页面：{url}")
    print("如尚未配置，请在页面顶部填写 Steam Web API Key 与 SteamID。")
    print("按 Ctrl+C 停止服务。")
    sys.stdout.flush()

    if not args.no_browser and not os.environ.get("STEAMCHECK_NO_BROWSER"):
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止服务…")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
