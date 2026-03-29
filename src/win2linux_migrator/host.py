from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from .models import (
    LinuxTarget,
    MigrationDefinition,
    ResolvedTarget,
    SteamAppDiagnostics,
    SteamLibraryEntry,
)


@dataclass(frozen=True)
class HostFacts:
    linux_home: Path
    steam_roots: tuple[Path, ...] = ()
    steam_libraries: tuple[Path, ...] = ()
    steam_library_entries: tuple[SteamLibraryEntry, ...] = ()

    def resolve_path(self, target: LinuxTarget) -> Path:
        candidate = Path(target.path).expanduser()
        if candidate.is_absolute():
            return candidate
        return self.linux_home / candidate


def detect_host_facts(
    linux_home: Path | None = None,
    extra_steam_library_paths: list[Path] | None = None,
) -> HostFacts:
    home = linux_home.expanduser().resolve() if linux_home else Path.home().resolve()
    steam_roots = _detect_steam_roots(home)
    steam_library_entries = _detect_steam_libraries(steam_roots, extra_steam_library_paths or [])
    steam_libraries = [Path(entry.path) for entry in steam_library_entries]
    return HostFacts(
        linux_home=home,
        steam_roots=tuple(steam_roots),
        steam_libraries=tuple(steam_libraries),
        steam_library_entries=tuple(steam_library_entries),
    )


def _detect_steam_roots(linux_home: Path) -> list[Path]:
    candidates = [
        linux_home / ".local/share/Steam",
        linux_home / "snap/steam/common/.local/share/Steam",
        linux_home / "snap/steam/common/.steam/steam",
        linux_home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
        linux_home / ".steam/steam",
    ]
    return [path for path in candidates if path.exists()]


def _parse_libraryfolders(libraryfolders_path: Path, source_root: Path) -> list[SteamLibraryEntry]:
    if not libraryfolders_path.exists():
        return []
    text = libraryfolders_path.read_text(encoding="utf-8", errors="ignore")
    raw_paths = re.findall(r'"path"\s+"([^"]+)"', text)
    libraries: list[SteamLibraryEntry] = []
    for raw_path in raw_paths:
        normalized = raw_path.replace("\\\\", "\\")
        candidate = Path(normalized).expanduser()
        resolved = candidate.resolve(strict=False)
        libraries.append(
            SteamLibraryEntry(
                path=str(resolved),
                source_root=str(source_root),
                exists=resolved.exists(),
            )
        )
    return libraries


def _dedupe_library_entries(entries: list[SteamLibraryEntry]) -> list[SteamLibraryEntry]:
    seen: set[str] = set()
    unique: list[SteamLibraryEntry] = []
    for entry in entries:
        if entry.path in seen:
            continue
        seen.add(entry.path)
        unique.append(entry)
    return unique


def normalize_steam_library_path(path: Path) -> Path:
    candidate = path.expanduser()
    if candidate.name == "steamapps":
        candidate = candidate.parent
    return candidate.resolve(strict=False)


def _detect_steam_libraries(
    steam_roots: list[Path],
    extra_steam_library_paths: list[Path],
) -> list[SteamLibraryEntry]:
    libraries: list[SteamLibraryEntry] = []
    for root in steam_roots:
        libraries.append(
            SteamLibraryEntry(
                path=str(root),
                source_root=str(root),
                exists=root.exists(),
            )
        )
        libraries.extend(_parse_libraryfolders(root / "steamapps/libraryfolders.vdf", root))
    for path in extra_steam_library_paths:
        normalized = normalize_steam_library_path(path)
        libraries.append(
            SteamLibraryEntry(
                path=str(normalized),
                source_root="user_override",
                exists=normalized.exists(),
            )
        )
    return _dedupe_library_entries(libraries)


def diagnose_steam_app(host_facts: HostFacts, app_id: int) -> SteamAppDiagnostics:
    manifest_paths: list[str] = []
    compatdata_paths: list[str] = []
    stale_library_paths: list[str] = []
    searched_library_paths: list[str] = []

    for entry in host_facts.steam_library_entries:
        searched_library_paths.append(entry.path)
        library = Path(entry.path)
        manifest = library / "steamapps" / f"appmanifest_{app_id}.acf"
        compatdata = library / "steamapps" / "compatdata" / str(app_id)

        if not entry.exists:
            stale_library_paths.append(entry.path)
            continue
        if manifest.exists():
            manifest_paths.append(str(manifest))
        if compatdata.exists():
            compatdata_paths.append(str(compatdata))

    return SteamAppDiagnostics(
        app_id=app_id,
        manifest_paths=tuple(manifest_paths),
        compatdata_paths=tuple(compatdata_paths),
        stale_library_paths=tuple(stale_library_paths),
        searched_library_paths=tuple(searched_library_paths),
    )


def resolve_target(definition: MigrationDefinition, host_facts: HostFacts) -> ResolvedTarget | None:
    if not definition.linux_targets:
        return None

    ordered_targets = sorted(definition.linux_targets, key=lambda target: (target.priority, target.variant))

    for target in ordered_targets:
        resolved_path = host_facts.resolve_path(target)
        if resolved_path.exists():
            return ResolvedTarget(
                variant=target.variant,
                path=str(resolved_path),
                reason="existing_target_path",
            )

    preferred = ordered_targets[0]
    return ResolvedTarget(
        variant=preferred.variant,
        path=str(host_facts.resolve_path(preferred)),
        reason="preferred_variant_fallback",
    )
