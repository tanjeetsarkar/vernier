"""Fernet envelope encryption for connector credentials, webhook secrets, and Apprise URLs."""

from __future__ import annotations

import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr

CIPHER_PREFIX = "fernet:v1:"


class SecretsError(ValueError):
    """Raised when a master key is missing/invalid or ciphertext fails verification."""


def generate_master_key() -> str:
    """Return a fresh URL-safe base64 32-byte Fernet key."""
    return Fernet.generate_key().decode("ascii")


def is_encrypted(value: str) -> bool:
    return value.startswith(CIPHER_PREFIX)


class SecretsCipher:
    """Encrypts and decrypts secrets at rest using `cryptography.fernet.Fernet`."""

    def __init__(self, master_key: str | SecretStr | None) -> None:
        raw = (
            master_key.get_secret_value().strip()
            if isinstance(master_key, SecretStr)
            else (master_key or "").strip()
        )
        self._key = raw
        self._fernet: Fernet | None = None
        if raw:
            try:
                self._fernet = Fernet(raw.encode("ascii"))
            except Exception as exc:
                raise SecretsError("OMNI_BI_MASTER_KEY is not a valid Fernet key") from exc

    @property
    def configured(self) -> bool:
        return self._fernet is not None

    def _require(self) -> Fernet:
        if self._fernet is None:
            raise SecretsError("OMNI_BI_MASTER_KEY is required for encrypted secrets")
        return self._fernet

    def encrypt_text(self, plaintext: str) -> str:
        token = self._require().encrypt(plaintext.encode("utf-8")).decode("ascii")
        return f"{CIPHER_PREFIX}{token}"

    def decrypt_text(self, ciphertext: str) -> str:
        if not is_encrypted(ciphertext):
            raise SecretsError("value is not a Fernet-encrypted secret")
        token = ciphertext[len(CIPHER_PREFIX) :]
        try:
            return self._require().decrypt(token.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise SecretsError("secret decryption failed (wrong key or corrupted token)") from exc

    def encrypt_json(self, payload: dict[str, Any]) -> str:
        return self.encrypt_text(json.dumps(payload, sort_keys=True, separators=(",", ":")))

    def decrypt_json(self, raw: str, *, allow_legacy_plaintext: bool = False) -> dict[str, Any]:
        text = self.decrypt_text(raw) if is_encrypted(raw) else raw
        if not is_encrypted(raw) and not allow_legacy_plaintext:
            raise SecretsError("schedule configuration is not Fernet-encrypted")
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SecretsError("decrypted secret payload is not valid JSON") from exc
        if not isinstance(loaded, dict):
            raise SecretsError("decrypted secret payload must be a JSON object")
        return loaded
