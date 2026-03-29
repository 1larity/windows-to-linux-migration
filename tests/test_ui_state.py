import unittest
from pathlib import Path
from unittest.mock import patch

from win2linux_migrator.ui_state import load_ui_state, push_recent_path, save_ui_state


class UiStateTests(unittest.TestCase):
    def test_recent_paths_round_trip(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            fake_home = Path(tmpdir) / "home"
            with patch("win2linux_migrator.ui_state.Path.home", return_value=fake_home):
                state = load_ui_state()
                push_recent_path(state, "source", "/one")
                push_recent_path(state, "source", "/two")
                push_recent_path(state, "source", "/one")
                state["steam_id"] = "76561198000000000"
                state["owned_games_cache_path"] = "/tmp/owned-games.json"
                state["owned_games_last_refreshed_at"] = "2026-03-29T12:00:00+00:00"
                state["show_advanced"] = True
                save_ui_state(state)
                loaded = load_ui_state()

            self.assertEqual(loaded["source"], ["/one", "/two"])
            self.assertEqual(loaded["steam_id"], "76561198000000000")
            self.assertEqual(loaded["owned_games_cache_path"], "/tmp/owned-games.json")
            self.assertEqual(loaded["owned_games_last_refreshed_at"], "2026-03-29T12:00:00+00:00")
            self.assertTrue(loaded["show_advanced"])

    def test_malformed_ui_state_falls_back_to_defaults(self) -> None:
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            fake_home = Path(tmpdir) / "home"
            state_file = fake_home / ".config/win2linux-migrator/ui-state.json"
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text("{broken json", encoding="utf-8")

            with patch("win2linux_migrator.ui_state.Path.home", return_value=fake_home):
                state = load_ui_state()

            self.assertEqual(state["source"], [])
            self.assertEqual(state["steam_id"], "")
            self.assertFalse(state["show_advanced"])


if __name__ == "__main__":
    unittest.main()
