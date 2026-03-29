import unittest
from unittest.mock import patch

from win2linux_migrator.secure_store import clear_secret, get_secret, set_secret


class _FakePasswordDeleteError(Exception):
    pass


class _FakeKeyringModule:
    class errors:
        PasswordDeleteError = _FakePasswordDeleteError

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, name: str) -> str | None:
        return self.store.get((service, name))

    def set_password(self, service: str, name: str, value: str) -> None:
        self.store[(service, name)] = value

    def delete_password(self, service: str, name: str) -> None:
        key = (service, name)
        if key not in self.store:
            raise _FakePasswordDeleteError("missing")
        del self.store[key]


class SecureStoreTests(unittest.TestCase):
    def test_secret_round_trip_uses_keyring_backend(self) -> None:
        fake_keyring = _FakeKeyringModule()

        with patch("win2linux_migrator.secure_store._load_keyring_module", return_value=fake_keyring):
            set_secret("steam_web_api_key", "test-key")
            self.assertEqual(get_secret("steam_web_api_key"), "test-key")
            clear_secret("steam_web_api_key")
            self.assertEqual(get_secret("steam_web_api_key"), "")


if __name__ == "__main__":
    unittest.main()
