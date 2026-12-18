"""
Decrypts and prints EXACTLY what's currently stored in the DB for
Account B's credentials -- so you can compare it character-for-character
against the value you know works standalone. Run this from the backend
folder with the venv active (needs the app's own config/encryption key).

    python check_stored_credentials.py
"""

import sys
sys.path.insert(0, ".")

from app.core.security import decrypt_secret
from app.db.base import SessionLocal
from app.db.models.account import DestinationAccount

db = SessionLocal()
acct = db.query(DestinationAccount).first()
db.close()

if acct is None:
    print("No destination account found in the DB.")
    sys.exit(1)

api_key = decrypt_secret(acct.encrypted_api_key)
api_secret = decrypt_secret(acct.encrypted_api_secret)
totp_secret = decrypt_secret(acct.encrypted_totp_secret)

print(f"api_key:     length={len(api_key)}, starts_with={api_key[:15]!r}, ends_with={api_key[-15:]!r}")
print(f"api_secret:  length={len(api_secret)}, value={api_secret!r}")
print(f"totp_secret: length={len(totp_secret)}, value={totp_secret!r}")

print("\nFull api_key (compare this EXACTLY, character by character, against your known-good standalone value):")
print(repr(api_key))
