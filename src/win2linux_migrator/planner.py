from __future__ import annotations

import json
import shutil
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from .handlers import resolve_handler_override
from .host import detect_host_facts, diagnose_steam_app
from .models import (
    ApplyReport,
    AppliedItemReport,
    DefinitionScanResult,
    DryRunPlan,
    PlannedFileAction,
    PlannedItem,
    PlannedSteamDiagnostics,
)
from .scanner import format_bytes


def timestamp_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def default_output_dir(prefix: str = "run") -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path.cwd() / "artifacts" / f"{prefix}-{stamp}"


def _default_selected(result: DefinitionScanResult) -> bool:
    if result.apply_mode in {"manual_review", "stage_only"}:
        return False
    if result.confidence != "high":
        return False
    if result.kind == "game_save":
        return False
    return True


def _unsafe_target_reason(path: Path) -> str | None:
    current = path
    while True:
        if current.is_symlink():
            if current == path:
                return f"target is a symlink: {current}"
            return f"target path includes symlink ancestor: {current}"
        if current == path and current.exists() and not current.is_file():
            return f"existing target is not a regular file: {current}"
        if current != path and current.exists() and not current.is_dir():
            return f"target path ancestor is not a directory: {current}"
        if current.parent == current:
            return None
        current = current.parent


def _backup_run_directory_name(created_at: str) -> str:
    return (
        created_at.replace(":", "")
        .replace("+", "_plus_")
        .replace("-", "")
    )


def build_dry_run_plan(
    source_root: Path,
    linux_home: Path,
    results: list[DefinitionScanResult],
    output_dir: Path,
    extra_steam_library_paths: list[Path] | None = None,
) -> DryRunPlan:
    created_at = timestamp_now()
    host_facts = detect_host_facts(linux_home, extra_steam_library_paths=extra_steam_library_paths)
    warnings: list[str] = []
    items: list[PlannedItem] = []
    backup_root = output_dir / "backups" / _backup_run_directory_name(created_at)

    for result in results:
        target_path = result.resolved_target.path if result.resolved_target else None
        target_reason = result.resolved_target.reason if result.resolved_target else None
        apply_mode = result.apply_mode
        notes = list(result.notes)
        risk_flags = list(result.risk_flags)
        steam_diagnostics = None

        if result.steam_app_id:
            diagnostics = diagnose_steam_app(host_facts, result.steam_app_id)
            steam_diagnostics = PlannedSteamDiagnostics(
                app_id=diagnostics.app_id,
                installed=diagnostics.installed,
                searched_library_paths=diagnostics.searched_library_paths,
                stale_library_paths=diagnostics.stale_library_paths,
                manifest_paths=diagnostics.manifest_paths,
                compatdata_paths=diagnostics.compatdata_paths,
            )
            if diagnostics.manifest_paths:
                notes.append(
                    f"Steam manifest detected for app {result.steam_app_id}: {diagnostics.manifest_paths[0]}"
                )
            if diagnostics.compatdata_paths:
                notes.append(
                    f"Steam compatdata root detected for app {result.steam_app_id}: {diagnostics.compatdata_paths[0]}"
                )
            if diagnostics.stale_library_paths:
                notes.append(
                    "Steam library paths configured on this host but currently missing: "
                    + ", ".join(diagnostics.stale_library_paths)
                )
            if not diagnostics.installed:
                notes.append(
                    f"No installed Steam manifest or compatdata root was found on this host for app {result.steam_app_id}."
                )

        override = resolve_handler_override(result, host_facts)
        if override:
            if override.target_path is not None:
                target_path = override.target_path
            if override.target_reason is not None:
                target_reason = override.target_reason
            if override.apply_mode is not None:
                apply_mode = override.apply_mode
            notes.extend(override.notes)
            warnings.extend(override.warnings)

        file_actions: list[PlannedFileAction] = []

        if target_path is None:
            warnings.append(f"{result.definition_id}: no resolved target path")

        target_base = Path(target_path) if target_path else None
        unsafe_target_details: list[str] = []

        for match in result.matches:
            for file in match.files:
                if target_base is None:
                    continue
                destination = target_base / file.relative_path
                unsafe_reason = _unsafe_target_reason(destination)
                if unsafe_reason:
                    unsafe_target_details.append(f"{destination} ({unsafe_reason})")
                file_actions.append(
                    PlannedFileAction(
                        source_path=file.source_path,
                        relative_path=file.relative_path,
                        target_path=str(destination),
                        size=file.size,
                        conflict=destination.exists(),
                    )
                )

        if unsafe_target_details:
            apply_mode = "manual_review"
            if "unsafe_target_path" not in risk_flags:
                risk_flags.append("unsafe_target_path")
            preview = "; ".join(unsafe_target_details[:3])
            notes.append(
                "Unsafe target paths were detected and apply was blocked until they are resolved: "
                + preview
            )
            warnings.append(f"{result.definition_id}: unsafe target paths detected: {preview}")

        if apply_mode == "manual_review":
            warnings.append(f"{result.definition_id}: manual review required before apply")
        if apply_mode == "stage_only":
            warnings.append(f"{result.definition_id}: stage-only item requires manual follow-up")
        if steam_diagnostics and steam_diagnostics.stale_library_paths:
            warnings.append(
                f"{result.definition_id}: Steam library paths configured but missing: "
                + ", ".join(steam_diagnostics.stale_library_paths)
            )

        plan_like_result = DefinitionScanResult(
            definition_id=result.definition_id,
            name=result.name,
            kind=result.kind,
            confidence=result.confidence,
            apply_mode=apply_mode,
            handler=result.handler,
            steam_app_id=result.steam_app_id,
            matches=result.matches,
            linux_targets=result.linux_targets,
            resolved_target=result.resolved_target,
            evidence=result.evidence,
            risk_flags=risk_flags,
            notes=notes,
        )
        items.append(
            PlannedItem(
                definition_id=result.definition_id,
                name=result.name,
                kind=result.kind,
                confidence=result.confidence,
                apply_mode=apply_mode,
                target_path=target_path,
                target_reason=target_reason,
                default_selected=_default_selected(plan_like_result),
                file_actions=file_actions,
                evidence=list(result.evidence),
                risk_flags=risk_flags,
                notes=notes,
                backup_root=str(backup_root / result.definition_id) if file_actions else None,
                steam_diagnostics=steam_diagnostics,
            )
        )

    return DryRunPlan(
        source_root=str(source_root),
        linux_home=str(linux_home),
        output_dir=str(output_dir),
        created_at=created_at,
        items=items,
        warnings=warnings,
    )


def _plan_to_dict(plan: DryRunPlan) -> dict:
    payload = {
        "source_root": plan.source_root,
        "linux_home": plan.linux_home,
        "output_dir": plan.output_dir,
        "created_at": plan.created_at,
        "summary": plan.summary,
        "warnings": list(plan.warnings),
        "items": [],
    }
    for item in plan.items:
        payload["items"].append(
            {
                "definition_id": item.definition_id,
                "name": item.name,
                "kind": item.kind,
                "confidence": item.confidence,
                "apply_mode": item.apply_mode,
                "target_path": item.target_path,
                "target_reason": item.target_reason,
                "default_selected": item.default_selected,
                "file_count": item.file_count,
                "total_bytes": item.total_bytes,
                "conflict_count": item.conflict_count,
                "evidence": list(item.evidence),
                "risk_flags": list(item.risk_flags),
                "notes": list(item.notes),
                "backup_root": item.backup_root,
                "steam_diagnostics": asdict(item.steam_diagnostics) if item.steam_diagnostics else None,
                "sample_actions": [asdict(action) for action in item.file_actions[:20]],
            }
        )
    return payload


def render_plan_markdown(plan: DryRunPlan) -> str:
    summary = plan.summary
    lines = [
        "# Migration Plan",
        "",
        f"- Created: `{plan.created_at}`",
        f"- Source: `{plan.source_root}`",
        f"- Linux home: `{plan.linux_home}`",
        f"- Output dir: `{plan.output_dir}`",
        f"- Items: `{summary['items']}`",
        f"- Files: `{summary['files']}`",
        f"- Bytes: `{format_bytes(summary['bytes'])}`",
        f"- Conflicts: `{summary['conflicts']}`",
        "",
    ]

    if plan.warnings:
        lines.extend(["## Warnings", ""])
        for warning in plan.warnings:
            lines.append(f"- {warning}")
        lines.append("")

    lines.extend(["## Items", ""])
    for item in plan.items:
        lines.append(f"### {item.name}")
        lines.append("")
        lines.append(f"- Definition: `{item.definition_id}`")
        lines.append(f"- Kind: `{item.kind}`")
        lines.append(f"- Confidence: `{item.confidence}`")
        lines.append(f"- Apply mode: `{item.apply_mode}`")
        lines.append(f"- Default selected: `{item.default_selected}`")
        lines.append(f"- Target: `{item.target_path or 'unresolved'}`")
        lines.append(f"- File count: `{item.file_count}`")
        lines.append(f"- Size: `{format_bytes(item.total_bytes)}`")
        lines.append(f"- Conflicts: `{item.conflict_count}`")
        if item.steam_diagnostics:
            lines.append(f"- Steam app id: `{item.steam_diagnostics.app_id}`")
            lines.append(f"- Steam installed on host: `{item.steam_diagnostics.installed}`")
            if item.steam_diagnostics.stale_library_paths:
                lines.append(
                    "- Steam stale libraries: `"
                    + ", ".join(item.steam_diagnostics.stale_library_paths)
                    + "`"
                )
            if item.steam_diagnostics.compatdata_paths:
                lines.append(
                    "- Steam compatdata paths: `"
                    + ", ".join(item.steam_diagnostics.compatdata_paths)
                    + "`"
                )
        if item.evidence:
            lines.append(f"- Evidence: `{', '.join(item.evidence)}`")
        if item.risk_flags:
            lines.append(f"- Risks: `{', '.join(item.risk_flags)}`")
        if item.notes:
            lines.append("- Notes:")
            for note in item.notes:
                lines.append(f"  - {note}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_plan_artifacts(plan: DryRunPlan) -> tuple[Path, Path]:
    output_dir = Path(plan.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    plan_json = output_dir / "migration-plan.json"
    plan_md = output_dir / "migration-plan.md"
    plan_json.write_text(json.dumps(_plan_to_dict(plan), indent=2), encoding="utf-8")
    plan_md.write_text(render_plan_markdown(plan), encoding="utf-8")
    return plan_json, plan_md


def _selected_items(plan: DryRunPlan, selected_definition_ids: list[str] | None) -> list[PlannedItem]:
    if selected_definition_ids:
        selected = set(selected_definition_ids)
        return [item for item in plan.items if item.definition_id in selected]
    return [item for item in plan.items if item.default_selected]


def apply_plan(
    plan: DryRunPlan,
    selected_definition_ids: list[str] | None = None,
    progress_callback=None,
) -> ApplyReport:
    output_dir = Path(plan.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    report_items: list[AppliedItemReport] = []
    warnings: list[str] = []
    selected_items = _selected_items(plan, selected_definition_ids)
    stop_reason: str | None = None
    total_files = sum(item.file_count for item in selected_items)
    processed_files = 0

    for item in selected_items:
        if stop_reason is not None:
            report_items.append(
                AppliedItemReport(
                    definition_id=item.definition_id,
                    name=item.name,
                    status="skipped_after_failure",
                    target_path=item.target_path,
                    copied_files=0,
                    copied_bytes=0,
                    backup_files=0,
                    backup_bytes=0,
                    warnings=[f"apply stopped after a previous failure: {stop_reason}"],
                )
            )
            continue

        if item.apply_mode == "manual_review":
            report_items.append(
                AppliedItemReport(
                    definition_id=item.definition_id,
                    name=item.name,
                    status="skipped_manual_review",
                    target_path=item.target_path,
                    copied_files=0,
                    copied_bytes=0,
                    backup_files=0,
                    backup_bytes=0,
                    warnings=["manual review item was not applied"],
                )
            )
            continue

        if not item.target_path:
            report_items.append(
                AppliedItemReport(
                    definition_id=item.definition_id,
                    name=item.name,
                    status="skipped_unresolved_target",
                    target_path=None,
                    copied_files=0,
                    copied_bytes=0,
                    backup_files=0,
                    backup_bytes=0,
                    warnings=["no resolved target path"],
                )
            )
            continue

        runtime_unsafe_targets: list[str] = []
        for action in item.file_actions:
            unsafe_reason = _unsafe_target_reason(Path(action.target_path))
            if unsafe_reason:
                runtime_unsafe_targets.append(f"{action.target_path} ({unsafe_reason})")
        if runtime_unsafe_targets:
            preview = "; ".join(runtime_unsafe_targets[:3])
            warnings.append(f"{item.definition_id}: apply skipped because of unsafe target paths: {preview}")
            report_items.append(
                AppliedItemReport(
                    definition_id=item.definition_id,
                    name=item.name,
                    status="skipped_unsafe_target",
                    target_path=item.target_path,
                    copied_files=0,
                    copied_bytes=0,
                    backup_files=0,
                    backup_bytes=0,
                    warnings=[f"unsafe target paths detected: {preview}"],
                )
            )
            continue

        copied_files = 0
        copied_bytes = 0
        backup_files = 0
        backup_bytes = 0
        item_warnings: list[str] = []
        backup_root = Path(item.backup_root) if item.backup_root else output_dir / "backups" / item.definition_id
        apply_error: str | None = None

        for action in item.file_actions:
            source = Path(action.source_path)
            target = Path(action.target_path)
            if progress_callback is not None:
                progress_callback(
                    f"[{processed_files + 1}/{total_files}] {item.name}: {action.relative_path}"
                )
            try:
                if not source.exists():
                    raise FileNotFoundError(f"source file disappeared before apply: {source}")
                source_size = source.stat().st_size
                if source_size != action.size:
                    raise OSError(
                        f"source file size changed since planning: expected {action.size} bytes, found {source_size} bytes"
                    )
                target.parent.mkdir(parents=True, exist_ok=True)

                if target.exists():
                    backup_target = backup_root / action.relative_path
                    backup_target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, backup_target)
                    backup_files += 1
                    backup_bytes += target.stat().st_size

                shutil.copy2(source, target)
                if not target.exists():
                    raise OSError(f"target copy did not materialize for {target}")
                target_size = target.stat().st_size
                if target_size != source_size:
                    raise OSError(
                        f"copied file size mismatch for {target}: expected {source_size} bytes, found {target_size} bytes"
                    )
                copied_files += 1
                copied_bytes += action.size
                processed_files += 1
            except Exception as error:
                apply_error = f"{target}: {error}"
                item_warnings.append(f"apply failed for {target}: {error}")
                break

        if apply_error is not None:
            warnings.append(f"{item.definition_id}: apply halted after error: {apply_error}")
            stop_reason = apply_error
            report_items.append(
                AppliedItemReport(
                    definition_id=item.definition_id,
                    name=item.name,
                    status="partial_failure" if copied_files or backup_files else "failed",
                    target_path=item.target_path,
                    copied_files=copied_files,
                    copied_bytes=copied_bytes,
                    backup_files=backup_files,
                    backup_bytes=backup_bytes,
                    warnings=item_warnings,
                )
            )
            continue

        report_items.append(
            AppliedItemReport(
                definition_id=item.definition_id,
                name=item.name,
                status="applied" if item.apply_mode != "stage_only" else "staged",
                target_path=item.target_path,
                copied_files=copied_files,
                copied_bytes=copied_bytes,
                backup_files=backup_files,
                backup_bytes=backup_bytes,
                warnings=item_warnings,
            )
        )

    return ApplyReport(
        source_root=plan.source_root,
        output_dir=plan.output_dir,
        created_at=timestamp_now(),
        selected_definition_ids=[item.definition_id for item in _selected_items(plan, selected_definition_ids)],
        items=report_items,
        warnings=warnings,
    )


def _apply_report_to_dict(report: ApplyReport) -> dict:
    return {
        "source_root": report.source_root,
        "output_dir": report.output_dir,
        "created_at": report.created_at,
        "selected_definition_ids": list(report.selected_definition_ids),
        "summary": report.summary,
        "warnings": list(report.warnings),
        "items": [asdict(item) for item in report.items],
    }


def render_apply_markdown(report: ApplyReport) -> str:
    summary = report.summary
    lines = [
        "# Migration Report",
        "",
        f"- Created: `{report.created_at}`",
        f"- Source: `{report.source_root}`",
        f"- Output dir: `{report.output_dir}`",
        f"- Copied files: `{summary['copied_files']}`",
        f"- Copied bytes: `{format_bytes(summary['copied_bytes'])}`",
        f"- Backup files: `{summary['backup_files']}`",
        f"- Backup bytes: `{format_bytes(summary['backup_bytes'])}`",
        "",
    ]
    if report.warnings:
        lines.extend(["## Warnings", ""])
        for warning in report.warnings:
            lines.append(f"- {warning}")
        lines.append("")
    lines.extend(["## Items", ""])
    for item in report.items:
        lines.append(f"### {item.name}")
        lines.append("")
        lines.append(f"- Definition: `{item.definition_id}`")
        lines.append(f"- Status: `{item.status}`")
        lines.append(f"- Target: `{item.target_path or 'unresolved'}`")
        lines.append(f"- Copied files: `{item.copied_files}`")
        lines.append(f"- Copied bytes: `{format_bytes(item.copied_bytes)}`")
        lines.append(f"- Backup files: `{item.backup_files}`")
        lines.append(f"- Backup bytes: `{format_bytes(item.backup_bytes)}`")
        if item.warnings:
            lines.append("- Warnings:")
            for warning in item.warnings:
                lines.append(f"  - {warning}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_apply_artifacts(report: ApplyReport) -> tuple[Path, Path]:
    output_dir = Path(report.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    report_json = output_dir / "migration-report.json"
    report_md = output_dir / "migration-report.md"
    report_json.write_text(json.dumps(_apply_report_to_dict(report), indent=2), encoding="utf-8")
    report_md.write_text(render_apply_markdown(report), encoding="utf-8")
    return report_json, report_md
