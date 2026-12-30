"""Webhook secrets: generation, storage and signatures."""

import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet
from pydantic import SecretStr

SIGNATURE_HEADER = "Zumma-Signature"
SECRET_LABEL = "whsec"
SECRET_BYTES = 32


def generate_secret() -> str:
    return f"{SECRET_LABEL}_{secrets.token_urlsafe(SECRET_BYTES)}"


class SecretCipher:
    """Secrets are encrypted, not hashed, because signing needs the original value."""

    def __init__(self, key: SecretStr) -> None:
        self._fernet = Fernet(key.get_secret_value())

    def encrypt(self, secret: str) -> str:
        return self._fernet.encrypt(secret.encode()).decode()

    def decrypt(self, encrypted: str) -> str:
        return self._fernet.decrypt(encrypted.encode()).decode()


def sign(secret: str, timestamp: int, body: bytes) -> str:
    """The timestamp is signed too, so an old notice cannot be replayed later."""
    signed = f"{timestamp}.".encode() + body
    digest = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"
