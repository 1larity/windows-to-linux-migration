import unittest
from pathlib import Path

from win2linux_migrator.windows_steam import detect_windows_steam_libraries


def write_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class WindowsSteamTests(unittest.TestCase):
    def test_detect_windows_steam_libraries_on_same_volume(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "windows-volume"
            source_root = root / "Users/stellaris"
            write_file(
                root / "Program Files (x86)/Steam/steamapps/libraryfolders.vdf",
                '"libraryfolders"\n{\n"1"\n{\n"path"\t\t"C:\\\\SteamLibrary"\n}\n}\n',
            )
            (root / "SteamLibrary").mkdir(parents=True, exist_ok=True)

            libraries = detect_windows_steam_libraries(source_root)
            resolved = {library.resolved_path for library in libraries}

            self.assertIn(str((root / "Program Files (x86)/Steam").resolve(strict=False)), resolved)
            self.assertIn(str((root / "SteamLibrary").resolve(strict=False)), resolved)

    def test_detect_windows_steam_libraries_on_sibling_mount(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            media_root = Path(tmpdir) / "media/stellaris"
            c_drive = media_root / "WindowsDisk"
            d_drive = media_root / "GamesDisk"
            source_root = c_drive / "Users/stellaris"
            write_file(
                c_drive / "Program Files (x86)/Steam/steamapps/libraryfolders.vdf",
                '"libraryfolders"\n{\n"1"\n{\n"path"\t\t"D:\\\\SteamLibrary"\n}\n}\n',
            )
            (d_drive / "SteamLibrary").mkdir(parents=True, exist_ok=True)

            libraries = detect_windows_steam_libraries(source_root)
            resolved = {library.resolved_path for library in libraries}

            self.assertIn(str((d_drive / "SteamLibrary").resolve(strict=False)), resolved)


if __name__ == "__main__":
    unittest.main()
