from __future__ import annotations

from typing import Any


SECRET_SERVICE_NAME = "win2linux-migrator"
STEAM_WEB_API_KEY_SECRET = "steam_web_api_key"


class SecureStoreError(RuntimeError):
    """Raised when secure storage is unavailable or fails."""


def _load_keyring_module() -> Any:
    try:
        import keyring
    except ImportError as error:
        raise SecureStoreError(
            "Secure storage requires the optional 'keyring' package and a working system keychain backend."
        ) from error
    return keyring


def get_secret(secret_name: str) -> str:
    """Read a secret from the system keychain."""

    keyring = _load_keyring_module()
    try:
        value = keyring.get_password(SECRET_SERVICE_NAME, secret_name)
    except Exception as error:  # pragma: no cover - backend-specific failures
        raise SecureStoreError(f"Secure storage read failed: {error}") from error
    return value or ""


def set_secret(secret_name: str, secret_value: str) -> None:
    """Persist a secret in the system keychain."""

    keyring = _load_keyring_module()
    try:
        keyring.set_password(SECRET_SERVICE_NAME, secret_name, secret_value)
    except Exception as error:  # pragma: no cover - backend-specific failures
        raise SecureStoreError(f"Secure storage write failed: {error}") from error


def clear_secret(secret_name: str) -> None:
    """Remove a secret from the system keychain if it exists."""

    keyring = _load_keyring_module()
    try:
        keyring.delete_password(SECRET_SERVICE_NAME, secret_name)
    except Exception as error:  # pragma: no cover - backend-specific failures
        password_delete_error = getattr(getattr(keyring, "errors", object), "PasswordDeleteError", None)
        if password_delete_error and isinstance(error, password_delete_error):
            return
        raise SecureStoreError(f"Secure storage delete failed: {error}") from error
