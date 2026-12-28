"""Column type that encrypts text before it reaches the database."""

import os

from cryptography.fernet import Fernet
from sqlalchemy import LargeBinary
from sqlalchemy.types import TypeDecorator

_fernet = Fernet(os.environ["COLUMN_KEY"])


class EncryptedText(TypeDecorator):
    """Stores Fernet ciphertext and returns the plain text to the service."""

    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: object) -> bytes | None:
        return None if value is None else _fernet.encrypt(value.encode())

    def process_result_value(self, value: bytes | None, dialect: object) -> str | None:
        return None if value is None else _fernet.decrypt(value).decode()
