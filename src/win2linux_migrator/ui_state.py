from __future__ import annotations

import json
from pathlib import Path


UI_STATE_FILENAME = "ui-state.json"
RECENT_PATH_KEYS = ("source", "output", "definitions", "linux_home", "steam_library")
TEXT_STATE_KEYS = ("steam_id", "owned_games_cache_path", "owned_games_last_refreshed_at")
BOOL_STATE_KEYS = ("show_advanced",)
MAX_RECENT_PATHS = 6


def config_root() -> Path:
    return Path.home() / ".config" / "win2linux-migrator"


def ui_state_path() -> Path:
    return config_root() / UI_STATE_FILENAME


def default_ui_state() -> dict[str, object]:
    state: dict[str, object] = {key: [] for key in RECENT_PATH_KEYS}
    state.update({key: "" for key in TEXT_STATE_KEYS})
    state.update({key: False for key in BOOL_STATE_KEYS})
    return state


def load_ui_state() -> dict[str, object]:
    path = ui_state_path()
    if not path.exists():
        return default_ui_state()

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default_ui_state()
    if not isinstance(payload, dict):
        return default_ui_state()

    state = default_ui_state()
    for key in RECENT_PATH_KEYS:
        value = payload.get(key, [])
        if isinstance(value, list):
            state[key] = [item for item in value if isinstance(item, str) and item]
        else:
            state[key] = []
    for key in TEXT_STATE_KEYS:
        value = payload.get(key, "")
        state[key] = value if isinstance(value, str) else ""
    for key in BOOL_STATE_KEYS:
        state[key] = bool(payload.get(key, False))
    return state


def save_ui_state(state: dict[str, object]) -> None:
    path = ui_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        key: list(state.get(key, []))[:MAX_RECENT_PATHS]
        for key in RECENT_PATH_KEYS
    }
    payload.update(
        {
            key: str(state.get(key, "")).strip()
            for key in TEXT_STATE_KEYS
        }
    )
    payload.update(
        {
            key: bool(state.get(key, False))
            for key in BOOL_STATE_KEYS
        }
    )
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def push_recent_path(
    state: dict[str, object],
    key: str,
    value: str,
    limit: int = MAX_RECENT_PATHS,
) -> dict[str, object]:
    normalized = value.strip()
    if not normalized or key not in RECENT_PATH_KEYS:
        return state
    values = [item for item in state.get(key, []) if item != normalized]
    state[key] = [normalized, *values][:limit]
    return state
