"""
Symmetric encryption for anything sensitive we store in the DB
(Groww API secrets, TOTP seeds, etc.). Nothing sensitive is ever
stored in plaintext -- this is the single choke point all
credential reads/writes must go through.

The CREDENTIAL_ENCRYPTION_KEY in .env must be a valid Fernet key.
Generate one with:
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""

from cryptography.fernet import Fernet

from app.core.config import settings


def _get_fernet() -> Fernet:
    if not settings.credential_encryption_key:
        raise RuntimeError(
            "CREDENTIAL_ENCRYPTION_KEY is not set in .env. "
            "Generate one and add it before storing any credentials."
        )
    return Fernet(settings.credential_encryption_key.encode())


def encrypt_value(plain_text: str) -> str:
    """Encrypt a plaintext string (e.g. an API secret) for storage."""
    f = _get_fernet()
    return f.encrypt(plain_text.encode()).decode()


def decrypt_value(encrypted_text: str) -> str:
    """Decrypt a value previously produced by encrypt_value.
    Only ever call this server-side, at the moment a credential is
    actually needed to make a Groww API call -- never to display it."""
    f = _get_fernet()
    return f.decrypt(encrypted_text.encode()).decode()
