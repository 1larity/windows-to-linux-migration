from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import urlopen

from .host import HostFacts, detect_host_facts, normalize_steam_library_path
from .ui_state import config_root
from .windows_steam import infer_windows_volume_root


PARTNER_OWNED_GAMES_ENDPOINT = "https://partner.steam-api.com/IPlayerService/GetOwnedGames/v1/"
PUBLIC_OWNED_GAMES_ENDPOINT = "https://api.steampowered.com/IPlayerService/GetOwnedGames/v0001/"
OWNED_GAMES_CACHE_VERSION = 1
CACHE_REFRESH_RECOMMENDATION_DAYS = 7
BASE_PATHS = (
    Path("Documents"),
    Path("Saved Games"),
    Path("AppData/Local"),
    Path("AppData/LocalLow"),
    Path("AppData/Roaming"),
)
EXCLUDED_PARTS = {
    ".cache",
    "analytics",
    "cache",
    "caches",
    "cefdata",
    "crashpad",
    "diagnostics",
    "dump",
    "dumps",
    "htmlcache",
    "log",
    "logs",
    "patch",
    "report",
    "reports",
    "screenshots",
    "shader",
    "shadercache",
    "telemetry",
    "temp",
    "thumbnails",
    "tmp",
}
EXCLUDED_SUFFIXES = {
    ".bak",
    ".bin",
    ".blob",
    ".bmp",
    ".db",
    ".dll",
    ".dmp",
    ".etl",
    ".exe",
    ".gif",
    ".jpg",
    ".jpeg",
    ".log",
    ".manifest",
    ".mp4",
    ".pak",
    ".png",
    ".rar",
    ".sqlite",
    ".sqlite-shm",
    ".sqlite-wal",
    ".tmp",
    ".webm",
    ".zip",
    ".7z",
}
EXCLUDED_NAMES = {
    "appworkshop_72850.acf",
    "cache_telemetry",
    "database.json",
    "desktop.ini",
    "installscript.vdf",
    "lastuserid.txt",
    "launcher-v2.sqlite",
    "launcher-v2_backup.sqlite",
    "launcherpath",
    "metadata",
    "output_log.txt",
    "pdx_sdk_info.txt",
    "player-prev.log",
    "player.log",
    "sessionid",
    "settings.dat",
    "thumbs.db",
    "version",
}
INTERESTING_DIR_TOKENS = {
    "achievement",
    "achievements",
    "blueprint",
    "blueprints",
    "campaign",
    "campaigns",
    "character",
    "characters",
    "journal",
    "mission",
    "missions",
    "playerdata",
    "profile",
    "profiles",
    "progression",
    "save",
    "saved",
    "savegame",
    "savegames",
    "saves",
    "scores",
    "slot",
    "slots",
    "songs",
    "userdata",
    "world",
    "worlds",
}
INTERESTING_SUFFIXES = {
    ".cfg",
    ".cid",
    ".cok",
    ".dat",
    ".dsv",
    ".ess",
    ".gzip",
    ".ini",
    ".json",
    ".profile",
    ".sav",
    ".save",
    ".txt",
    ".vdf",
    ".world",
    ".worldinfo",
    ".xml",
}
INTERESTING_NAMES = {
    "achievements.dat",
    "continue_game.json",
    "enshrouded_user.json",
    "game_data.json",
    "options.xml",
    "profile.dat",
    "progression.json",
    "saveinfo.dat",
    "settings.coc",
    "status.json",
    "steam_autocloud.vdf",
    "user.gls",
    "userstate.coc",
}
STRONG_SAVE_DIR_TOKENS = {
    "campaign",
    "campaigns",
    "mission",
    "missions",
    "save",
    "savegame",
    "savegames",
    "saves",
    "slot",
    "slots",
    "world",
    "worlds",
}
STRONG_SAVE_SUFFIXES = {
    ".cid",
    ".cok",
    ".dsv",
    ".ess",
    ".gzip",
    ".sav",
    ".save",
    ".world",
    ".worldinfo",
}


@dataclass(frozen=True)
class OwnedSteamGame:
    app_id: int
    name: str | None = None
    playtime_minutes: int | None = None


@dataclass(frozen=True)
class OwnedGamesSnapshot:
    games: tuple[OwnedSteamGame, ...]
    fetched_at: str | None = None
    steam_id: str | None = None
    source: str = "json"
    path: str | None = None


@dataclass(frozen=True)
class SaveRootEvidence:
    root: str
    linux_sample_files: tuple[str, ...]
    windows_root_exists: bool


@dataclass(frozen=True)
class OwnedGameAudit:
    app_id: int
    name: str
    owned: bool
    installed_on_linux: bool
    has_steam_userdata: bool
    has_steam_autocloud: bool
    category: str
    userdata_paths: tuple[str, ...] = ()
    autocloud_paths: tuple[str, ...] = ()
    save_roots: tuple[SaveRootEvidence, ...] = ()
    compatdata_paths: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def fetch_owned_games_payload(api_key: str, steam_id: str, timeout_seconds: int = 30) -> dict[str, Any]:
    try:
        steam_id_value: int | str = int(steam_id)
    except ValueError:
        steam_id_value = steam_id

    input_json = json.dumps(
        {
            "steamid": steam_id_value,
            "include_appinfo": True,
            "include_played_free_games": True,
        },
        separators=(",", ":"),
    )

    request_attempts = [
        (
            "Steam service API with input_json",
            PARTNER_OWNED_GAMES_ENDPOINT,
            {
                "key": api_key,
                "format": "json",
                "input_json": input_json,
            },
        ),
        (
            "Public Steam API with input_json",
            PUBLIC_OWNED_GAMES_ENDPOINT,
            {
                "key": api_key,
                "format": "json",
                "input_json": input_json,
            },
        ),
        (
            "Public Steam API with flat query parameters",
            PUBLIC_OWNED_GAMES_ENDPOINT,
            {
                "key": api_key,
                "steamid": steam_id,
                "include_appinfo": "true",
                "include_played_free_games": "true",
                "format": "json",
            },
        ),
    ]

    failures: list[str] = []
    last_response_body = ""

    for label, endpoint, request_params in request_attempts:
        request_url = f"{endpoint}?{urlencode(request_params)}"
        try:
            with urlopen(request_url, timeout=timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            try:
                response_body = error.read().decode("utf-8", errors="replace").strip()
            except Exception:
                response_body = ""
            last_response_body = response_body or last_response_body
            failures.append(f"- {label}: HTTP {error.code} {error.reason} at {_redact_key_from_url(request_url)}")
        except URLError as error:
            failures.append(f"- {label}: network error at {_redact_key_from_url(request_url)} ({error.reason})")

    detail_lines = [
        "Steam GetOwnedGames request failed after trying multiple Steam API routes.",
        "Check that your Steam Web API key came from https://steamcommunity.com/dev/apikey",
        "and that the SteamID64 belongs to the same Steam account.",
        "",
        "Attempts:",
        *failures,
    ]
    if last_response_body:
        detail_lines.extend(["", f"Last response body: {last_response_body}"])
    raise RuntimeError("\n".join(detail_lines))


def _redact_key_from_url(request_url: str) -> str:
    parts = urlsplit(request_url)
    redacted_query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        redacted_query.append((key, "<redacted>" if key == "key" else value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(redacted_query), parts.fragment))


def fetch_owned_games(api_key: str, steam_id: str, timeout_seconds: int = 30) -> list[OwnedSteamGame]:
    return parse_owned_games_payload(fetch_owned_games_payload(api_key, steam_id, timeout_seconds=timeout_seconds))


def owned_games_cache_path(steam_id: str) -> Path:
    normalized = re.sub(r"[^0-9A-Za-z_.-]+", "_", steam_id.strip()) or "default"
    return config_root() / "cache" / "owned-games" / f"{normalized}.json"


def save_owned_games_cache(
    path: Path,
    *,
    steam_id: str,
    payload: dict[str, Any],
    fetched_at: str | None = None,
) -> Path:
    document = {
        "version": OWNED_GAMES_CACHE_VERSION,
        "source": "steam_web_api",
        "steam_id": steam_id,
        "fetched_at": fetched_at or datetime.now(timezone.utc).isoformat(),
        "payload": payload,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return path


def load_owned_games_snapshot(path: Path) -> OwnedGamesSnapshot:
    document = json.loads(path.read_text(encoding="utf-8"))
    payload = document
    fetched_at = None
    steam_id = None
    source = "json"

    if isinstance(document, dict) and isinstance(document.get("payload"), dict):
        payload = document["payload"]
        fetched_at_value = document.get("fetched_at")
        steam_id_value = document.get("steam_id")
        source_value = document.get("source")
        fetched_at = fetched_at_value if isinstance(fetched_at_value, str) and fetched_at_value else None
        steam_id = steam_id_value if isinstance(steam_id_value, str) and steam_id_value else None
        source = source_value if isinstance(source_value, str) and source_value else "json"

    games = parse_owned_games_payload(payload)
    return OwnedGamesSnapshot(
        games=tuple(games),
        fetched_at=fetched_at,
        steam_id=steam_id,
        source=source,
        path=str(path),
    )


def refresh_owned_games_cache(
    api_key: str,
    steam_id: str,
    *,
    cache_path: Path | None = None,
    timeout_seconds: int = 30,
) -> OwnedGamesSnapshot:
    payload = fetch_owned_games_payload(api_key, steam_id, timeout_seconds=timeout_seconds)
    target_path = cache_path or owned_games_cache_path(steam_id)
    save_owned_games_cache(target_path, steam_id=steam_id, payload=payload)
    return load_owned_games_snapshot(target_path)


def load_owned_games_json(path: Path) -> list[OwnedSteamGame]:
    return list(load_owned_games_snapshot(path).games)


def parse_owned_games_payload(payload: dict[str, Any]) -> list[OwnedSteamGame]:
    response = payload.get("response")
    if not isinstance(response, dict):
        raise ValueError("Owned games payload is missing a response object")
    games = response.get("games", [])
    if not isinstance(games, list):
        raise ValueError("Owned games payload response.games must be a list")

    owned_games: list[OwnedSteamGame] = []
    for item in games:
        if not isinstance(item, dict):
            raise ValueError("Owned games payload contains a non-object game entry")
        app_id = item.get("appid")
        if not isinstance(app_id, int):
            raise ValueError("Owned games payload game entry is missing an integer appid")
        name = item.get("name")
        playtime = item.get("playtime_forever")
        owned_games.append(
            OwnedSteamGame(
                app_id=app_id,
                name=name if isinstance(name, str) and name else None,
                playtime_minutes=playtime if isinstance(playtime, int) else None,
            )
        )
    return owned_games


def audit_owned_games(
    owned_games: list[OwnedSteamGame],
    *,
    linux_home: Path | None = None,
    extra_steam_library_paths: list[Path] | None = None,
    windows_source_root: Path | None = None,
) -> list[OwnedGameAudit]:
    host_facts = detect_host_facts(
        linux_home,
        extra_steam_library_paths=[normalize_steam_library_path(path) for path in extra_steam_library_paths or []],
    )
    installed_apps = _detect_installed_linux_apps(host_facts)
    userdata_roots = _collect_userdata_roots(host_facts.linux_home, windows_source_root)

    audits: list[OwnedGameAudit] = []
    for owned_game in sorted(owned_games, key=lambda game: ((game.name or "").lower(), game.app_id)):
        installed = installed_apps.get(owned_game.app_id)
        compatdata_paths = tuple(installed["compatdata_paths"]) if installed else ()

        save_roots, autocloud_paths = _scan_local_save_roots(
            compatdata_paths=tuple(Path(path) for path in compatdata_paths),
            windows_source_root=windows_source_root,
        )
        userdata_paths = _find_userdata_paths(owned_game.app_id, userdata_roots)
        local_state_strength = _classify_local_state_strength(save_roots)
        category, notes = _categorize_game(
            has_steam_userdata=bool(userdata_paths),
            has_steam_autocloud=bool(autocloud_paths),
            local_state_strength=local_state_strength,
            installed_on_linux=bool(installed),
        )

        audits.append(
            OwnedGameAudit(
                app_id=owned_game.app_id,
                name=(
                    owned_game.name
                    or (installed["name"] if installed else None)
                    or f"App {owned_game.app_id}"
                ),
                owned=True,
                installed_on_linux=bool(installed),
                has_steam_userdata=bool(userdata_paths),
                has_steam_autocloud=bool(autocloud_paths),
                category=category,
                userdata_paths=userdata_paths,
                autocloud_paths=autocloud_paths,
                save_roots=save_roots,
                compatdata_paths=compatdata_paths,
                notes=notes,
            )
        )
    return audits


def summarize_owned_game_audits(audits: list[OwnedGameAudit]) -> dict[str, int]:
    summary: dict[str, int] = {
        "owned_games": len(audits),
        "installed_on_linux": sum(1 for audit in audits if audit.installed_on_linux),
        "cannot_rely_on_steam_cloud": sum(
            1 for audit in audits if audit.category == "cannot_rely_on_steam_cloud"
        ),
        "cloud_supported_but_local_state_present": sum(
            1 for audit in audits if audit.category == "cloud_supported_but_local_state_present"
        ),
        "steam_cloud_present_no_local_state_found": sum(
            1 for audit in audits if audit.category == "steam_cloud_present_no_local_state_found"
        ),
        "unknown_no_local_evidence": sum(
            1 for audit in audits if audit.category == "unknown_no_local_evidence"
        ),
    }
    return summary


def render_owned_game_audits(audits: list[OwnedGameAudit]) -> str:
    summary = summarize_owned_game_audits(audits)
    lines = [
        "Owned Steam Cloud Audit",
        "",
        "Steam Cloud evidence only means local Steam markers were found.",
        "It does not guarantee that cloud sync is healthy, complete, or current.",
        "Manual verification is still recommended before skipping save migration.",
        "",
        f"Owned games: {summary['owned_games']}",
        f"Installed on Linux: {summary['installed_on_linux']}",
        f"Cannot rely on Steam Cloud: {summary['cannot_rely_on_steam_cloud']}",
        "Cloud supported but local state present: "
        f"{summary['cloud_supported_but_local_state_present']}",
        "Steam Cloud present with no local state found: "
        f"{summary['steam_cloud_present_no_local_state_found']}",
        f"Unknown / no local evidence: {summary['unknown_no_local_evidence']}",
        "",
    ]

    for category in (
        "cannot_rely_on_steam_cloud",
        "cloud_supported_but_local_state_present",
        "steam_cloud_present_no_local_state_found",
        "unknown_no_local_evidence",
    ):
        items = [audit for audit in audits if audit.category == category]
        if not items:
            continue
        lines.append(f"[{category}]")
        for audit in items:
            lines.append(
                f"- {audit.name} ({audit.app_id}) | installed={audit.installed_on_linux} "
                f"| userdata={audit.has_steam_userdata} | autocloud={audit.has_steam_autocloud}"
            )
            for root in audit.save_roots[:3]:
                lines.append(
                    f"  root: {root.root} | windows_match={root.windows_root_exists} "
                    f"| samples: {', '.join(root.linux_sample_files[:3])}"
                )
            for note in audit.notes:
                lines.append(f"  note: {note}")
        lines.append("")

    return "\n".join(lines).rstrip()


def cache_refresh_recommendation(fetched_at: str | None) -> str | None:
    if not fetched_at:
        return None
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(fetched_at)
    except ValueError:
        return None
    if age.days >= CACHE_REFRESH_RECOMMENDATION_DAYS:
        return (
            f"This cached owned-games snapshot is {age.days} days old. "
            "Refresh is recommended before relying on the audit."
        )
    return None


def audits_to_jsonable(audits: list[OwnedGameAudit]) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    for audit in audits:
        payload.append(
            {
                "app_id": audit.app_id,
                "name": audit.name,
                "owned": audit.owned,
                "installed_on_linux": audit.installed_on_linux,
                "has_steam_userdata": audit.has_steam_userdata,
                "has_steam_autocloud": audit.has_steam_autocloud,
                "category": audit.category,
                "userdata_paths": list(audit.userdata_paths),
                "autocloud_paths": list(audit.autocloud_paths),
                "compatdata_paths": list(audit.compatdata_paths),
                "save_roots": [
                    {
                        "root": root.root,
                        "linux_sample_files": list(root.linux_sample_files),
                        "windows_root_exists": root.windows_root_exists,
                    }
                    for root in audit.save_roots
                ],
                "notes": list(audit.notes),
            }
        )
    return payload


def _detect_installed_linux_apps(host_facts: HostFacts) -> dict[int, dict[str, Any]]:
    installed: dict[int, dict[str, Any]] = {}
    for entry in host_facts.steam_library_entries:
        steamapps = Path(entry.path) / "steamapps"
        if not steamapps.exists():
            continue
        for manifest_path in steamapps.glob("appmanifest_*.acf"):
            app_id, name = _parse_manifest(manifest_path)
            if app_id is None:
                continue
            app = installed.setdefault(
                app_id,
                {
                    "name": name or f"App {app_id}",
                    "manifest_paths": [],
                    "compatdata_paths": [],
                },
            )
            if name:
                app["name"] = name
            app["manifest_paths"].append(str(manifest_path))
            compatdata = steamapps / "compatdata" / str(app_id)
            if compatdata.exists():
                app["compatdata_paths"].append(str(compatdata))
    return installed


def _parse_manifest(path: Path) -> tuple[int | None, str | None]:
    text = path.read_text(encoding="utf-8", errors="ignore")
    app_id_match = re.search(r'"appid"\s+"(\d+)"', text)
    name_match = re.search(r'"name"\s+"([^"]+)"', text)
    app_id = int(app_id_match.group(1)) if app_id_match else None
    name = name_match.group(1) if name_match else None
    return app_id, name


def _collect_userdata_roots(linux_home: Path, windows_source_root: Path | None) -> list[Path]:
    roots = [
        linux_home / ".steam/steam/userdata",
        linux_home / ".local/share/Steam/userdata",
        linux_home / "snap/steam/common/.local/share/Steam/userdata",
        linux_home / "snap/steam/common/.steam/steam/userdata",
        linux_home / ".var/app/com.valvesoftware.Steam/.local/share/Steam/userdata",
    ]
    if windows_source_root:
        volume_root = infer_windows_volume_root(windows_source_root)
        if volume_root:
            roots.extend(
                [
                    volume_root / "Program Files (x86)/Steam/userdata",
                    volume_root / "Program Files/Steam/userdata",
                    volume_root / "Steam/userdata",
                ]
            )
    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root.resolve(strict=False))
        if key in seen:
            continue
        seen.add(key)
        unique.append(root)
    return unique


def _find_userdata_paths(app_id: int, userdata_roots: list[Path]) -> tuple[str, ...]:
    matches: list[str] = []
    for root in userdata_roots:
        if not root.exists():
            continue
        for user_dir in root.iterdir():
            if not user_dir.is_dir():
                continue
            remote = user_dir / str(app_id) / "remotecache.vdf"
            if remote.exists():
                matches.append(str(remote))
    return tuple(sorted(matches))


def _scan_local_save_roots(
    *,
    compatdata_paths: tuple[Path, ...],
    windows_source_root: Path | None,
) -> tuple[tuple[SaveRootEvidence, ...], tuple[str, ...]]:
    grouped: dict[str, list[str]] = {}
    autocloud_paths: set[str] = set()

    for compatdata_path in compatdata_paths:
        user_root = compatdata_path / "pfx/drive_c/users/steamuser"
        if not user_root.exists():
            continue
        for base in BASE_PATHS:
            base_root = user_root / base
            if not base_root.exists():
                continue
            for path in base_root.rglob("*"):
                if not path.is_file():
                    continue
                relative = path.relative_to(user_root)
                if relative.name == "steam_autocloud.vdf":
                    autocloud_paths.add(relative.as_posix())
                if not _is_candidate_file(relative):
                    continue
                root_key = _choose_root(relative)
                grouped.setdefault(root_key, [])
                if len(grouped[root_key]) < 8:
                    grouped[root_key].append(relative.as_posix())

    save_roots: list[SaveRootEvidence] = []
    for root_key, samples in sorted(grouped.items()):
        windows_exists = bool(windows_source_root and (windows_source_root / Path(root_key)).exists())
        save_roots.append(
            SaveRootEvidence(
                root=root_key,
                linux_sample_files=tuple(samples),
                windows_root_exists=windows_exists,
            )
        )
    return tuple(save_roots), tuple(sorted(autocloud_paths))


def _is_candidate_file(relative: Path) -> bool:
    name = relative.name.lower()
    if name in EXCLUDED_NAMES:
        return False
    if any(part.lower() in EXCLUDED_PARTS for part in relative.parts[:-1]):
        return False
    suffix = relative.suffix.lower()
    if suffix in EXCLUDED_SUFFIXES:
        return False
    if name in INTERESTING_NAMES:
        return True
    if suffix in INTERESTING_SUFFIXES:
        return True
    for part in relative.parts[:-1]:
        lower = part.lower()
        if any(token in lower for token in INTERESTING_DIR_TOKENS):
            return True
    return False


def _choose_root(relative: Path) -> str:
    parts = relative.parts
    if not parts:
        return "."
    if parts[0] == "Documents":
        if len(parts) >= 3 and parts[1] == "My Games":
            return "/".join(parts[:3])
        return "/".join(parts[: min(2, len(parts))])
    if parts[0] == "Saved Games":
        return "/".join(parts[: min(2, len(parts))])
    if parts[:2] == ("AppData", "Local"):
        return "/".join(parts[: min(4, len(parts))])
    if parts[:2] == ("AppData", "LocalLow"):
        return "/".join(parts[: min(4, len(parts))])
    if parts[:2] == ("AppData", "Roaming"):
        return "/".join(parts[: min(4, len(parts))])
    return "/".join(parts[: min(3, len(parts))])


def _classify_local_state_strength(save_roots: tuple[SaveRootEvidence, ...]) -> str:
    if not save_roots:
        return "none"

    for root in save_roots:
        root_parts = [part.lower() for part in Path(root.root).parts]
        if any(token in STRONG_SAVE_DIR_TOKENS for token in root_parts):
            return "strong"
        for sample in root.linux_sample_files:
            sample_path = Path(sample)
            if sample_path.suffix.lower() in STRONG_SAVE_SUFFIXES:
                return "strong"
            sample_parts = [part.lower() for part in sample_path.parts[:-1]]
            if any(token in STRONG_SAVE_DIR_TOKENS for token in sample_parts):
                return "strong"
    return "weak"


def _categorize_game(
    *,
    has_steam_userdata: bool,
    has_steam_autocloud: bool,
    local_state_strength: str,
    installed_on_linux: bool,
) -> tuple[str, tuple[str, ...]]:
    has_local_state = local_state_strength in {"strong", "weak"}

    if local_state_strength == "strong" and not has_steam_userdata and not has_steam_autocloud:
        return (
            "cannot_rely_on_steam_cloud",
            ("Local save-like files were found with no Steam Cloud evidence.",),
        )
    if has_local_state and (has_steam_userdata or has_steam_autocloud):
        return (
            "cloud_supported_but_local_state_present",
            ("Steam Cloud evidence exists, but meaningful local state is also present.",),
        )
    if has_steam_userdata or has_steam_autocloud:
        return (
            "steam_cloud_present_no_local_state_found",
            ("Steam Cloud evidence exists, but no local save-like files were detected in installed prefixes.",),
        )
    if local_state_strength == "weak":
        return (
            "unknown_no_local_evidence",
            ("Only generic local state was detected; this is not strong enough to prove local save migration is required.",),
        )
    if installed_on_linux:
        return (
            "unknown_no_local_evidence",
            ("The title is installed locally, but no save-like files or Steam Cloud evidence were detected.",),
        )
    return (
        "unknown_no_local_evidence",
        ("The title is owned but no installed local evidence was available for classification.",),
    )
