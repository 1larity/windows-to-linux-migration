from __future__ import annotations

from dataclasses import asdict
from fnmatch import fnmatch
from pathlib import Path
from typing import Callable

from .host import detect_host_facts, resolve_target
from .models import DefinitionScanResult, MatchedFile, MigrationDefinition, SourceMatch


ScanProgressCallback = Callable[[str], None]


def _normalize_relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _matches_any(path: str, patterns: list[str]) -> bool:
    return any(fnmatch(path, pattern) for pattern in patterns)


def _iter_included_files(
    root: Path,
    definition: MigrationDefinition,
    progress_callback: ScanProgressCallback | None = None,
) -> list[Path]:
    if root.is_file():
        relative = root.name
        if definition.include_globs and not _matches_any(relative, list(definition.include_globs)):
            return []
        if definition.exclude_globs and _matches_any(relative, list(definition.exclude_globs)):
            return []
        return [root]

    files: list[Path] = []
    last_reported_dir: str | None = None
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        current_dir = str(path.parent)
        if progress_callback and current_dir != last_reported_dir:
            progress_callback(current_dir)
            last_reported_dir = current_dir
        relative = _normalize_relative(path, root)
        if definition.include_globs and not _matches_any(relative, list(definition.include_globs)):
            continue
        if definition.exclude_globs and _matches_any(relative, list(definition.exclude_globs)):
            continue
        files.append(path)
    return files


def _scan_source(
    source_root: Path,
    source_relative: str,
    definition: MigrationDefinition,
    progress_callback: ScanProgressCallback | None = None,
) -> SourceMatch:
    source_path = source_root / source_relative
    if progress_callback:
        progress_callback(str(source_path))
    if not source_path.exists():
        return SourceMatch(
            source_path=str(source_path),
            exists=False,
            file_count=0,
            total_bytes=0,
            files=[],
            included_files=[],
        )

    files = _iter_included_files(source_path, definition, progress_callback=progress_callback)
    matched_files = [
        MatchedFile(
            source_path=str(path),
            relative_path=_normalize_relative(path, source_path),
            size=path.stat().st_size,
        )
        for path in files
    ]
    return SourceMatch(
        source_path=str(source_path),
        exists=True,
        file_count=len(matched_files),
        total_bytes=sum(path.size for path in matched_files),
        files=matched_files,
        included_files=[path.source_path for path in matched_files[:20]],
    )


def scan_rules(
    source_root: Path,
    rules: list[MigrationDefinition],
    linux_home: Path | None = None,
    progress_callback: ScanProgressCallback | None = None,
) -> list[DefinitionScanResult]:
    host_facts = detect_host_facts(linux_home)
    results: list[DefinitionScanResult] = []
    for rule in rules:
        if progress_callback:
            progress_callback(f"Scanning rule: {rule.name}")
        matches = [
            _scan_source(source_root, source.path, rule, progress_callback=progress_callback)
            for source in rule.windows_sources
        ]
        has_presence = any(match.exists for match in matches)
        has_included_files = any(match.file_count for match in matches)
        if has_presence and (has_included_files or rule.kind == "manual_review"):
            results.append(
                DefinitionScanResult(
                    definition_id=rule.id,
                    name=rule.name,
                    kind=rule.kind,
                    confidence=rule.confidence,
                    apply_mode=rule.apply_mode,
                    handler=rule.handler,
                    steam_app_id=rule.detection.steam_app_id,
                    matches=matches,
                    linux_targets=rule.target_candidates,
                    resolved_target=resolve_target(rule, host_facts),
                    evidence=list(rule.evidence),
                    risk_flags=list(rule.risk_flags),
                    notes=list(rule.notes),
                )
            )
    return results


def summarize_results(results: list[DefinitionScanResult]) -> dict[str, int]:
    return {
        "items": len(results),
        "files": sum(result.file_count for result in results),
        "bytes": sum(result.total_bytes for result in results),
    }


def to_serializable(results: list[DefinitionScanResult]) -> list[dict]:
    payload: list[dict] = []
    for result in results:
        item = {
            "rule_id": result.definition_id,
            "name": result.name,
            "kind": result.kind,
            "confidence": result.confidence,
            "apply_mode": result.apply_mode,
            "handler": result.handler,
            "steam_app_id": result.steam_app_id,
            "total_bytes": result.total_bytes,
            "file_count": result.file_count,
            "linux_targets": [asdict(target) for target in result.linux_targets],
            "resolved_target": asdict(result.resolved_target) if result.resolved_target else None,
            "evidence": list(result.evidence),
            "risk_flags": list(result.risk_flags),
            "notes": list(result.notes),
            "matches": [
                {
                    "source_path": match.source_path,
                    "exists": match.exists,
                    "file_count": match.file_count,
                    "total_bytes": match.total_bytes,
                    "included_files": list(match.included_files),
                }
                for match in result.matches
            ],
        }
        payload.append(item)
    return payload


def format_bytes(value: int) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(value)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"
