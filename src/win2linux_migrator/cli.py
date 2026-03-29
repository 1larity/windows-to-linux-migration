from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .definitions import load_definitions
from .host import detect_host_facts, diagnose_steam_app, normalize_steam_library_path
from .planner import (
    apply_plan,
    build_dry_run_plan,
    default_output_dir,
    render_apply_markdown,
    render_plan_markdown,
    write_apply_artifacts,
    write_plan_artifacts,
)
from .scanner import format_bytes, scan_rules, summarize_results, to_serializable
from .steam_cloud_audit import (
    audit_owned_games,
    audits_to_jsonable,
    fetch_owned_games,
    load_owned_games_json,
    render_owned_game_audits,
    summarize_owned_game_audits,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="win2linux-migrator",
        description="Scan a Windows profile and suggest Linux migration targets.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan_parser = subparsers.add_parser("scan", help="Scan a Windows profile")
    _add_common_paths(scan_parser)
    scan_parser.add_argument("--json", action="store_true", help="Emit JSON output")

    plan_parser = subparsers.add_parser("plan", help="Generate a dry-run migration plan")
    _add_common_paths(plan_parser)
    plan_parser.add_argument("--output-dir", default=None, help="Directory for plan artifacts")
    plan_parser.add_argument(
        "--extra-steam-library",
        action="append",
        default=[],
        help="Additional Steam library root to consider when resolving game saves",
    )
    plan_parser.add_argument("--json", action="store_true", help="Emit JSON summary to stdout")

    apply_parser = subparsers.add_parser("apply", help="Apply selected migration items with backups")
    _add_common_paths(apply_parser)
    apply_parser.add_argument("--output-dir", default=None, help="Directory for plan and report artifacts")
    apply_parser.add_argument(
        "--extra-steam-library",
        action="append",
        default=[],
        help="Additional Steam library root to consider when resolving game saves",
    )
    apply_group = apply_parser.add_mutually_exclusive_group()
    apply_group.add_argument("--all", action="store_true", help="Apply all planned items")
    apply_group.add_argument(
        "--definition",
        action="append",
        default=[],
        help="Apply only the specified definition id; can be passed multiple times",
    )
    apply_parser.add_argument("--json", action="store_true", help="Emit JSON summary to stdout")

    steam_parser = subparsers.add_parser("steam-info", help="Inspect Steam library diagnostics for an app id")
    steam_parser.add_argument("--app-id", required=True, type=int, help="Steam app id to inspect")
    steam_parser.add_argument(
        "--linux-home",
        default=None,
        help="Override the Linux home directory used for Steam host detection",
    )
    steam_parser.add_argument(
        "--extra-steam-library",
        action="append",
        default=[],
        help="Additional Steam library root to inspect",
    )
    steam_parser.add_argument("--json", action="store_true", help="Emit JSON output")

    owned_parser = subparsers.add_parser(
        "owned-cloud-audit",
        help="Classify owned Steam games by Steam Cloud and local save evidence",
    )
    owned_input = owned_parser.add_mutually_exclusive_group(required=True)
    owned_input.add_argument(
        "--owned-games-json",
        default=None,
        help="Path to a saved Steam GetOwnedGames JSON response",
    )
    owned_input.add_argument(
        "--steam-id",
        default=None,
        help="SteamID64 to fetch via GetOwnedGames",
    )
    owned_parser.add_argument(
        "--api-key",
        default=None,
        help="Steam Web API key; falls back to STEAM_WEB_API_KEY when omitted",
    )
    owned_parser.add_argument(
        "--source",
        default=None,
        help="Optional Windows user profile root to compare against matching local save roots",
    )
    owned_parser.add_argument(
        "--linux-home",
        default=None,
        help="Override the Linux home directory used for Steam host detection",
    )
    owned_parser.add_argument(
        "--extra-steam-library",
        action="append",
        default=[],
        help="Additional Steam library root to inspect",
    )
    owned_parser.add_argument("--json", action="store_true", help="Emit JSON output")

    subparsers.add_parser("wizard", help="Launch the PySide6 migration wizard")
    return parser


def _add_common_paths(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", required=True, help="Path to the Windows user profile")
    parser.add_argument(
        "--definitions-dir",
        action="append",
        default=[],
        help="Additional folder containing custom JSON migration definitions",
    )
    parser.add_argument(
        "--linux-home",
        default=None,
        help="Override the Linux home directory used for target resolution",
    )


def _resolve_context(args) -> tuple[Path, list, Path]:
    source = Path(args.source).expanduser().resolve()
    if not source.exists():
        raise FileNotFoundError(f"Source path does not exist: {source}")
    definition_dirs = [Path(directory).expanduser().resolve() for directory in args.definitions_dir]
    definitions = load_definitions(definition_dirs)
    linux_home = Path(args.linux_home).expanduser().resolve() if args.linux_home else Path.home().resolve()
    return source, definitions, linux_home


def _resolve_extra_steam_libraries(paths: list[str]) -> list[Path]:
    return [normalize_steam_library_path(Path(path)) for path in paths]


def render_text(results: list, source: Path) -> str:
    summary = summarize_results(results)
    lines = [
        f"Source: {source}",
        (
            f"Matched {summary['items']} migration items, "
            f"{summary['files']} files, {format_bytes(summary['bytes'])}"
        ),
        "",
    ]

    for result in results:
        candidates = ", ".join(candidate.path for candidate in result.linux_targets)
        lines.append(
            f"[{result.kind}] {result.name}: "
            f"{result.file_count} files, {format_bytes(result.total_bytes)}"
        )
        lines.append(f"  Confidence: {result.confidence} | Apply mode: {result.apply_mode}")
        lines.append(f"  Linux targets: {candidates}")
        if result.resolved_target:
            lines.append(
                "  Chosen target: "
                f"{result.resolved_target.path} ({result.resolved_target.reason})"
            )
        for match in result.matches:
            lines.append(f"  Source: {match.source_path}")
        if result.evidence:
            lines.append(f"  Evidence: {', '.join(result.evidence)}")
        if result.risk_flags:
            lines.append(f"  Risks: {', '.join(result.risk_flags)}")
        if result.notes:
            lines.append(f"  Notes: {' '.join(result.notes)}")
        lines.append("")
    return "\n".join(lines).rstrip()


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "scan":
        try:
            source, definitions, linux_home = _resolve_context(args)
        except FileNotFoundError as error:
            parser.error(str(error))
        results = scan_rules(source, definitions, linux_home=linux_home)
        if args.json:
            payload = {
                "source": str(source),
                "summary": summarize_results(results),
                "definition_directories": [str(path) for path in args.definitions_dir],
                "items": to_serializable(results),
            }
            print(json.dumps(payload, indent=2))
        else:
            print(render_text(results, source))
        return 0

    if args.command == "plan":
        try:
            source, definitions, linux_home = _resolve_context(args)
        except FileNotFoundError as error:
            parser.error(str(error))
        results = scan_rules(source, definitions, linux_home=linux_home)
        output_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else default_output_dir("plan")
        plan = build_dry_run_plan(
            source,
            linux_home,
            results,
            output_dir,
            extra_steam_library_paths=_resolve_extra_steam_libraries(args.extra_steam_library),
        )
        plan_json, plan_md = write_plan_artifacts(plan)
        if args.json:
            print(
                json.dumps(
                    {
                        "output_dir": str(output_dir),
                        "plan_json": str(plan_json),
                        "plan_md": str(plan_md),
                        "summary": plan.summary,
                    },
                    indent=2,
                )
            )
        else:
            print(render_plan_markdown(plan))
            print(f"Artifacts: {plan_json} | {plan_md}")
        return 0

    if args.command == "apply":
        try:
            source, definitions, linux_home = _resolve_context(args)
        except FileNotFoundError as error:
            parser.error(str(error))
        results = scan_rules(source, definitions, linux_home=linux_home)
        output_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else default_output_dir("apply")
        plan = build_dry_run_plan(
            source,
            linux_home,
            results,
            output_dir,
            extra_steam_library_paths=_resolve_extra_steam_libraries(args.extra_steam_library),
        )
        write_plan_artifacts(plan)
        if args.all:
            selected_ids = [item.definition_id for item in plan.items]
        elif args.definition:
            selected_ids = list(args.definition)
        else:
            selected_ids = None
        report = apply_plan(plan, selected_ids)
        report_json, report_md = write_apply_artifacts(report)
        if args.json:
            print(
                json.dumps(
                    {
                        "output_dir": str(output_dir),
                        "report_json": str(report_json),
                        "report_md": str(report_md),
                        "summary": report.summary,
                    },
                    indent=2,
                )
            )
        else:
            print(render_apply_markdown(report))
            print(f"Artifacts: {report_json} | {report_md}")
        return 0

    if args.command == "wizard":
        from .wizard import launch_wizard

        return launch_wizard()

    if args.command == "owned-cloud-audit":
        linux_home = Path(args.linux_home).expanduser().resolve() if args.linux_home else Path.home().resolve()
        windows_source_root = (
            Path(args.source).expanduser().resolve() if args.source else None
        )
        if windows_source_root and not windows_source_root.exists():
            parser.error(f"Source path does not exist: {windows_source_root}")

        if args.owned_games_json:
            owned_games = load_owned_games_json(Path(args.owned_games_json).expanduser().resolve())
            ownership_source = str(Path(args.owned_games_json).expanduser().resolve())
        else:
            api_key = args.api_key or os.environ.get("STEAM_WEB_API_KEY")
            if not api_key:
                parser.error("Provide --api-key or set STEAM_WEB_API_KEY when using --steam-id")
            owned_games = fetch_owned_games(api_key, args.steam_id)
            ownership_source = "steam_web_api"

        audits = audit_owned_games(
            owned_games,
            linux_home=linux_home,
            extra_steam_library_paths=_resolve_extra_steam_libraries(args.extra_steam_library),
            windows_source_root=windows_source_root,
        )
        summary = summarize_owned_game_audits(audits)

        if args.json:
            print(
                json.dumps(
                    {
                        "ownership_source": ownership_source,
                        "linux_home": str(linux_home),
                        "windows_source_root": str(windows_source_root) if windows_source_root else None,
                        "extra_steam_library_paths": [
                            str(path) for path in _resolve_extra_steam_libraries(args.extra_steam_library)
                        ],
                        "summary": summary,
                        "items": audits_to_jsonable(audits),
                    },
                    indent=2,
                )
            )
        else:
            print(render_owned_game_audits(audits))
        return 0

    if args.command == "steam-info":
        linux_home = Path(args.linux_home).expanduser().resolve() if args.linux_home else Path.home().resolve()
        host_facts = detect_host_facts(
            linux_home,
            extra_steam_library_paths=_resolve_extra_steam_libraries(args.extra_steam_library),
        )
        diagnostics = diagnose_steam_app(host_facts, args.app_id)
        if args.json:
            print(
                json.dumps(
                    {
                        "app_id": diagnostics.app_id,
                        "steam_roots": [str(path) for path in host_facts.steam_roots],
                        "extra_steam_library_paths": [str(path) for path in _resolve_extra_steam_libraries(args.extra_steam_library)],
                        "searched_library_paths": list(diagnostics.searched_library_paths),
                        "stale_library_paths": list(diagnostics.stale_library_paths),
                        "manifest_paths": list(diagnostics.manifest_paths),
                        "compatdata_paths": list(diagnostics.compatdata_paths),
                        "installed": diagnostics.installed,
                    },
                    indent=2,
                )
            )
        else:
            lines = [
                f"App id: {diagnostics.app_id}",
                f"Steam roots: {', '.join(str(path) for path in host_facts.steam_roots) or 'none'}",
                "Extra libraries: "
                + (
                    ", ".join(str(path) for path in _resolve_extra_steam_libraries(args.extra_steam_library))
                    or "none"
                ),
                f"Searched libraries: {', '.join(diagnostics.searched_library_paths) or 'none'}",
                f"Stale libraries: {', '.join(diagnostics.stale_library_paths) or 'none'}",
                f"Manifest paths: {', '.join(diagnostics.manifest_paths) or 'none'}",
                f"Compatdata paths: {', '.join(diagnostics.compatdata_paths) or 'none'}",
                f"Installed: {diagnostics.installed}",
            ]
            print("\n".join(lines))
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
