import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from win2linux_migrator.models import (
    DefinitionScanResult,
    DryRunPlan,
    LinuxTarget,
    PlannedFileAction,
    PlannedItem,
    PlannedSteamDiagnostics,
    ResolvedTarget,
)
from win2linux_migrator.rules import ALL_RULES
from win2linux_migrator.planner import apply_plan, build_dry_run_plan, write_plan_artifacts
from win2linux_migrator.scanner import scan_rules
from win2linux_migrator.wizard import (
    ConfirmApplyPage,
    ResultPage,
    ReviewPage,
    WizardSession,
    format_item_detail,
    format_steam_diagnostics,
    summarize_selection,
    validate_steam_credentials,
)
from win2linux_migrator.steam_cloud_audit import OwnedGamesSnapshot, OwnedSteamGame
from win2linux_migrator.steam_cloud_audit import OwnedGameAudit, SaveRootEvidence
from win2linux_migrator.ui_state import load_ui_state


def write_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class PlannerTests(unittest.TestCase):
    def test_build_plan_detects_conflicts_and_writes_artifacts(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            source_root = temp_root / "source"
            linux_home = temp_root / "linux-home"
            output_dir = temp_root / "artifacts"

            write_file(source_root / "AppData/Roaming/vlc/vlcrc", "new-config")
            write_file(linux_home / ".config/vlc/vlcrc", "old-config")

            definitions = [rule for rule in ALL_RULES if rule.id == "vlc"]
            results = scan_rules(source_root, definitions, linux_home=linux_home)
            plan = build_dry_run_plan(source_root, linux_home, results, output_dir)

            self.assertEqual(len(plan.items), 1)
            self.assertEqual(plan.items[0].conflict_count, 1)
            self.assertTrue(plan.items[0].default_selected)

            plan_json, plan_md = write_plan_artifacts(plan)
            self.assertTrue(plan_json.exists())
            self.assertTrue(plan_md.exists())

    def test_apply_plan_backs_up_conflicts_and_copies_files(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            source_root = temp_root / "source"
            linux_home = temp_root / "linux-home"
            output_dir = temp_root / "artifacts"

            write_file(source_root / "AppData/Roaming/vlc/vlcrc", "new-config")
            write_file(linux_home / ".config/vlc/vlcrc", "old-config")

            definitions = [rule for rule in ALL_RULES if rule.id == "vlc"]
            results = scan_rules(source_root, definitions, linux_home=linux_home)
            plan = build_dry_run_plan(source_root, linux_home, results, output_dir)
            report = apply_plan(plan, ["vlc"])

            target_file = linux_home / ".config/vlc/vlcrc"
            backup_file = Path(plan.items[0].backup_root) / "vlcrc"

            self.assertEqual(target_file.read_text(encoding="utf-8"), "new-config")
            self.assertEqual(backup_file.read_text(encoding="utf-8"), "old-config")
            self.assertEqual(report.summary["copied_files"], 1)
            self.assertEqual(report.summary["backup_files"], 1)

    def test_apply_plan_emits_progress_messages(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            source_root = temp_root / "source"
            linux_home = temp_root / "linux-home"
            output_dir = temp_root / "artifacts"
            messages: list[str] = []

            write_file(source_root / "AppData/Roaming/vlc/vlcrc", "new-config")

            definitions = [rule for rule in ALL_RULES if rule.id == "vlc"]
            results = scan_rules(source_root, definitions, linux_home=linux_home)
            plan = build_dry_run_plan(source_root, linux_home, results, output_dir)
            report = apply_plan(plan, ["vlc"], progress_callback=messages.append)

            self.assertEqual(report.summary["copied_files"], 1)
            self.assertEqual(len(messages), 1)
            self.assertIn("[1/1] VLC: vlcrc", messages[0])

    def test_build_plan_blocks_symlink_targets_for_manual_review(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            source_root = temp_root / "source"
            linux_home = temp_root / "linux-home"
            output_dir = temp_root / "artifacts"
            real_target = temp_root / "elsewhere/vlcrc"
            symlink_target = linux_home / ".config/vlc/vlcrc"

            write_file(source_root / "AppData/Roaming/vlc/vlcrc", "new-config")
            write_file(real_target, "old-config")
            symlink_target.parent.mkdir(parents=True, exist_ok=True)
            symlink_target.symlink_to(real_target)

            definitions = [rule for rule in ALL_RULES if rule.id == "vlc"]
            results = scan_rules(source_root, definitions, linux_home=linux_home)
            plan = build_dry_run_plan(source_root, linux_home, results, output_dir)

            self.assertEqual(plan.items[0].apply_mode, "manual_review")
            self.assertIn("unsafe_target_path", plan.items[0].risk_flags)
            self.assertTrue(any("Unsafe target paths were detected" in note for note in plan.items[0].notes))

    def test_apply_plan_skips_runtime_unsafe_symlink_targets(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            output_dir = temp_root / "artifacts"
            source_file = temp_root / "source/vlcrc"
            real_target = temp_root / "elsewhere/vlcrc"
            symlink_target = temp_root / "linux-home/.config/vlc/vlcrc"

            write_file(source_file, "new-config")
            write_file(real_target, "old-config")
            symlink_target.parent.mkdir(parents=True, exist_ok=True)
            symlink_target.symlink_to(real_target)

            plan = DryRunPlan(
                source_root=str(temp_root / "source"),
                linux_home=str(temp_root / "linux-home"),
                output_dir=str(output_dir),
                created_at="2026-03-29T00:00:00+00:00",
                items=[
                    PlannedItem(
                        definition_id="vlc",
                        name="VLC",
                        kind="app_config",
                        confidence="high",
                        apply_mode="merge",
                        target_path=str(temp_root / "linux-home/.config/vlc"),
                        target_reason="existing_target_path",
                        default_selected=True,
                        file_actions=[
                            PlannedFileAction(
                                source_path=str(source_file),
                                relative_path="vlcrc",
                                target_path=str(symlink_target),
                                size=len("new-config"),
                                conflict=True,
                            )
                        ],
                        evidence=[],
                        risk_flags=[],
                        notes=[],
                        backup_root=str(output_dir / "backups/vlc"),
                        steam_diagnostics=None,
                    )
                ],
                warnings=[],
            )

            report = apply_plan(plan, ["vlc"])

            self.assertEqual(report.items[0].status, "skipped_unsafe_target")
            self.assertIn("unsafe target paths detected", report.items[0].warnings[0])
            self.assertEqual(real_target.read_text(encoding="utf-8"), "old-config")

    def test_apply_plan_reports_partial_failure_and_stops_remaining_items(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            output_dir = temp_root / "artifacts"
            source_one = temp_root / "source/one.txt"
            source_two = temp_root / "source/two.txt"
            source_three = temp_root / "source/three.txt"
            target_root = temp_root / "linux-home/.config/example"

            write_file(source_one, "one")
            write_file(source_two, "two")
            write_file(source_three, "three")

            plan = DryRunPlan(
                source_root=str(temp_root / "source"),
                linux_home=str(temp_root / "linux-home"),
                output_dir=str(output_dir),
                created_at="2026-03-29T00:00:00+00:00",
                items=[
                    PlannedItem(
                        definition_id="first",
                        name="First",
                        kind="app_config",
                        confidence="high",
                        apply_mode="merge",
                        target_path=str(target_root),
                        target_reason="existing_target_path",
                        default_selected=True,
                        file_actions=[
                            PlannedFileAction(
                                source_path=str(source_one),
                                relative_path="one.txt",
                                target_path=str(target_root / "one.txt"),
                                size=3,
                                conflict=False,
                            ),
                            PlannedFileAction(
                                source_path=str(source_two),
                                relative_path="two.txt",
                                target_path=str(target_root / "two.txt"),
                                size=3,
                                conflict=False,
                            ),
                        ],
                        evidence=[],
                        risk_flags=[],
                        notes=[],
                        backup_root=str(output_dir / "backups/first"),
                        steam_diagnostics=None,
                    ),
                    PlannedItem(
                        definition_id="second",
                        name="Second",
                        kind="app_config",
                        confidence="high",
                        apply_mode="merge",
                        target_path=str(target_root),
                        target_reason="existing_target_path",
                        default_selected=True,
                        file_actions=[
                            PlannedFileAction(
                                source_path=str(source_three),
                                relative_path="three.txt",
                                target_path=str(target_root / "three.txt"),
                                size=5,
                                conflict=False,
                            ),
                        ],
                        evidence=[],
                        risk_flags=[],
                        notes=[],
                        backup_root=str(output_dir / "backups/second"),
                        steam_diagnostics=None,
                    ),
                ],
                warnings=[],
            )

            real_copy2 = __import__("shutil").copy2
            copy_call_count = {"count": 0}

            def flaky_copy2(src, dst, *args, **kwargs):
                copy_call_count["count"] += 1
                if copy_call_count["count"] == 2:
                    raise OSError("disk full")
                return real_copy2(src, dst, *args, **kwargs)

            with patch("win2linux_migrator.planner.shutil.copy2", side_effect=flaky_copy2):
                report = apply_plan(plan, ["first", "second"])

            self.assertEqual(report.items[0].status, "partial_failure")
            self.assertEqual(report.items[0].copied_files, 1)
            self.assertEqual(report.items[1].status, "skipped_after_failure")
            self.assertTrue((target_root / "one.txt").exists())
            self.assertFalse((target_root / "three.txt").exists())
            self.assertTrue(report.warnings)

    def test_apply_plan_detects_copy_size_mismatch(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            output_dir = temp_root / "artifacts"
            source_file = temp_root / "source/file.txt"
            target_file = temp_root / "linux-home/.config/example/file.txt"

            write_file(source_file, "abcdef")
            plan = DryRunPlan(
                source_root=str(temp_root / "source"),
                linux_home=str(temp_root / "linux-home"),
                output_dir=str(output_dir),
                created_at="2026-03-29T00:00:00+00:00",
                items=[
                    PlannedItem(
                        definition_id="example",
                        name="Example",
                        kind="app_config",
                        confidence="high",
                        apply_mode="merge",
                        target_path=str(target_file.parent),
                        target_reason="existing_target_path",
                        default_selected=True,
                        file_actions=[
                            PlannedFileAction(
                                source_path=str(source_file),
                                relative_path="file.txt",
                                target_path=str(target_file),
                                size=6,
                                conflict=False,
                            )
                        ],
                        evidence=[],
                        risk_flags=[],
                        notes=[],
                        backup_root=str(output_dir / "backups/example"),
                        steam_diagnostics=None,
                    )
                ],
                warnings=[],
            )

            def truncated_copy(src, dst, *args, **kwargs):
                Path(dst).parent.mkdir(parents=True, exist_ok=True)
                Path(dst).write_text("abc", encoding="utf-8")
                return str(dst)

            with patch("win2linux_migrator.planner.shutil.copy2", side_effect=truncated_copy):
                report = apply_plan(plan, ["example"])

            self.assertEqual(report.items[0].status, "failed")
            self.assertIn("copied file size mismatch", report.items[0].warnings[0])

    def test_stage_only_items_are_not_selected_by_default(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            source_root = temp_root / "source"
            linux_home = temp_root / "linux-home"
            output_dir = temp_root / "artifacts"

            write_file(
                source_root
                / "AppData/LocalLow/Colossal Order/Cities Skylines II/Saves/76561197970962786/City.cok",
                "city-save",
            )
            write_file(
                source_root
                / "AppData/LocalLow/Colossal Order/Cities Skylines II/Settings.coc",
                "settings",
            )

            definitions = [rule for rule in ALL_RULES if rule.id == "cities_skylines_ii"]
            results = scan_rules(source_root, definitions, linux_home=linux_home)
            plan = build_dry_run_plan(source_root, linux_home, results, output_dir)

            self.assertEqual(plan.items[0].apply_mode, "stage_only")
            self.assertFalse(plan.items[0].default_selected)

    def test_cities_handler_uses_existing_compatdata_target(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            source_root = temp_root / "source"
            linux_home = temp_root / "linux-home"
            output_dir = temp_root / "artifacts"
            steam_root = linux_home / "snap/steam/common/.local/share/Steam"
            compatdata = (
                steam_root
                / "steamapps/compatdata/949230/pfx/drive_c/users/steamuser/AppData/LocalLow/Colossal Order/Cities Skylines II"
            )

            write_file(
                source_root
                / "AppData/LocalLow/Colossal Order/Cities Skylines II/Saves/76561197970962786/City.cok",
                "city-save",
            )
            write_file(
                source_root
                / "AppData/LocalLow/Colossal Order/Cities Skylines II/Settings.coc",
                "settings",
            )
            compatdata.mkdir(parents=True, exist_ok=True)

            definitions = [rule for rule in ALL_RULES if rule.id == "cities_skylines_ii"]
            results = scan_rules(source_root, definitions, linux_home=linux_home)
            plan = build_dry_run_plan(source_root, linux_home, results, output_dir)

            self.assertEqual(plan.items[0].target_reason, "steam_compatdata_existing")
            self.assertEqual(plan.items[0].apply_mode, "merge")
            self.assertIn("compatdata", plan.items[0].target_path)
            self.assertIsNotNone(plan.items[0].steam_diagnostics)
            self.assertTrue(plan.items[0].steam_diagnostics.installed)

    def test_cities_handler_uses_manifest_target_when_installed(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            source_root = temp_root / "source"
            linux_home = temp_root / "linux-home"
            output_dir = temp_root / "artifacts"
            steam_root = linux_home / "snap/steam/common/.local/share/Steam"
            steamapps = steam_root / "steamapps"

            write_file(
                source_root
                / "AppData/LocalLow/Colossal Order/Cities Skylines II/Saves/76561197970962786/City.cok",
                "city-save",
            )
            write_file(
                steamapps / "appmanifest_949230.acf",
                "\"AppState\"\n{\n\t\"appid\"\t\t\"949230\"\n}\n",
            )

            definitions = [rule for rule in ALL_RULES if rule.id == "cities_skylines_ii"]
            results = scan_rules(source_root, definitions, linux_home=linux_home)
            plan = build_dry_run_plan(source_root, linux_home, results, output_dir)

            self.assertEqual(plan.items[0].target_reason, "preferred_variant_fallback")
            self.assertEqual(plan.items[0].apply_mode, "stage_only")
            self.assertIn("staging", plan.items[0].target_path)
            self.assertIsNotNone(plan.items[0].steam_diagnostics)
            self.assertTrue(plan.items[0].steam_diagnostics.installed)
            self.assertTrue(any("no Proton compatdata root was verified yet" in note for note in plan.items[0].notes))

    def test_cities_handler_uses_extra_steam_library_override(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            source_root = temp_root / "source"
            linux_home = temp_root / "linux-home"
            output_dir = temp_root / "artifacts"
            extra_library = temp_root / "mounted/SteamLibrary"

            write_file(
                source_root
                / "AppData/LocalLow/Colossal Order/Cities Skylines II/Saves/76561197970962786/City.cok",
                "city-save",
            )
            write_file(
                extra_library / "steamapps/appmanifest_949230.acf",
                "\"AppState\"\n{\n\t\"appid\"\t\t\"949230\"\n}\n",
            )

            definitions = [rule for rule in ALL_RULES if rule.id == "cities_skylines_ii"]
            results = scan_rules(source_root, definitions, linux_home=linux_home)
            plan = build_dry_run_plan(
                source_root,
                linux_home,
                results,
                output_dir,
                extra_steam_library_paths=[extra_library],
            )

            self.assertEqual(plan.items[0].target_reason, "preferred_variant_fallback")
            self.assertEqual(plan.items[0].apply_mode, "stage_only")
            self.assertIn(str(extra_library), plan.items[0].steam_diagnostics.searched_library_paths)

    def test_dyson_handler_uses_existing_compatdata_target(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            source_root = temp_root / "source"
            linux_home = temp_root / "linux-home"
            output_dir = temp_root / "artifacts"
            steam_root = linux_home / "snap/steam/common/.local/share/Steam"
            compatdata = (
                steam_root
                / "steamapps/compatdata/1366540/pfx/drive_c/users/steamuser/Documents/Dyson Sphere Program"
            )

            write_file(
                source_root / "Documents/Dyson Sphere Program/Save/slot-1.dsv",
                "save-data",
            )
            write_file(source_root / "Documents/Dyson Sphere Program/options.xml", "<options />")
            compatdata.mkdir(parents=True, exist_ok=True)

            definitions = [rule for rule in ALL_RULES if rule.id == "dyson_sphere_program"]
            results = scan_rules(source_root, definitions, linux_home=linux_home)
            plan = build_dry_run_plan(source_root, linux_home, results, output_dir)

            self.assertEqual(plan.items[0].target_reason, "steam_compatdata_existing")
            self.assertEqual(plan.items[0].apply_mode, "merge")
            self.assertIn("Documents/Dyson Sphere Program", plan.items[0].target_path)
            self.assertIsNotNone(plan.items[0].steam_diagnostics)
            self.assertTrue(plan.items[0].steam_diagnostics.installed)

    def test_dyson_handler_uses_manifest_target_when_installed(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            source_root = temp_root / "source"
            linux_home = temp_root / "linux-home"
            output_dir = temp_root / "artifacts"
            steam_root = linux_home / "snap/steam/common/.local/share/Steam"
            steamapps = steam_root / "steamapps"

            write_file(
                source_root / "Documents/Dyson Sphere Program/Save/slot-1.dsv",
                "save-data",
            )
            write_file(
                steamapps / "appmanifest_1366540.acf",
                "\"AppState\"\n{\n\t\"appid\"\t\t\"1366540\"\n}\n",
            )

            definitions = [rule for rule in ALL_RULES if rule.id == "dyson_sphere_program"]
            results = scan_rules(source_root, definitions, linux_home=linux_home)
            plan = build_dry_run_plan(source_root, linux_home, results, output_dir)

            self.assertEqual(plan.items[0].target_reason, "preferred_variant_fallback")
            self.assertEqual(plan.items[0].apply_mode, "stage_only")
            self.assertIn("staging", plan.items[0].target_path)
            self.assertIsNotNone(plan.items[0].steam_diagnostics)
            self.assertTrue(plan.items[0].steam_diagnostics.installed)
            self.assertTrue(any("no Proton compatdata root was verified yet" in note for note in plan.items[0].notes))


class WizardSmokeTests(unittest.TestCase):
    def test_validate_steam_credentials_accepts_steamid64_and_hex_key(self) -> None:
        self.assertIsNone(
            validate_steam_credentials("76561198000000000", "0123456789ABCDEF0123456789ABCDEF")
        )

    def test_validate_steam_credentials_flags_api_key_in_steamid_field(self) -> None:
        message = validate_steam_credentials(
            "0123456789ABCDEF0123456789ABCDEF",
            "FEDCBA9876543210FEDCBA9876543210",
        )
        self.assertIsNotNone(message)
        self.assertIn("looks like a Steam Web API key", message)
        self.assertIn("17-digit number", message)

    def test_validate_steam_credentials_flags_swapped_values(self) -> None:
        message = validate_steam_credentials(
            "0123456789ABCDEF0123456789ABCDEF",
            "76561198000000000",
        )
        self.assertIsNotNone(message)
        self.assertIn("appear to be swapped", message)

    def test_selection_summary_and_detail_helpers(self) -> None:
        item = PlannedItem(
            definition_id="vlc",
            name="VLC",
            kind="app_config",
            confidence="high",
            apply_mode="merge",
            target_path="/tmp/linux-home/.config/vlc",
            target_reason="existing_target_path",
            default_selected=True,
            file_actions=[
                PlannedFileAction(
                    source_path="/tmp/source/vlcrc",
                    relative_path="vlcrc",
                    target_path="/tmp/linux-home/.config/vlc/vlcrc",
                    size=10,
                    conflict=True,
                )
            ],
            evidence=["host_existing_target"],
            risk_flags=["existing_conflict"],
            notes=["Preserve user settings."],
            backup_root="/tmp/out/backups/vlc",
            steam_diagnostics=None,
        )
        plan = DryRunPlan(
            source_root="/tmp/source",
            linux_home="/tmp/linux-home",
            output_dir="/tmp/out",
            created_at="2026-03-24T00:00:00+00:00",
            items=[item],
            warnings=[],
        )

        summary = summarize_selection(plan, ["vlc"])
        detail = format_item_detail(item)

        self.assertIn("Selected: 1 items", summary)
        self.assertIn("1 conflicts", summary)
        self.assertIn("Definition: vlc", detail)
        self.assertIn("[CONFLICT] vlcrc", detail)

    def test_format_steam_diagnostics_helper(self) -> None:
        item = PlannedItem(
            definition_id="cities_skylines_ii",
            name="Cities: Skylines II",
            kind="game_save",
            confidence="medium",
            apply_mode="stage_only",
            target_path="/tmp/staging/cities",
            target_reason="preferred_variant_fallback",
            default_selected=False,
            file_actions=[],
            evidence=["steam_userdata"],
            risk_flags=["manual_game_mapping"],
            notes=["Needs compatdata verification."],
            backup_root=None,
            steam_diagnostics=PlannedSteamDiagnostics(
                app_id=949230,
                installed=False,
                searched_library_paths=("/games/SteamLibrary", "/missing/SteamLibrary"),
                stale_library_paths=("/missing/SteamLibrary",),
            ),
        )

        detail = format_steam_diagnostics(item)

        self.assertIn("Steam app id: 949230", detail)
        self.assertIn("Missing or stale Steam libraries", detail)
        self.assertIn("Mount the library", detail)

    def test_wizard_constructs(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QWizard

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()

        self.assertEqual(wizard.pageIds(), [0, 1, 2, 3])
        self.assertIn("Migration Wizard", wizard.windowTitle())
        wizard.close()

    def test_source_page_enables_next_when_required_fields_are_populated(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QWizard

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        wizard.show()
        app.processEvents()

        page = wizard.page(0)
        page.source_combo.setCurrentText("")
        page.output_combo.setCurrentText("")
        page.linux_home_combo.setCurrentText("")
        app.processEvents()
        self.assertFalse(page.isComplete())
        self.assertFalse(wizard.button(QWizard.NextButton).isEnabled())

        page.source_combo.setCurrentText("/tmp/source")
        page.output_combo.setCurrentText("/tmp/output")
        page.linux_home_combo.setCurrentText("/tmp/linux-home")
        app.processEvents()

        self.assertTrue(page.isComplete())
        self.assertTrue(wizard.button(QWizard.NextButton).isEnabled())
        wizard.close()

    def test_confirm_page_shows_checkable_final_selection_list(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        item = PlannedItem(
            definition_id="vlc",
            name="VLC",
            kind="app_config",
            confidence="high",
            apply_mode="merge",
            target_path="/tmp/linux-home/.config/vlc",
            target_reason="existing_target_path",
            default_selected=True,
            file_actions=[],
            evidence=[],
            risk_flags=[],
            notes=[],
            backup_root="/tmp/out/backups/vlc",
            steam_diagnostics=None,
        )
        session = WizardSession(
            output_dir=Path("/tmp/out"),
            selected_definition_ids=["vlc"],
            plan=DryRunPlan(
                source_root="/tmp/source",
                linux_home="/tmp/linux-home",
                output_dir="/tmp/out",
                created_at="2026-03-24T00:00:00+00:00",
                items=[item],
                warnings=[],
            ),
        )
        page = ConfirmApplyPage(session)
        page.initializePage()
        app.processEvents()

        self.assertEqual(page.selected_items_list.count(), 1)
        self.assertEqual(page.selected_items_list.item(0).checkState().value, 2)
        self.assertIn("Selected: 1 items", page.summary_label.text())

    def test_result_page_starts_apply_in_background(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        item = PlannedItem(
            definition_id="vlc",
            name="VLC",
            kind="app_config",
            confidence="high",
            apply_mode="merge",
            target_path="/tmp/linux-home/.config/vlc",
            target_reason="existing_target_path",
            default_selected=True,
            file_actions=[],
            evidence=[],
            risk_flags=[],
            notes=[],
            backup_root="/tmp/out/backups/vlc",
            steam_diagnostics=None,
        )
        session = WizardSession(
            output_dir=Path("/tmp/out"),
            selected_definition_ids=["vlc"],
            plan=DryRunPlan(
                source_root="/tmp/source",
                linux_home="/tmp/linux-home",
                output_dir="/tmp/out",
                created_at="2026-03-24T00:00:00+00:00",
                items=[item],
                warnings=[],
            ),
        )
        page = ResultPage(session)

        with patch.object(page, "_start_apply_worker") as start_worker_mock, patch(
            "win2linux_migrator.wizard.QTimer.singleShot"
        ) as single_shot_mock:
            page.initializePage()

        self.assertIn("file by file", page.preview.toPlainText())
        self.assertEqual(page.status_label.text(), "Preparing apply...")
        self.assertFalse(page.isComplete())
        single_shot_mock.assert_called_once()
        scheduled_callback = single_shot_mock.call_args.args[1]
        self.assertEqual(scheduled_callback, start_worker_mock)
        start_worker_mock.assert_not_called()

    def test_wizard_close_is_blocked_while_apply_is_running(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        result_page: ResultPage = wizard.page(3)
        result_page._apply_running = True
        close_event = MagicMock()

        with patch("win2linux_migrator.wizard.QMessageBox.information") as info_mock:
            wizard.closeEvent(close_event)

        info_mock.assert_called_once()
        close_event.ignore.assert_called_once()
        result_page._apply_running = False
        wizard.close()

    def test_result_page_progress_follows_latest_line(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        session = WizardSession()
        page = ResultPage(session)
        page.resize(320, 120)
        page.show()
        app.processEvents()

        for index in range(40):
            page._on_apply_progress(f"[{index + 1}/40] Example item: file-{index:02d}")
        app.processEvents()

        scrollbar = page.preview.verticalScrollBar()
        self.assertEqual(scrollbar.value(), scrollbar.maximum())
        self.assertEqual(page.preview.textCursor().position(), len(page.preview.toPlainText()))
        page.close()

    def test_review_page_reuses_cached_scan_when_only_steam_library_changes(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        source_page = wizard.page(0)
        review_page: ReviewPage = wizard.page(1)

        source_page.source_combo.setCurrentText("/tmp/source")
        source_page.output_combo.setCurrentText("/tmp/output")
        source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
        app.processEvents()

        scan_result = DefinitionScanResult(
            definition_id="vlc",
            name="VLC",
            kind="app_config",
            confidence="high",
            apply_mode="merge",
            handler=None,
            steam_app_id=None,
            matches=[],
            linux_targets=[LinuxTarget(variant="native", path=".config/vlc", priority=0)],
            resolved_target=ResolvedTarget(
                variant="native",
                path="/tmp/linux-home/.config/vlc",
                reason="existing_target_path",
            ),
            evidence=[],
            risk_flags=[],
            notes=[],
        )
        plan = DryRunPlan(
            source_root="/tmp/source",
            linux_home="/tmp/linux-home",
            output_dir="/tmp/output",
            created_at="2026-03-24T00:00:00+00:00",
            items=[],
            warnings=[],
        )

        review_page.session.source_root = Path("/tmp/source")
        review_page.session.output_dir = Path("/tmp/output")
        review_page.session.linux_home = Path("/tmp/linux-home")
        review_page.session.definitions_dirs = []
        review_page.session.scan_results = [scan_result]

        with patch("win2linux_migrator.wizard.scan_rules") as scan_rules_mock, patch(
            "win2linux_migrator.wizard.build_dry_run_plan",
            return_value=plan,
        ), patch("win2linux_migrator.wizard.write_plan_artifacts"), patch(
            "win2linux_migrator.wizard.render_plan_markdown",
            return_value="plan",
        ), patch("win2linux_migrator.wizard.detect_windows_steam_libraries", return_value=[]):
            review_page._reload_plan(rescan_profile=False)

        scan_rules_mock.assert_not_called()
        wizard.close()

    def test_review_page_initialize_reuses_existing_plan_when_context_is_unchanged(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        source_page = wizard.page(0)
        review_page: ReviewPage = wizard.page(1)

        source_page.source_combo.setCurrentText("/tmp/source")
        source_page.output_combo.setCurrentText("/tmp/output")
        source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
        app.processEvents()

        plan_item = PlannedItem(
            definition_id="vlc",
            name="VLC",
            kind="app_config",
            confidence="high",
            apply_mode="merge",
            target_path="/tmp/linux-home/.config/vlc",
            target_reason="existing_target_path",
            default_selected=True,
            file_actions=[],
            evidence=[],
            risk_flags=[],
            notes=[],
            backup_root="/tmp/output/backups/vlc",
            steam_diagnostics=None,
        )
        review_page.session.source_root = Path("/tmp/source")
        review_page.session.output_dir = Path("/tmp/output")
        review_page.session.linux_home = Path("/tmp/linux-home")
        review_page.session.definitions_dirs = []
        review_page.session.windows_steam_libraries = ["/mnt/windows/SteamLibrary"]
        review_page.session.extra_steam_library_paths = []
        review_page.session.selected_definition_ids = ["vlc"]
        review_page.session.plan = DryRunPlan(
            source_root="/tmp/source",
            linux_home="/tmp/linux-home",
            output_dir="/tmp/output",
            created_at="2026-03-29T00:00:00+00:00",
            items=[plan_item],
            warnings=[],
        )
        review_page.session.owned_audit_markdown = "Cached audit results"
        review_page.session.owned_audit_label = "Owned Steam Cloud audit (cached)"

        with patch("win2linux_migrator.wizard.QTimer.singleShot") as single_shot, patch(
            "win2linux_migrator.wizard.scan_rules"
        ) as scan_rules_mock, patch("win2linux_migrator.wizard.build_dry_run_plan") as build_plan_mock:
            review_page.initializePage()

        single_shot.assert_not_called()
        scan_rules_mock.assert_not_called()
        build_plan_mock.assert_not_called()
        self.assertTrue(review_page.plan_ready)
        self.assertEqual(review_page.item_list.count(), 1)
        self.assertEqual(review_page.item_list.item(0).checkState().value, 2)
        self.assertIn("Cached audit results", review_page.owned_audit_preview.toPlainText())
        self.assertEqual(review_page.owned_audit_label.text(), "Owned Steam Cloud audit (cached)")
        self.assertEqual(review_page.status_label.text(), "Dry run already loaded.")
        wizard.close()

    def test_review_page_initialize_waits_for_manual_dry_run(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        source_page = wizard.page(0)
        review_page: ReviewPage = wizard.page(1)

        source_page.source_combo.setCurrentText("/tmp/source")
        source_page.output_combo.setCurrentText("/tmp/output")
        source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
        app.processEvents()

        with patch("win2linux_migrator.wizard.QTimer.singleShot") as single_shot, patch(
            "win2linux_migrator.wizard.scan_rules"
        ) as scan_rules_mock:
            review_page.initializePage()

        single_shot.assert_not_called()
        scan_rules_mock.assert_not_called()
        self.assertFalse(review_page.plan_ready)
        self.assertEqual(review_page.refresh_plan_button.text(), "Run Dry Run")
        self.assertIn("Use 'Run Dry Run'", review_page.selection_summary_label.text())
        self.assertEqual(review_page.status_label.text(), "Dry run is waiting for you to start it.")
        wizard.close()

    def test_review_page_refresh_plan_forces_rescan(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        source_page = wizard.page(0)
        review_page: ReviewPage = wizard.page(1)

        source_page.source_combo.setCurrentText("/tmp/source")
        source_page.output_combo.setCurrentText("/tmp/output")
        source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
        app.processEvents()

        with patch.object(review_page, "_reload_plan") as reload_plan_mock:
            review_page._refresh_plan()

        reload_plan_mock.assert_called_once_with(preserve_selected_ids=[], rescan_profile=True)
        wizard.close()

    def test_source_page_persists_steam_settings_and_secure_key(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from tempfile import TemporaryDirectory
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])

        with TemporaryDirectory() as tmpdir:
            fake_home = Path(tmpdir) / "home"
            with patch("win2linux_migrator.ui_state.Path.home", return_value=fake_home), patch(
                "win2linux_migrator.wizard.set_secret"
            ) as set_secret_mock:
                wizard = MigrationWizard()
                source_page = wizard.page(0)

                source_page.source_combo.setCurrentText("/tmp/source")
                source_page.output_combo.setCurrentText("/tmp/output")
                source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
                source_page.show_advanced_checkbox.setChecked(True)
                source_page.steam_id_edit.setText("76561198000000000")
                source_page.steam_api_key_edit.setText("test-key")
                app.processEvents()

                self.assertTrue(source_page.validatePage())
                state = load_ui_state()

                self.assertEqual(state["steam_id"], "76561198000000000")
                self.assertTrue(state["show_advanced"])
                set_secret_mock.assert_called_once_with("steam_web_api_key", "test-key")
                wizard.close()

    def test_source_page_rejects_steamid_that_looks_like_api_key(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        with patch("win2linux_migrator.wizard.get_secret", return_value=""), patch(
            "win2linux_migrator.wizard.QMessageBox.warning"
        ) as warning_mock:
            wizard = MigrationWizard()
            source_page = wizard.page(0)

            source_page.source_combo.setCurrentText("/tmp/source")
            source_page.output_combo.setCurrentText("/tmp/output")
            source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
            source_page.steam_id_edit.setText("0123456789ABCDEF0123456789ABCDEF")
            source_page.steam_api_key_edit.setText("FEDCBA9876543210FEDCBA9876543210")
            app.processEvents()

            self.assertFalse(source_page.validatePage())

        warning_mock.assert_called_once()
        self.assertIn("looks like a Steam Web API key", warning_mock.call_args.args[2])
        wizard.close()

    def test_source_page_shows_when_a_stored_key_exists(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        with patch(
            "win2linux_migrator.wizard.load_ui_state",
            return_value={
                "source": [],
                "output": [],
                "definitions": [],
                "linux_home": [],
                "steam_library": [],
                "steam_id": "76561198000000000",
                "owned_games_cache_path": "",
                "owned_games_last_refreshed_at": "",
                "show_advanced": False,
            },
        ), patch(
            "win2linux_migrator.wizard.get_secret",
            return_value="stored-key",
        ):
            wizard = MigrationWizard()
            source_page = wizard.page(0)
            app.processEvents()

        self.assertEqual(source_page.steam_api_key_edit.text(), "")
        self.assertIn("field stays blank", source_page.steam_api_status.text())
        self.assertIn("SteamID64 is saved", source_page.steam_summary.text())
        self.assertIn("Steam Web API key is saved securely", source_page.steam_summary.text())
        self.assertIn("Stored securely on this system", source_page.steam_api_key_edit.placeholderText())
        wizard.close()

    def test_review_page_uses_cached_owned_steam_data_when_available(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        source_page = wizard.page(0)
        review_page: ReviewPage = wizard.page(1)

        source_page.source_combo.setCurrentText("/tmp/source")
        source_page.output_combo.setCurrentText("/tmp/output")
        source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
        source_page.steam_id_edit.setText("76561198000000000")
        app.processEvents()

        cached_snapshot = OwnedGamesSnapshot(
            games=(OwnedSteamGame(app_id=100, name="Cached Game"),),
            fetched_at="2026-03-29T12:00:00+00:00",
            steam_id="76561198000000000",
            source="steam_web_api",
            path="/tmp/owned-games.json",
        )

        with patch(
            "win2linux_migrator.wizard.load_ui_state",
            return_value={
                "source": [],
                "output": [],
                "definitions": [],
                "linux_home": [],
                "steam_library": [],
                "steam_id": "",
                "owned_games_cache_path": "",
                "owned_games_last_refreshed_at": "",
                "show_advanced": False,
            },
        ), patch(
            "win2linux_migrator.wizard.save_ui_state"
        ), patch("win2linux_migrator.wizard.owned_games_cache_path", return_value=Path("/tmp/owned-games.json")), patch(
            "pathlib.Path.exists",
            return_value=True,
        ), patch(
            "win2linux_migrator.wizard.load_owned_games_snapshot",
            return_value=cached_snapshot,
        ) as load_snapshot_mock, patch(
            "win2linux_migrator.wizard.refresh_owned_games_cache",
        ) as refresh_mock, patch(
            "win2linux_migrator.wizard.audit_owned_games",
            return_value=[],
        ) as audit_mock, patch(
            "win2linux_migrator.wizard.render_owned_game_audits",
            return_value="Owned Steam Cloud Audit\n\nOwned games: 0",
        ), patch(
            "win2linux_migrator.wizard.summarize_owned_game_audits",
            return_value={
                "owned_games": 0,
                "installed_on_linux": 0,
                "cannot_rely_on_steam_cloud": 0,
                "cloud_supported_but_local_state_present": 0,
                "steam_cloud_present_no_local_state_found": 0,
                "unknown_no_local_evidence": 0,
            },
        ):
            review_page._run_owned_audit()

        load_snapshot_mock.assert_called()
        refresh_mock.assert_not_called()
        audit_mock.assert_called_once()
        cached_games = audit_mock.call_args.args[0]
        self.assertEqual(len(cached_games), 1)
        self.assertEqual(cached_games[0].app_id, 100)
        self.assertIn("/tmp/owned-games.json", review_page.owned_audit_preview.toPlainText())
        wizard.close()

    def test_review_page_uses_saved_steam_id_when_field_is_empty(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        source_page = wizard.page(0)
        review_page: ReviewPage = wizard.page(1)

        source_page.source_combo.setCurrentText("/tmp/source")
        source_page.output_combo.setCurrentText("/tmp/output")
        source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
        source_page.steam_id_edit.clear()
        source_page.steam_api_key_edit.setText("test-key")
        app.processEvents()

        refreshed_snapshot = OwnedGamesSnapshot(
            games=(OwnedSteamGame(app_id=200, name="Fresh Game"),),
            fetched_at="2026-03-29T13:00:00+00:00",
            steam_id="76561198000000000",
            source="steam_web_api",
            path="/tmp/owned-games.json",
        )

        with patch(
            "win2linux_migrator.wizard.load_ui_state",
            return_value={
                "source": [],
                "output": [],
                "definitions": [],
                "linux_home": [],
                "steam_library": [],
                "steam_id": "76561198000000000",
                "owned_games_cache_path": "",
                "owned_games_last_refreshed_at": "",
                "show_advanced": False,
            },
        ), patch(
            "win2linux_migrator.wizard.save_ui_state"
        ), patch("win2linux_migrator.wizard.owned_games_cache_path", return_value=Path("/tmp/owned-games.json")), patch(
            "win2linux_migrator.wizard.refresh_owned_games_cache",
            return_value=refreshed_snapshot,
        ) as refresh_mock, patch(
            "win2linux_migrator.wizard.audit_owned_games",
            return_value=[],
        ), patch(
            "win2linux_migrator.wizard.render_owned_game_audits",
            return_value="Owned Steam Cloud Audit\n\nOwned games: 0",
        ), patch(
            "win2linux_migrator.wizard.summarize_owned_game_audits",
            return_value={
                "owned_games": 0,
                "installed_on_linux": 0,
                "cannot_rely_on_steam_cloud": 0,
                "cloud_supported_but_local_state_present": 0,
                "steam_cloud_present_no_local_state_found": 0,
                "unknown_no_local_evidence": 0,
            },
        ):
            review_page._refresh_owned_audit()

        refresh_mock.assert_called_once_with("test-key", "76561198000000000", cache_path=Path("/tmp/owned-games.json"))
        wizard.close()

    def test_review_page_refreshes_owned_steam_cache_when_credentials_are_present(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        source_page = wizard.page(0)
        review_page: ReviewPage = wizard.page(1)

        source_page.source_combo.setCurrentText("/tmp/source")
        source_page.output_combo.setCurrentText("/tmp/output")
        source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
        source_page.steam_id_edit.setText("76561198000000000")
        source_page.steam_api_key_edit.setText("test-key")
        app.processEvents()

        refreshed_snapshot = OwnedGamesSnapshot(
            games=(OwnedSteamGame(app_id=200, name="Fresh Game"),),
            fetched_at="2026-03-29T13:00:00+00:00",
            steam_id="76561198000000000",
            source="steam_web_api",
            path="/tmp/owned-games.json",
        )

        with patch(
            "win2linux_migrator.wizard.load_ui_state",
            return_value={
                "source": [],
                "output": [],
                "definitions": [],
                "linux_home": [],
                "steam_library": [],
                "steam_id": "",
                "owned_games_cache_path": "",
                "owned_games_last_refreshed_at": "",
                "show_advanced": False,
            },
        ), patch(
            "win2linux_migrator.wizard.save_ui_state"
        ), patch("win2linux_migrator.wizard.owned_games_cache_path", return_value=Path("/tmp/owned-games.json")), patch(
            "win2linux_migrator.wizard.refresh_owned_games_cache",
            return_value=refreshed_snapshot,
        ) as refresh_mock, patch(
            "win2linux_migrator.wizard.audit_owned_games",
            return_value=[],
        ) as audit_mock, patch(
            "win2linux_migrator.wizard.render_owned_game_audits",
            return_value="Owned Steam Cloud Audit\n\nOwned games: 0",
        ), patch(
            "win2linux_migrator.wizard.summarize_owned_game_audits",
            return_value={
                "owned_games": 0,
                "installed_on_linux": 0,
                "cannot_rely_on_steam_cloud": 0,
                "cloud_supported_but_local_state_present": 0,
                "steam_cloud_present_no_local_state_found": 0,
                "unknown_no_local_evidence": 0,
            },
        ):
            review_page._refresh_owned_audit()

        refresh_mock.assert_called_once_with("test-key", "76561198000000000", cache_path=Path("/tmp/owned-games.json"))
        audit_mock.assert_called_once()
        self.assertIn("Owned Steam Cloud Audit", review_page.owned_audit_preview.toPlainText())
        self.assertIn("0 cannot rely on Steam Cloud", review_page.owned_audit_label.text())
        wizard.close()

    def test_owned_audit_populates_installed_steam_games_in_review_list(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        source_page = wizard.page(0)
        review_page: ReviewPage = wizard.page(1)

        source_page.source_combo.setCurrentText("/tmp/source")
        source_page.output_combo.setCurrentText("/tmp/output")
        source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
        source_page.steam_id_edit.setText("76561198000000000")
        source_page.steam_api_key_edit.setText("test-key")
        app.processEvents()

        review_page.session.plan = DryRunPlan(
            source_root="/tmp/source",
            linux_home="/tmp/linux-home",
            output_dir="/tmp/output",
            created_at="2026-03-29T00:00:00+00:00",
            items=[
                PlannedItem(
                    definition_id="vlc",
                    name="VLC",
                    kind="app_config",
                    confidence="high",
                    apply_mode="merge",
                    target_path="/tmp/linux-home/.config/vlc",
                    target_reason="existing_target_path",
                    default_selected=True,
                    file_actions=[],
                    evidence=[],
                    risk_flags=[],
                    notes=[],
                    backup_root="/tmp/output/backups/vlc",
                    steam_diagnostics=None,
                )
            ],
            warnings=[],
        )
        review_page.session.source_root = Path("/tmp/source")
        review_page.session.output_dir = Path("/tmp/output")
        review_page.session.linux_home = Path("/tmp/linux-home")
        review_page.session.definitions_dirs = []
        review_page._populate_plan_view(review_page.session.plan)

        refreshed_snapshot = OwnedGamesSnapshot(
            games=(OwnedSteamGame(app_id=200, name="Fresh Game"),),
            fetched_at="2026-03-29T13:00:00+00:00",
            steam_id="76561198000000000",
            source="steam_web_api",
            path="/tmp/owned-games.json",
        )
        installed_audit = OwnedGameAudit(
            app_id=200,
            name="Fresh Game",
            owned=True,
            installed_on_linux=True,
            has_steam_userdata=False,
            has_steam_autocloud=True,
            category="cloud_supported_but_local_state_present",
            save_roots=(
                SaveRootEvidence(
                    root="Documents/Fresh Game",
                    linux_sample_files=("Documents/Fresh Game/save1.sav",),
                    windows_root_exists=True,
                ),
            ),
            compatdata_paths=("/tmp/steamapps/compatdata/200",),
            notes=("Steam Cloud evidence exists, but meaningful local state is also present.",),
        )

        with patch(
            "win2linux_migrator.wizard.load_ui_state",
            return_value={
                "source": [],
                "output": [],
                "definitions": [],
                "linux_home": [],
                "steam_library": [],
                "steam_id": "",
                "owned_games_cache_path": "",
                "owned_games_last_refreshed_at": "",
                "show_advanced": False,
            },
        ), patch(
            "win2linux_migrator.wizard.save_ui_state"
        ), patch("win2linux_migrator.wizard.owned_games_cache_path", return_value=Path("/tmp/owned-games.json")), patch(
            "win2linux_migrator.wizard.refresh_owned_games_cache",
            return_value=refreshed_snapshot,
        ), patch(
            "win2linux_migrator.wizard.audit_owned_games",
            return_value=[installed_audit],
        ), patch(
            "win2linux_migrator.wizard.render_owned_game_audits",
            return_value="Owned Steam Cloud Audit\n\nFresh Game",
        ), patch(
            "win2linux_migrator.wizard.summarize_owned_game_audits",
            return_value={
                "owned_games": 1,
                "installed_on_linux": 1,
                "cannot_rely_on_steam_cloud": 0,
                "cloud_supported_but_local_state_present": 1,
                "steam_cloud_present_no_local_state_found": 0,
                "unknown_no_local_evidence": 0,
            },
        ):
            review_page._refresh_owned_audit()

        self.assertEqual(review_page.item_list.count(), 2)
        self.assertEqual(review_page.item_list.item(0).data(Qt.UserRole + 1), "plan")
        self.assertEqual(review_page.item_list.item(1).data(Qt.UserRole + 1), "owned_audit")
        self.assertIn("Fresh Game", review_page.item_list.item(1).text())
        self.assertFalse(bool(review_page.item_list.item(1).flags() & Qt.ItemIsUserCheckable))

        review_page.item_list.setCurrentRow(1)
        self.assertIn("Steam Cloud category", review_page.detail_preview.toPlainText())
        self.assertIn("informational", review_page.steam_preview.toPlainText())
        wizard.close()

    def test_review_page_missing_credentials_message_names_what_is_missing(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        source_page = wizard.page(0)
        review_page: ReviewPage = wizard.page(1)

        source_page.source_combo.setCurrentText("/tmp/source")
        source_page.output_combo.setCurrentText("/tmp/output")
        source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
        source_page.steam_id_edit.setText("76561198000000000")
        source_page.steam_api_key_edit.clear()
        app.processEvents()

        with patch("win2linux_migrator.wizard.QMessageBox.information") as info_mock:
            review_page._run_owned_audit()

        info_mock.assert_called_once()
        message = info_mock.call_args.args[2]
        self.assertIn("Missing: Steam Web API key.", message)
        self.assertIn("SteamID64 found: yes", message)
        self.assertIn("Steam Web API key found: no", message)
        wizard.close()

    def test_review_page_rejects_swapped_steam_credentials_before_network(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from win2linux_migrator.wizard import MigrationWizard

        app = QApplication.instance() or QApplication([])
        wizard = MigrationWizard()
        source_page = wizard.page(0)
        review_page: ReviewPage = wizard.page(1)

        source_page.source_combo.setCurrentText("/tmp/source")
        source_page.output_combo.setCurrentText("/tmp/output")
        source_page.linux_home_combo.setCurrentText("/tmp/linux-home")
        source_page.steam_id_edit.setText("0123456789ABCDEF0123456789ABCDEF")
        source_page.steam_api_key_edit.setText("76561198000000000")
        app.processEvents()

        with patch("win2linux_migrator.wizard.QMessageBox.warning") as warning_mock, patch(
            "win2linux_migrator.wizard.refresh_owned_games_cache"
        ) as refresh_mock:
            review_page._run_owned_audit()

        warning_mock.assert_called_once()
        self.assertIn("appear to be swapped", warning_mock.call_args.args[2])
        refresh_mock.assert_not_called()
        wizard.close()


if __name__ == "__main__":
    unittest.main()
