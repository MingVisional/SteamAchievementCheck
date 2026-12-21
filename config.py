import copy
import json
import os
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.local.json"
SNAPSHOT_TTL_SECONDS = 3 * 24 * 3600
SNAPSHOT_VERSION = 2

DEFAULTS = {
    "api_key": "",
    "steamid": "",
    "language": "schinese",
}


class ConfigError(Exception):
    pass


def _to_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _normalize_snapshot(value):
    if not isinstance(value, dict):
        return None
    games = value.get("games")
    if not isinstance(games, list):
        return None
    normalized_games = []
    for game in games:
        if not isinstance(game, dict) or "appid" not in game:
            return None
        if not isinstance(game.get("detail"), dict):
            return None
        normalized_games.append(game)
    warnings = value.get("warnings")
    normalized_warnings = []
    if isinstance(warnings, list):
        normalized_warnings = [item for item in warnings if isinstance(item, str)]
    return {
        "version": _to_int(value.get("version"), 1),
        "steamid": str(value.get("steamid") or ""),
        "language": str(value.get("language") or DEFAULTS["language"]),
        "games": normalized_games,
        "warnings": normalized_warnings,
    }


def load_state(path=None):
    path = Path(path) if path else DEFAULT_CONFIG_PATH
    state = {
        "api_key": "",
        "steamid": "",
        "language": DEFAULTS["language"],
        "updated_at": 0,
        "snapshot": None,
    }
    try:
        with open(path, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
    except (OSError, ValueError):
        return state
    if not isinstance(saved, dict):
        return state
    for key in DEFAULTS:
        value = saved.get(key)
        if isinstance(value, str):
            state[key] = value.strip()
    if not state["language"]:
        state["language"] = DEFAULTS["language"]
    updated_at = _to_int(saved.get("updated_at"), 0)
    snapshot = _normalize_snapshot(saved.get("snapshot"))
    if snapshot is not None and updated_at > 0:
        state["updated_at"] = updated_at
        state["snapshot"] = snapshot
    return state


def save_state(state, path=None):
    path = Path(path) if path else DEFAULT_CONFIG_PATH
    snapshot = _normalize_snapshot(state.get("snapshot"))
    updated_at = _to_int(state.get("updated_at"), 0) if snapshot is not None else 0
    payload = {key: str(state.get(key, DEFAULTS[key])) for key in DEFAULTS}
    payload["updated_at"] = updated_at
    payload["snapshot"] = copy.deepcopy(snapshot) if snapshot is not None and updated_at > 0 else None
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".config_",
            suffix=".json",
            delete=False,
        ) as fh:
            temp_path = fh.name
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        if os.name == "posix":
            os.chmod(temp_path, 0o600)
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass
    return payload


def load_config(path=None):
    state = load_state(path)
    return {key: state[key] for key in DEFAULTS}


def save_config(config, path=None):
    existing = load_state(path)
    payload = {key: str(config.get(key, DEFAULTS[key])) for key in DEFAULTS}
    save_state(
        {
            **payload,
            "updated_at": existing["updated_at"],
            "snapshot": existing["snapshot"],
        },
        path,
    )
    return payload


def mask_api_key(api_key):
    if not api_key:
        return ""
    tail = api_key[-4:] if len(api_key) >= 8 else ""
    return f"••••{tail}" if tail else "已保存"


def public_config(config, local_info=None):
    local_info = local_info or {}
    result = {
        "has_api_key": bool(config.get("api_key")),
        "api_key_hint": mask_api_key(config.get("api_key", "")),
        "steamid": config.get("steamid", ""),
        "language": config.get("language", DEFAULTS["language"]),
        "detected_steamid": local_info.get("detected_steamid") or "",
        "detected_persona": local_info.get("detected_persona") or "",
        "steam_root_found": bool(local_info.get("steam_root")),
        "installed_count": len(local_info.get("installed") or {}),
        "local_app_count": len(local_info.get("local_apps") or {}),
    }
    return result
