import json
import subprocess
import unittest
from pathlib import Path

from win2linux_migrator.host import detect_host_facts, diagnose_steam_app, normalize_steam_library_path


def write_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class SteamDiagnosticsTests(unittest.TestCase):
    def test_diagnose_steam_app_reports_stale_and_installed_paths(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            steam_root = home / "snap/steam/common/.local/share/Steam"
            steamapps = steam_root / "steamapps"
            real_library = home / "games/SteamLibrary"
            stale_library = home / "missing/SteamLibrary"

            write_file(
                steamapps / "libraryfolders.vdf",
                '"libraryfolders"\n{\n"1"\n{\n"path"\t\t"'
                + str(real_library)
                + '"\n}\n"2"\n{\n"path"\t\t"'
                + str(stale_library)
                + '"\n}\n}\n',
            )
            write_file(real_library / "steamapps/appmanifest_949230.acf", '"AppState"{}')
            (real_library / "steamapps/compatdata/949230").mkdir(parents=True, exist_ok=True)

            facts = detect_host_facts(home)
            diagnostics = diagnose_steam_app(facts, 949230)

            self.assertTrue(diagnostics.installed)
            self.assertTrue(any("appmanifest_949230.acf" in path for path in diagnostics.manifest_paths))
            self.assertTrue(any("compatdata/949230" in path for path in diagnostics.compatdata_paths))
            self.assertIn(str(stale_library.resolve(strict=False)), diagnostics.stale_library_paths)

    def test_detect_host_facts_accepts_extra_library_override(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            extra_library = home / "external/SteamLibrary"
            write_file(extra_library / "steamapps/appmanifest_949230.acf", '"AppState"{}')

            facts = detect_host_facts(
                home,
                extra_steam_library_paths=[extra_library / "steamapps"],
            )
            diagnostics = diagnose_steam_app(facts, 949230)

            self.assertIn(str(extra_library.resolve(strict=False)), diagnostics.searched_library_paths)
            self.assertTrue(diagnostics.installed)

    def test_detect_host_facts_supports_snap_dot_steam_root(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            steam_root = home / "snap/steam/common/.steam/steam"
            write_file(
                steam_root / "steamapps/appmanifest_949230.acf",
                '"AppState"\n{\n\t"appid"\t\t"949230"\n}\n',
            )

            facts = detect_host_facts(home)
            diagnostics = diagnose_steam_app(facts, 949230)

            self.assertTrue(diagnostics.installed)
            self.assertIn(str(steam_root.resolve(strict=False)), diagnostics.searched_library_paths)

    def test_steam_info_cli_reports_json(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            steam_root = home / "snap/steam/common/.local/share/Steam"
            real_library = home / "games/SteamLibrary"

            write_file(
                steam_root / "steamapps/libraryfolders.vdf",
                '"libraryfolders"\n{\n"1"\n{\n"path"\t\t"'
                + str(real_library)
                + '"\n}\n}\n',
            )
            write_file(real_library / "steamapps/appmanifest_949230.acf", '"AppState"{}')

            command = [
                str(Path(".venv/bin/python").resolve()),
                "-m",
                "win2linux_migrator.cli",
                "steam-info",
                "--app-id",
                "949230",
                "--linux-home",
                str(home),
                "--json",
            ]
            completed = subprocess.run(
                command,
                cwd=Path(__file__).resolve().parents[1],
                env={"PYTHONPATH": "src"},
                check=True,
                capture_output=True,
                text=True,
            )
            payload = json.loads(completed.stdout)

            self.assertEqual(payload["app_id"], 949230)
            self.assertTrue(payload["installed"])
            self.assertTrue(payload["manifest_paths"])

    def test_steam_info_cli_accepts_extra_library_override(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            home = Path(tmpdir) / "home"
            extra_library = home / "extra/SteamLibrary"
            write_file(extra_library / "steamapps/appmanifest_1366540.acf", '"AppState"{}')

            command = [
                str(Path(".venv/bin/python").resolve()),
                "-m",
                "win2linux_migrator.cli",
                "steam-info",
                "--app-id",
                "1366540",
                "--linux-home",
                str(home),
                "--extra-steam-library",
                str(extra_library / "steamapps"),
                "--json",
            ]
            completed = subprocess.run(
                command,
                cwd=Path(__file__).resolve().parents[1],
                env={"PYTHONPATH": "src"},
                check=True,
                capture_output=True,
                text=True,
            )
            payload = json.loads(completed.stdout)

            self.assertTrue(payload["installed"])
            self.assertIn(str(extra_library.resolve(strict=False)), payload["extra_steam_library_paths"])
            self.assertIn(str(extra_library.resolve(strict=False)), payload["searched_library_paths"])

    def test_normalize_steam_library_path_collapses_steamapps_directory(self) -> None:
        normalized = normalize_steam_library_path(Path("/tmp/example/SteamLibrary/steamapps"))
        self.assertEqual(str(normalized), str(Path("/tmp/example/SteamLibrary")))


if __name__ == "__main__":
    unittest.main()
