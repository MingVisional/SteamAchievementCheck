import os
import sys
from pathlib import Path

from vdf import get_ci, parse_vdf

STEAMID64_BASE = 76561197960265728


def _read_text(path):
    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        return fh.read()


def _to_int(value, default=0):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def is_steamid64(value):
    text = str(value or "").strip()
    return len(text) == 17 and text.isdigit() and text.startswith("7656")


def steamid64_to_account_id(steamid64):
    if not is_steamid64(steamid64):
        return None
    return int(steamid64) - STEAMID64_BASE


def detect_steam_root():
    env_root = os.environ.get("STEAM_ROOT")
    candidates = []
    if env_root:
        candidates.append(Path(env_root).expanduser())
    if sys.platform == "darwin":
        candidates.append(Path.home() / "Library" / "Application Support" / "Steam")
        candidates.append(Path.home() / ".steam" / "steam")
    elif sys.platform.startswith("win"):
        for env_name in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
            base = os.environ.get(env_name)
            if base:
                candidates.append(Path(base) / "Steam")
        candidates.append(Path("C:/Program Files (x86)/Steam"))
        candidates.append(Path("C:/Program Files/Steam"))
    else:
        candidates.append(Path.home() / ".steam" / "steam")
        candidates.append(Path.home() / ".local" / "share" / "Steam")
        candidates.append(
            Path.home() / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam"
        )
    for candidate in candidates:
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return None


def read_login_users(root):
    path = Path(root) / "config" / "loginusers.vdf"
    if not path.is_file():
        return []
    try:
        data = parse_vdf(_read_text(path))
    except OSError:
        return []
    users = get_ci(data, "users", {})
    if not isinstance(users, dict):
        return []
    result = []
    for steamid, info in users.items():
        if not isinstance(info, dict) or not is_steamid64(steamid):
            continue
        result.append(
            {
                "steamid": str(steamid),
                "persona_name": str(get_ci(info, "PersonaName", "") or ""),
                "account_name": str(get_ci(info, "AccountName", "") or ""),
                "most_recent": str(get_ci(info, "MostRecent", "0")) == "1",
                "auto_login": str(get_ci(info, "AutoLogin", "0")) == "1",
                "timestamp": _to_int(get_ci(info, "Timestamp", get_ci(info, "timestamp", 0))),
            }
        )
    return result


def select_login_user(users):
    if not users:
        return None
    ordered = sorted(
        users,
        key=lambda item: (
            1 if item.get("most_recent") else 0,
            item.get("timestamp", 0),
            1 if item.get("auto_login") else 0,
        ),
        reverse=True,
    )
    return ordered[0]


def parse_library_folders(root):
    root = Path(root)
    paths = []
    candidates = [
        root / "steamapps" / "libraryfolders.vdf",
        root / "config" / "libraryfolders.vdf",
    ]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            data = parse_vdf(_read_text(candidate))
        except OSError:
            continue
        folders = get_ci(data, "libraryfolders", {})
        if not isinstance(folders, dict):
            continue
        for value in folders.values():
            folder_path = None
            if isinstance(value, dict):
                folder_path = get_ci(value, "path")
            elif isinstance(value, str):
                folder_path = value
            if isinstance(folder_path, str) and folder_path.strip():
                paths.append(folder_path.strip())
    return paths


def _steamapps_dirs(root):
    root = Path(root)
    libraries = [root]
    for folder_path in parse_library_folders(root):
        libraries.append(Path(folder_path).expanduser())
    dirs = []
    seen = set()
    for library in libraries:
        candidate = library if library.name.lower() == "steamapps" else library / "steamapps"
        try:
            if not candidate.is_dir():
                continue
            resolved = str(candidate.resolve())
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        dirs.append(candidate)
    return dirs


def scan_installed_apps(root):
    installed = {}
    for steamapps_dir in _steamapps_dirs(root):
        for manifest in sorted(steamapps_dir.glob("appmanifest_*.acf")):
            try:
                data = parse_vdf(_read_text(manifest))
            except OSError:
                continue
            state = get_ci(data, "AppState", {})
            if not isinstance(state, dict):
                continue
            appid_text = str(get_ci(state, "appid", "") or "")
            if not appid_text.isdigit():
                file_appid = manifest.stem.split("_", 1)[-1]
                appid_text = file_appid if file_appid.isdigit() else ""
            if not appid_text.isdigit():
                continue
            appid = int(appid_text)
            installed[appid] = {
                "appid": appid,
                "name": str(get_ci(state, "name", "") or ""),
                "last_owner": str(get_ci(state, "LastOwner", "") or ""),
                "state_flags": _to_int(get_ci(state, "StateFlags", 0)),
                "size_on_disk": _to_int(get_ci(state, "SizeOnDisk", 0)),
                "last_played": _to_int(get_ci(state, "LastPlayed", 0)),
                "library": str(steamapps_dir.parent),
            }
    return installed


def scan_localconfig_apps(root, steamid=None):
    userdata_root = Path(root) / "userdata"
    if not userdata_root.is_dir():
        return {}
    user_dirs = []
    account_id = steamid64_to_account_id(steamid)
    if account_id is not None:
        target = userdata_root / str(account_id)
        if target.is_dir():
            user_dirs.append(target)
        else:
            return {}
    else:
        for child in sorted(userdata_root.iterdir()):
            if child.is_dir() and child.name.isdigit():
                user_dirs.append(child)
    result = {}
    for user_dir in user_dirs:
        path = user_dir / "config" / "localconfig.vdf"
        if not path.is_file():
            continue
        try:
            data = parse_vdf(_read_text(path))
        except OSError:
            continue
        store = get_ci(data, "UserLocalConfigStore")
        if isinstance(store, dict):
            data = store
        software = get_ci(data, "Software", {})
        valve = get_ci(software, "Valve", {})
        steam = get_ci(valve, "Steam", {})
        apps = get_ci(steam, "apps", {})
        if not isinstance(apps, dict):
            continue
        for appid_text, info in apps.items():
            if not str(appid_text).isdigit() or not isinstance(info, dict):
                continue
            appid = int(appid_text)
            playtime = _to_int(get_ci(info, "Playtime", 0))
            last_played = _to_int(get_ci(info, "LastPlayed", 0))
            existing = result.get(appid)
            if existing is None:
                result[appid] = {"appid": appid, "playtime": playtime, "last_played": last_played}
            else:
                existing["playtime"] = max(existing["playtime"], playtime)
                existing["last_played"] = max(existing["last_played"], last_played)
    return result


def scan_local_steam(steamid=None, root=None):
    warnings = []
    root_path = Path(root).expanduser() if root else detect_steam_root()
    result = {
        "steam_root": str(root_path) if root_path else "",
        "detected_steamid": "",
        "detected_persona": "",
        "installed": {},
        "local_apps": {},
        "warnings": warnings,
    }
    if not root_path or not root_path.is_dir():
        warnings.append("未找到本机 Steam 目录，已跳过本地游戏补充")
        return result
    users = read_login_users(root_path)
    selected = select_login_user(users)
    if selected:
        result["detected_steamid"] = selected["steamid"]
        result["detected_persona"] = selected["persona_name"]
    active_steamid = steamid if is_steamid64(steamid) else result["detected_steamid"]
    try:
        result["installed"] = scan_installed_apps(root_path)
    except OSError as exc:
        warnings.append(f"扫描已安装游戏失败：{exc}")
    try:
        result["local_apps"] = scan_localconfig_apps(root_path, active_steamid or None)
    except OSError as exc:
        warnings.append(f"扫描本机游玩记录失败：{exc}")
    return result
