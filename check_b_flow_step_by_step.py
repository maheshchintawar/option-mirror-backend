"""
Reproduces our app's EXACT flow for Account B step by step, using the
credentials actually stored in the DB (not hand-typed) -- to isolate
which specific call produces the 400: authentication itself,
get_positions_for_user, or get_ltp. Run with venv active, from the
backend folder.

    python check_b_flow_step_by_step.py
"""

import sys
sys.path.insert(0, ".")

import pyotp
from growwapi import GrowwAPI

from app.core.security import decrypt_secret
from app.db.base import SessionLocal
from app.db.models.account import DestinationAccount

db = SessionLocal()
acct = db.query(DestinationAccount).first()
db.close()

api_key = decrypt_secret(acct.encrypted_api_key)
totp_secret = decrypt_secret(acct.encrypted_totp_secret)

print("=" * 60)
print("STEP 1: Generate TOTP code")
print("=" * 60)
totp_code = pyotp.TOTP(totp_secret).now()
print(f"TOTP code: {totp_code}")

print("\n" + "=" * 60)
print("STEP 2: Authenticate (get_access_token)")
print("=" * 60)
try:
    access_token = GrowwAPI.get_access_token(api_key=api_key, totp=totp_code)
    print(f"SUCCESS -- access_token length: {len(access_token)}")
except Exception as e:
    print(f"FAILED here: {type(e).__name__}: {e}")
    sys.exit(1)

print("\n" + "=" * 60)
print("STEP 3: Create GrowwAPI client")
print("=" * 60)
try:
    groww = GrowwAPI(access_token)
    print("SUCCESS")
except Exception as e:
    print(f"FAILED here: {type(e).__name__}: {e}")
    sys.exit(1)

print("\n" + "=" * 60)
print("STEP 4: get_positions_for_user")
print("=" * 60)
try:
    response = groww.get_positions_for_user(segment=groww.SEGMENT_FNO)
    print(f"SUCCESS -- response: {response}")
except Exception as e:
    print(f"FAILED here: {type(e).__name__}: {e}")
    sys.exit(1)

print("\n" + "=" * 60)
print("STEP 5: get_ltp (only if there are open positions)")
print("=" * 60)
positions = response.get("positions", response) if isinstance(response, dict) else response
open_positions = [p for p in (positions or []) if p.get("quantity", 0) != 0]
if not open_positions:
    print("No open positions -- skipping this step (nothing to fetch LTP for)")
else:
    p = open_positions[0]
    key = f"{p.get('exchange', 'NSE')}_{p.get('trading_symbol')}"
    try:
        ltp_response = groww.get_ltp((key,), segment=groww.SEGMENT_FNO)
        print(f"SUCCESS -- {ltp_response}")
    except Exception as e:
        print(f"FAILED here: {type(e).__name__}: {e}")

print("\n\nAll steps that didn't explicitly fail above completed successfully.")
