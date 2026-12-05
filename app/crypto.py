"""Encryption for stored website credentials (Fernet = AES-128-CBC + HMAC)."""

import os
from functools import lru_cache

from cryptography.fernet import Fernet

from app.config import get_config


@lru_cache
def _fernet() -> Fernet:
    cfg = get_config()
    key = cfg.secret_key.strip()
    if not key:
        key_file = cfg.data_dir / "secret.key"
        if key_file.exists():
            key = key_file.read_text().strip()
        else:
            key = Fernet.generate_key().decode()
            key_file.write_text(key)
            os.chmod(key_file, 0o600)
    return Fernet(key.encode())


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()
