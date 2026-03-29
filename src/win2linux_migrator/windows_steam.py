from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
import re


@dataclass(frozen=True)
class WindowsSteamLibrary:
    windows_path: str
    resolved_path: str | None
    source: str


def infer_windows_volume_root(source_root: Path) -> Path | None:
    resolved = source_root.expanduser().resolve(strict=False)
    for ancestor in (resolved, *resolved.parents):
        if ancestor.name.lower() == "users":
            return ancestor.parent
    return None


def _parse_windows_libraryfolders(path: Path) -> list[str]:
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8", errors="ignore")
    return re.findall(r'"path"\s+"([^"]+)"', text)


def _map_windows_path_to_mount(windows_path: str, volume_root: Path) -> str | None:
    normalized = windows_path.replace("\\\\", "\\")
    pure = PureWindowsPath(normalized)
    parts = list(pure.parts)
    if not parts:
        return None

    drive = pure.drive.rstrip(":").upper()
    relative_parts = [part for part in parts[1:] if part not in {"\\", "/"}]
    if not relative_parts:
        return None

    if drive == "C":
        candidate = volume_root.joinpath(*relative_parts)
        if candidate.exists():
            return str(candidate.resolve(strict=False))

    sibling_root = volume_root.parent
    if not sibling_root.exists():
        return None

    matches: list[Path] = []
    for sibling in sibling_root.iterdir():
        if not sibling.is_dir() or sibling == volume_root:
            continue
        candidate = sibling.joinpath(*relative_parts)
        if candidate.exists():
            matches.append(candidate.resolve(strict=False))

    if len(matches) == 1:
        return str(matches[0])
    return None


def detect_windows_steam_libraries(source_root: Path) -> list[WindowsSteamLibrary]:
    volume_root = infer_windows_volume_root(source_root)
    if volume_root is None:
        return []

    libraries: list[WindowsSteamLibrary] = []
    seen: set[str] = set()
    steam_roots = [
        volume_root / "Program Files (x86)" / "Steam",
        volume_root / "Program Files" / "Steam",
        volume_root / "Steam",
    ]

    for steam_root in steam_roots:
        if not steam_root.exists():
            continue
        resolved_root = str(steam_root.resolve(strict=False))
        if resolved_root not in seen:
            seen.add(resolved_root)
            libraries.append(
                WindowsSteamLibrary(
                    windows_path=str(steam_root),
                    resolved_path=resolved_root,
                    source="local_install",
                )
            )

        for raw_path in _parse_windows_libraryfolders(steam_root / "steamapps/libraryfolders.vdf"):
            resolved_path = _map_windows_path_to_mount(raw_path, volume_root)
            key = resolved_path or raw_path
            if key in seen:
                continue
            seen.add(key)
            libraries.append(
                WindowsSteamLibrary(
                    windows_path=raw_path,
                    resolved_path=resolved_path,
                    source="libraryfolders_vdf",
                )
            )

    return libraries
