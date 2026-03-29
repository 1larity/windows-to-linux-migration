import json
import unittest
from pathlib import Path

from win2linux_migrator.definitions import load_builtin_definitions, load_definitions
from win2linux_migrator.rules import APP_RULES
from win2linux_migrator.scanner import scan_rules


def write_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class DefinitionLoaderTests(unittest.TestCase):
    def test_builtin_definitions_include_expected_entries(self) -> None:
        definitions = load_builtin_definitions()
        definition_ids = {definition.id for definition in definitions}

        self.assertIn("vlc", definition_ids)
        self.assertIn("cities_skylines_ii", definition_ids)
        self.assertIn("dyson_sphere_program", definition_ids)

    def test_custom_definition_directory_overrides_builtin(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            override_dir = Path(tmpdir)
            override_path = override_dir / "vlc.json"
            override_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "id": "vlc",
                        "display_name": "VLC Override",
                        "kind": "app_config",
                        "windows_sources": [{"path": "AppData/Roaming/vlc"}],
                        "linux_targets": [{"variant": "native", "path": ".config/vlc"}],
                        "confidence": "high",
                    }
                ),
                encoding="utf-8",
            )

            definitions = load_definitions([override_dir])
            vlc = next(definition for definition in definitions if definition.id == "vlc")

            self.assertEqual(vlc.display_name, "VLC Override")

    def test_schema_json_is_ignored_in_additional_definition_directory(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            write_file(root / "schema-v1.json", '{"title": "schema support file"}')
            write_file(
                root / "example.json",
                json.dumps(
                    {
                        "schema_version": 1,
                        "id": "example_app",
                        "display_name": "Example App",
                        "kind": "app_config",
                        "windows_sources": [{"path": "AppData/Roaming/Example"}],
                        "linux_targets": [{"variant": "native", "path": ".config/example"}],
                        "confidence": "medium",
                    }
                ),
            )

            definitions = load_definitions([root])
            definition_ids = {definition.id for definition in definitions}

            self.assertIn("example_app", definition_ids)

    def test_unknown_handler_is_rejected(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            write_file(
                root / "bad-handler.json",
                json.dumps(
                    {
                        "schema_version": 1,
                        "id": "bad_handler_app",
                        "display_name": "Bad Handler App",
                        "kind": "app_config",
                        "windows_sources": [{"path": "AppData/Roaming/Example"}],
                        "linux_targets": [{"variant": "native", "path": ".config/example"}],
                        "confidence": "medium",
                        "handler": "not_a_real_handler",
                    }
                ),
            )

            with self.assertRaises(ValueError):
                load_definitions([root])


class ScannerRuleTests(unittest.TestCase):
    def test_vlc_excludes_art_and_crashdump(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            write_file(root / "AppData/Roaming/vlc/vlcrc", "cfg")
            write_file(root / "AppData/Roaming/vlc/art/arturl/cache.jpg", "x")
            write_file(root / "AppData/Roaming/vlc/crashdump/dump.txt", "x")

            results = scan_rules(root, [rule for rule in APP_RULES if rule.id == "vlc"])

            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].file_count, 1)
            self.assertTrue(results[0].matches[0].included_files[0].endswith("vlcrc"))

    def test_steam_only_keeps_local_vdf(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            write_file(root / "AppData/Local/Steam/local.vdf", "vdf")
            write_file(root / "AppData/Local/Steam/htmlcache/Default/History", "junk")
            write_file(root / "AppData/Local/Steam/cefdata/some.bin", "junk")

            results = scan_rules(root, [rule for rule in APP_RULES if rule.id == "steam_local"])

            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].file_count, 1)
            self.assertTrue(results[0].matches[0].included_files[0].endswith("local.vdf"))

    def test_existing_linux_target_is_preferred_when_present(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            source_root = temp_root / "source"
            linux_home = temp_root / "linux-home"

            write_file(source_root / "AppData/Roaming/vlc/vlcrc", "cfg")
            (linux_home / ".config/vlc").mkdir(parents=True, exist_ok=True)

            results = scan_rules(
                source_root,
                [rule for rule in APP_RULES if rule.id == "vlc"],
                linux_home=linux_home,
            )

            self.assertEqual(results[0].resolved_target.path, str(linux_home / ".config/vlc"))
            self.assertEqual(results[0].resolved_target.reason, "existing_target_path")

    def test_dyson_rule_scans_documents_save_tree(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            write_file(
                root / "Documents/Dyson Sphere Program/Save/slot-1.dsv",
                "save-data",
            )
            write_file(root / "Documents/Dyson Sphere Program/options.xml", "<options />")
            write_file(
                root / "Documents/Dyson Sphere Program/Blueprints/steam_autocloud.vdf",
                "autocloud",
            )
            write_file(
                root / "AppData/LocalLow/Youthcat Studio/Dyson Sphere Program/Player.log",
                "log",
            )

            results = scan_rules(
                root,
                [rule for rule in APP_RULES if rule.id == "dyson_sphere_program"],
            )

            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].kind, "game_save")
            self.assertEqual(results[0].file_count, 3)
            self.assertIn("steam_autocloud", results[0].evidence)
            self.assertTrue(
                all("AppData/LocalLow/Youthcat Studio/Dyson Sphere Program" not in path
                    for path in results[0].matches[0].included_files)
            )

    def test_dyson_rule_ignores_local_low_logs_without_documents_tree(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            write_file(
                root / "AppData/LocalLow/Youthcat Studio/Dyson Sphere Program/Player.log",
                "log",
            )

            results = scan_rules(
                root,
                [rule for rule in APP_RULES if rule.id == "dyson_sphere_program"],
            )

            self.assertEqual(results, [])

    def test_scan_rules_emits_progress_callback(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            write_file(root / "AppData/Roaming/vlc/vlcrc", "cfg")
            events: list[str] = []

            results = scan_rules(
                root,
                [rule for rule in APP_RULES if rule.id == "vlc"],
                progress_callback=events.append,
            )

            self.assertEqual(len(results), 1)
            self.assertTrue(any("Scanning rule: VLC" in event for event in events))
            self.assertTrue(any("AppData/Roaming/vlc" in event for event in events))


if __name__ == "__main__":
    unittest.main()
