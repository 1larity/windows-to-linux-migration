from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class WindowsSource:
    path: str
    required: bool = False


@dataclass(frozen=True)
class LinuxTarget:
    variant: str
    path: str
    priority: int = 100


@dataclass(frozen=True)
class DetectionHints:
    markers: tuple[str, ...] = ()
    steam_app_id: int | None = None


@dataclass(frozen=True)
class MigrationDefinition:
    schema_version: int
    id: str
    display_name: str
    kind: str
    windows_sources: tuple[WindowsSource, ...]
    linux_targets: tuple[LinuxTarget, ...]
    description: str = ""
    include_globs: tuple[str, ...] = ()
    exclude_globs: tuple[str, ...] = ()
    detection: DetectionHints = field(default_factory=DetectionHints)
    evidence: tuple[str, ...] = ()
    risk_flags: tuple[str, ...] = ()
    confidence: str = "medium"
    apply_mode: str = "merge"
    notes: tuple[str, ...] = ()
    handler: str | None = None

    @property
    def name(self) -> str:
        return self.display_name

    @property
    def target_candidates(self) -> list[LinuxTarget]:
        return list(self.linux_targets)


@dataclass(frozen=True)
class ResolvedTarget:
    variant: str
    path: str
    reason: str


@dataclass(frozen=True)
class SteamLibraryEntry:
    path: str
    source_root: str
    exists: bool


@dataclass(frozen=True)
class SteamAppDiagnostics:
    app_id: int
    manifest_paths: tuple[str, ...] = ()
    compatdata_paths: tuple[str, ...] = ()
    stale_library_paths: tuple[str, ...] = ()
    searched_library_paths: tuple[str, ...] = ()

    @property
    def installed(self) -> bool:
        return bool(self.manifest_paths or self.compatdata_paths)


@dataclass
class MatchedFile:
    source_path: str
    relative_path: str
    size: int


@dataclass
class SourceMatch:
    source_path: str
    exists: bool
    file_count: int
    total_bytes: int
    files: list[MatchedFile]
    included_files: list[str]


@dataclass
class DefinitionScanResult:
    definition_id: str
    name: str
    kind: str
    confidence: str
    apply_mode: str
    handler: str | None
    steam_app_id: int | None
    matches: list[SourceMatch]
    linux_targets: list[LinuxTarget]
    resolved_target: ResolvedTarget | None
    evidence: list[str]
    risk_flags: list[str]
    notes: list[str]

    @property
    def total_bytes(self) -> int:
        return sum(match.total_bytes for match in self.matches)

    @property
    def file_count(self) -> int:
        return sum(match.file_count for match in self.matches)


@dataclass(frozen=True)
class PlannedFileAction:
    source_path: str
    relative_path: str
    target_path: str
    size: int
    conflict: bool


@dataclass(frozen=True)
class PlannedSteamDiagnostics:
    app_id: int
    installed: bool
    searched_library_paths: tuple[str, ...] = ()
    stale_library_paths: tuple[str, ...] = ()
    manifest_paths: tuple[str, ...] = ()
    compatdata_paths: tuple[str, ...] = ()


@dataclass
class PlannedItem:
    definition_id: str
    name: str
    kind: str
    confidence: str
    apply_mode: str
    target_path: str | None
    target_reason: str | None
    default_selected: bool
    file_actions: list[PlannedFileAction]
    evidence: list[str]
    risk_flags: list[str]
    notes: list[str]
    backup_root: str | None
    steam_diagnostics: PlannedSteamDiagnostics | None = None

    @property
    def file_count(self) -> int:
        return len(self.file_actions)

    @property
    def total_bytes(self) -> int:
        return sum(action.size for action in self.file_actions)

    @property
    def conflict_count(self) -> int:
        return sum(1 for action in self.file_actions if action.conflict)


@dataclass
class DryRunPlan:
    source_root: str
    linux_home: str
    output_dir: str
    created_at: str
    items: list[PlannedItem]
    warnings: list[str]

    @property
    def selected_definition_ids(self) -> list[str]:
        return [item.definition_id for item in self.items if item.default_selected]

    @property
    def summary(self) -> dict[str, int]:
        return {
            "items": len(self.items),
            "files": sum(item.file_count for item in self.items),
            "bytes": sum(item.total_bytes for item in self.items),
            "conflicts": sum(item.conflict_count for item in self.items),
        }


@dataclass
class AppliedItemReport:
    definition_id: str
    name: str
    status: str
    target_path: str | None
    copied_files: int
    copied_bytes: int
    backup_files: int
    backup_bytes: int
    warnings: list[str]


@dataclass
class ApplyReport:
    source_root: str
    output_dir: str
    created_at: str
    selected_definition_ids: list[str]
    items: list[AppliedItemReport]
    warnings: list[str]

    @property
    def summary(self) -> dict[str, int]:
        return {
            "items": len(self.items),
            "copied_files": sum(item.copied_files for item in self.items),
            "copied_bytes": sum(item.copied_bytes for item in self.items),
            "backup_files": sum(item.backup_files for item in self.items),
            "backup_bytes": sum(item.backup_bytes for item in self.items),
        }


def to_jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: to_jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [to_jsonable(item) for item in value]
    if hasattr(value, "__dict__"):
        return {key: to_jsonable(item) for key, item in value.__dict__.items()}
    return value
