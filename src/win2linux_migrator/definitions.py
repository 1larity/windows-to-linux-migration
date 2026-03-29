from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import DetectionHints, LinuxTarget, MigrationDefinition, WindowsSource

SUPPORTED_KINDS = {"documents", "app_config", "dot_config", "game_save", "manual_review"}
SUPPORTED_VARIANTS = {"existing", "native", "snap", "flatpak", "staging"}
SUPPORTED_CONFIDENCE = {"high", "medium", "low"}
SUPPORTED_APPLY_MODES = {"merge", "overwrite_with_backup", "stage_only", "manual_review"}
SUPPORTED_HANDLERS = {"cities_skylines_ii", "dyson_sphere_program"}


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def definitions_root() -> Path:
    return project_root() / "migration_definitions"


def builtin_definitions_dir() -> Path:
    return definitions_root() / "builtin"


def schema_path() -> Path:
    return definitions_root() / "schema-v1.json"


def _ensure_type(value: Any, expected: type, field_name: str, source: Path) -> Any:
    if not isinstance(value, expected):
        raise ValueError(f"{source}: field '{field_name}' must be of type {expected.__name__}")
    return value


def _as_string_tuple(value: Any, field_name: str, source: Path) -> tuple[str, ...]:
    items = _ensure_type(value, list, field_name, source)
    for item in items:
        if not isinstance(item, str):
            raise ValueError(f"{source}: field '{field_name}' must contain only strings")
    return tuple(items)


def _parse_windows_sources(value: Any, source: Path) -> tuple[WindowsSource, ...]:
    items = _ensure_type(value, list, "windows_sources", source)
    parsed: list[WindowsSource] = []
    for item in items:
        entry = _ensure_type(item, dict, "windows_sources[]", source)
        path = entry.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError(f"{source}: windows_sources[] requires a non-empty 'path'")
        required = bool(entry.get("required", False))
        parsed.append(WindowsSource(path=path, required=required))
    if not parsed:
        raise ValueError(f"{source}: at least one windows source is required")
    return tuple(parsed)


def _parse_linux_targets(value: Any, source: Path) -> tuple[LinuxTarget, ...]:
    items = _ensure_type(value, list, "linux_targets", source)
    parsed: list[LinuxTarget] = []
    for item in items:
        entry = _ensure_type(item, dict, "linux_targets[]", source)
        variant = entry.get("variant")
        path = entry.get("path")
        priority = entry.get("priority", 100)
        if variant not in SUPPORTED_VARIANTS:
            raise ValueError(f"{source}: unsupported linux target variant '{variant}'")
        if not isinstance(path, str) or not path:
            raise ValueError(f"{source}: linux_targets[] requires a non-empty 'path'")
        if not isinstance(priority, int) or priority < 0:
            raise ValueError(f"{source}: linux_targets[] priority must be a non-negative integer")
        parsed.append(LinuxTarget(variant=variant, path=path, priority=priority))
    if not parsed:
        raise ValueError(f"{source}: at least one linux target is required")
    return tuple(parsed)


def _parse_detection(value: Any, source: Path) -> DetectionHints:
    if value is None:
        return DetectionHints()
    entry = _ensure_type(value, dict, "detection", source)
    markers = _as_string_tuple(entry.get("markers", []), "detection.markers", source)
    steam_app_id = entry.get("steam_app_id")
    if steam_app_id is not None and (not isinstance(steam_app_id, int) or steam_app_id < 1):
        raise ValueError(f"{source}: detection.steam_app_id must be a positive integer")
    return DetectionHints(markers=markers, steam_app_id=steam_app_id)


def parse_definition(payload: dict[str, Any], source: Path) -> MigrationDefinition:
    required_fields = {
        "schema_version",
        "id",
        "display_name",
        "kind",
        "windows_sources",
        "linux_targets",
        "confidence",
    }
    missing = sorted(required_fields - payload.keys())
    if missing:
        raise ValueError(f"{source}: missing required fields: {', '.join(missing)}")

    schema_version = payload["schema_version"]
    if schema_version != 1:
        raise ValueError(f"{source}: unsupported schema_version '{schema_version}'")

    definition_id = payload["id"]
    display_name = payload["display_name"]
    kind = payload["kind"]
    confidence = payload["confidence"]
    apply_mode = payload.get("apply_mode", "merge")

    if not isinstance(definition_id, str) or not definition_id:
        raise ValueError(f"{source}: field 'id' must be a non-empty string")
    if not isinstance(display_name, str) or not display_name:
        raise ValueError(f"{source}: field 'display_name' must be a non-empty string")
    if kind not in SUPPORTED_KINDS:
        raise ValueError(f"{source}: unsupported kind '{kind}'")
    if confidence not in SUPPORTED_CONFIDENCE:
        raise ValueError(f"{source}: unsupported confidence '{confidence}'")
    if apply_mode not in SUPPORTED_APPLY_MODES:
        raise ValueError(f"{source}: unsupported apply_mode '{apply_mode}'")

    description = payload.get("description", "")
    if not isinstance(description, str):
        raise ValueError(f"{source}: field 'description' must be a string")

    handler = payload.get("handler")
    if handler is not None and not isinstance(handler, str):
        raise ValueError(f"{source}: field 'handler' must be a string when present")
    if handler is not None and handler not in SUPPORTED_HANDLERS:
        raise ValueError(f"{source}: unsupported handler '{handler}'")

    return MigrationDefinition(
        schema_version=schema_version,
        id=definition_id,
        display_name=display_name,
        kind=kind,
        windows_sources=_parse_windows_sources(payload["windows_sources"], source),
        linux_targets=_parse_linux_targets(payload["linux_targets"], source),
        description=description,
        include_globs=_as_string_tuple(payload.get("include_globs", []), "include_globs", source),
        exclude_globs=_as_string_tuple(payload.get("exclude_globs", []), "exclude_globs", source),
        detection=_parse_detection(payload.get("detection"), source),
        evidence=_as_string_tuple(payload.get("evidence", []), "evidence", source),
        risk_flags=_as_string_tuple(payload.get("risk_flags", []), "risk_flags", source),
        confidence=confidence,
        apply_mode=apply_mode,
        notes=_as_string_tuple(payload.get("notes", []), "notes", source),
        handler=handler,
    )


def load_definition_file(path: Path) -> MigrationDefinition:
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload = _ensure_type(payload, dict, "root", path)
    return parse_definition(payload, path)


def _is_definition_file(path: Path) -> bool:
    if not path.is_file() or path.suffix.lower() != ".json":
        return False
    if path.name.startswith("schema-"):
        return False
    return True


def iter_definition_files(directory: Path) -> list[Path]:
    if not directory.exists():
        return []
    return sorted(path for path in directory.glob("*.json") if _is_definition_file(path))


def load_definitions(additional_dirs: list[Path] | None = None) -> list[MigrationDefinition]:
    directories = [builtin_definitions_dir(), *(additional_dirs or [])]
    loaded: dict[str, MigrationDefinition] = {}
    for directory in directories:
        for path in iter_definition_files(directory):
            definition = load_definition_file(path)
            loaded[definition.id] = definition
    return sorted(loaded.values(), key=lambda definition: (definition.kind, definition.name.lower()))


def load_builtin_definitions() -> list[MigrationDefinition]:
    return load_definitions([])
