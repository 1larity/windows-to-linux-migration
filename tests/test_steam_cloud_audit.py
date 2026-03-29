import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

from win2linux_migrator.steam_cloud_audit import (
    audit_owned_games,
    fetch_owned_games_payload,
    load_owned_games_json,
    load_owned_games_snapshot,
    save_owned_games_cache,
    summarize_owned_game_audits,
)


def write_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class SteamCloudAuditTests(unittest.TestCase):
    def test_fetch_owned_games_payload_tries_documented_partner_service_route_first(self) -> None:
        context_manager = MagicMock()
        response = MagicMock()
        response.read.return_value = b'{"response": {"games": []}}'
        context_manager.__enter__.return_value = response

        with patch(
            "win2linux_migrator.steam_cloud_audit.urlopen",
            return_value=context_manager,
        ) as urlopen_mock:
            payload = fetch_owned_games_payload("test-key", "76561198000000000")

        self.assertEqual(payload["response"]["games"], [])
        request_url = urlopen_mock.call_args.args[0]
        self.assertTrue(
            request_url.startswith("https://partner.steam-api.com/IPlayerService/GetOwnedGames/v1/?")
        )
        parsed = urlparse(request_url)
        query = parse_qs(parsed.query)
        self.assertEqual(query["key"], ["test-key"])
        self.assertEqual(query["format"], ["json"])
        self.assertIn("input_json", query)
        payload_json = json.loads(query["input_json"][0])
        self.assertEqual(payload_json["steamid"], 76561198000000000)
        self.assertTrue(payload_json["include_appinfo"])
        self.assertTrue(payload_json["include_played_free_games"])

    def test_fetch_owned_games_payload_falls_back_to_public_route_after_partner_http_error(self) -> None:
        error = HTTPError(
            url="https://partner.steam-api.com/IPlayerService/GetOwnedGames/v1/",
            code=401,
            msg="Unauthorized",
            hdrs=None,
            fp=None,
        )
        error.read = lambda: b"unauthorized"
        context_manager = MagicMock()
        response = MagicMock()
        response.read.return_value = b'{"response": {"games": []}}'
        context_manager.__enter__.return_value = response

        with patch(
            "win2linux_migrator.steam_cloud_audit.urlopen",
            side_effect=[error, context_manager],
        ) as urlopen_mock:
            payload = fetch_owned_games_payload("test-key", "76561198000000000")

        self.assertEqual(payload["response"]["games"], [])
        self.assertEqual(urlopen_mock.call_count, 2)
        second_request_url = urlopen_mock.call_args_list[1].args[0]
        self.assertTrue(
            second_request_url.startswith("https://api.steampowered.com/IPlayerService/GetOwnedGames/v0001/?")
        )

    def test_fetch_owned_games_payload_reports_attempts_after_all_routes_fail(self) -> None:
        error = HTTPError(
            url="https://partner.steam-api.com/IPlayerService/GetOwnedGames/v1/",
            code=400,
            msg="Bad Request",
            hdrs=None,
            fp=None,
        )
        error.read = lambda: b'{"error":"invalid key"}'

        with patch(
            "win2linux_migrator.steam_cloud_audit.urlopen",
            side_effect=[error, error, error],
        ):
            with self.assertRaises(RuntimeError) as raised:
                fetch_owned_games_payload("bad-key", "76561198000000000")

        message = str(raised.exception)
        self.assertIn("failed after trying multiple Steam API routes", message)
        self.assertIn("steamcommunity.com/dev/apikey", message)
        self.assertIn("same Steam account", message)
        self.assertIn("Steam service API with input_json", message)
        self.assertIn("Public Steam API with input_json", message)
        self.assertIn("Public Steam API with flat query parameters", message)
        self.assertIn("partner.steam-api.com/IPlayerService/GetOwnedGames/v1/", message)
        self.assertIn("api.steampowered.com/IPlayerService/GetOwnedGames/v0001/", message)
        self.assertIn("Last response body: {\"error\":\"invalid key\"}", message)

    def test_cached_owned_games_snapshot_round_trips_with_metadata(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            cache_path = Path(tmpdir) / "owned-games-cache.json"
            save_owned_games_cache(
                cache_path,
                steam_id="76561198000000000",
                fetched_at="2026-03-29T12:00:00+00:00",
                payload={
                    "response": {
                        "games": [
                            {"appid": 100, "name": "Local Only Game"},
                        ]
                    }
                },
            )

            snapshot = load_owned_games_snapshot(cache_path)
            owned_games = load_owned_games_json(cache_path)

            self.assertEqual(snapshot.steam_id, "76561198000000000")
            self.assertEqual(snapshot.fetched_at, "2026-03-29T12:00:00+00:00")
            self.assertEqual(snapshot.path, str(cache_path))
            self.assertEqual(snapshot.games[0].app_id, 100)
            self.assertEqual(owned_games[0].name, "Local Only Game")

    def test_audit_owned_games_classifies_local_only_and_cloud_backed_titles(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            home = temp_root / "home"
            steam_root = home / ".steam/steam"
            library = home / "games/SteamLibrary"
            source_root = temp_root / "windows-volume/Users/tester"

            write_file(
                steam_root / "steamapps/libraryfolders.vdf",
                '"libraryfolders"\n{\n"1"\n{\n"path"\t\t"'
                + str(library)
                + '"\n}\n}\n',
            )
            write_file(
                library / "steamapps/appmanifest_100.acf",
                '"AppState"\n{\n\t"appid"\t\t"100"\n\t"name"\t\t"Local Only Game"\n}\n',
            )
            write_file(
                library / "steamapps/appmanifest_200.acf",
                '"AppState"\n{\n\t"appid"\t\t"200"\n\t"name"\t\t"Cloudy Game"\n}\n',
            )

            write_file(
                library
                / "steamapps/compatdata/100/pfx/drive_c/users/steamuser/Documents/Local Only Game/save1.sav",
                "save",
            )
            write_file(
                source_root / "Documents/Local Only Game/save1.sav",
                "windows-save",
            )

            write_file(
                library
                / "steamapps/compatdata/200/pfx/drive_c/users/steamuser/Documents/Cloudy Game/save1.sav",
                "save",
            )
            write_file(
                library
                / "steamapps/compatdata/200/pfx/drive_c/users/steamuser/Documents/Cloudy Game/steam_autocloud.vdf",
                "cloud",
            )
            write_file(
                source_root / "Documents/Cloudy Game/save1.sav",
                "windows-save",
            )

            owned_games_json = temp_root / "owned-games.json"
            owned_games_json.write_text(
                json.dumps(
                    {
                        "response": {
                            "game_count": 3,
                            "games": [
                                {"appid": 100, "name": "Local Only Game"},
                                {"appid": 200, "name": "Cloudy Game"},
                                {"appid": 300, "name": "Unknown Game"},
                            ],
                        }
                    }
                ),
                encoding="utf-8",
            )

            audits = audit_owned_games(
                load_owned_games_json(owned_games_json),
                linux_home=home,
                windows_source_root=source_root,
            )
            by_id = {audit.app_id: audit for audit in audits}

            self.assertEqual(by_id[100].category, "cannot_rely_on_steam_cloud")
            self.assertTrue(by_id[100].save_roots[0].windows_root_exists)
            self.assertEqual(by_id[200].category, "cloud_supported_but_local_state_present")
            self.assertTrue(by_id[200].has_steam_autocloud)
            self.assertEqual(by_id[300].category, "unknown_no_local_evidence")

            summary = summarize_owned_game_audits(audits)
            self.assertEqual(summary["cannot_rely_on_steam_cloud"], 1)
            self.assertEqual(summary["cloud_supported_but_local_state_present"], 1)
            self.assertEqual(summary["unknown_no_local_evidence"], 1)

    def test_audit_owned_games_treats_generic_local_state_as_ambiguous(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            home = temp_root / "home"
            steam_root = home / ".steam/steam"

            write_file(
                steam_root / "steamapps/appmanifest_400.acf",
                '"AppState"\n{\n\t"appid"\t\t"400"\n\t"name"\t\t"Weak State Game"\n}\n',
            )
            write_file(
                steam_root
                / "steamapps/compatdata/400/pfx/drive_c/users/steamuser/Documents/Weak State Game/options.xml",
                "<options />",
            )

            owned_games_json = temp_root / "owned-games.json"
            owned_games_json.write_text(
                json.dumps({"response": {"games": [{"appid": 400, "name": "Weak State Game"}]}}),
                encoding="utf-8",
            )

            audits = audit_owned_games(
                load_owned_games_json(owned_games_json),
                linux_home=home,
            )

            self.assertEqual(audits[0].category, "unknown_no_local_evidence")
            self.assertIn("Only generic local state was detected", audits[0].notes[0])

    def test_audit_owned_games_detects_userdata_in_snap_dot_steam_root(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            home = temp_root / "home"
            steam_root = home / "snap/steam/common/.steam/steam"

            write_file(
                steam_root / "userdata/12345/500/remotecache.vdf",
                "cloud",
            )

            owned_games_json = temp_root / "owned-games.json"
            owned_games_json.write_text(
                json.dumps({"response": {"games": [{"appid": 500, "name": "Cloud Userdata Game"}]}}),
                encoding="utf-8",
            )

            audits = audit_owned_games(
                load_owned_games_json(owned_games_json),
                linux_home=home,
            )

            self.assertEqual(audits[0].category, "steam_cloud_present_no_local_state_found")
            self.assertTrue(audits[0].has_steam_userdata)

    def test_owned_cloud_audit_cli_reports_json(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            temp_root = Path(tmpdir)
            home = temp_root / "home"
            library = home / ".steam/steam"
            source_root = temp_root / "windows-volume/Users/tester"

            write_file(
                library / "steamapps/appmanifest_100.acf",
                '"AppState"\n{\n\t"appid"\t\t"100"\n\t"name"\t\t"Local Only Game"\n}\n',
            )
            write_file(
                library
                / "steamapps/compatdata/100/pfx/drive_c/users/steamuser/Documents/Local Only Game/save1.sav",
                "save",
            )
            write_file(
                source_root / "Documents/Local Only Game/save1.sav",
                "windows-save",
            )

            owned_games_json = temp_root / "owned-games.json"
            owned_games_json.write_text(
                json.dumps({"response": {"games": [{"appid": 100, "name": "Local Only Game"}]}}),
                encoding="utf-8",
            )

            command = [
                str(Path(".venv/bin/python").resolve()),
                "-m",
                "win2linux_migrator.cli",
                "owned-cloud-audit",
                "--owned-games-json",
                str(owned_games_json),
                "--linux-home",
                str(home),
                "--source",
                str(source_root),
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

            self.assertEqual(payload["summary"]["cannot_rely_on_steam_cloud"], 1)
            self.assertEqual(payload["items"][0]["category"], "cannot_rely_on_steam_cloud")
            self.assertEqual(payload["items"][0]["app_id"], 100)


if __name__ == "__main__":
    unittest.main()
