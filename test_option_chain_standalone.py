"""
Discovers the real signature and response shape of get_expiries() and
get_option_chain() -- needed to build a NIFTY/SENSEX strike-price
dropdown in the sizing preview UI, instead of typing the exact contract
symbol by hand.

    python test_option_chain_standalone.py
"""

import inspect
import json

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_ACCOUNT_TOTP_TOKEN_JWT_HERE"
TOTP_SECRET = "PASTE_ACCOUNT_TOTP_SECRET_HERE"

print("=" * 60)
print("get_expiries signature:")
print(inspect.signature(GrowwAPI.get_expiries))
print("\nget_option_chain signature:")
print(inspect.signature(GrowwAPI.get_option_chain))
print("=" * 60)

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

print("\nCalling get_expiries for NIFTY...")
first_expiry = None
try:
    expiries = groww.get_expiries(exchange=groww.EXCHANGE_NSE, underlying_symbol="NIFTY")
    print(json.dumps(expiries, indent=2, default=str))
    candidates = expiries.get("expiries", []) if isinstance(expiries, dict) else expiries

    # The list can include PAST expiries too -- pick the nearest one
    # that's today or later, not just candidates[0].
    from datetime import date
    today_str = date.today().isoformat()
    upcoming = [e for e in candidates if e >= today_str]
    if upcoming:
        first_expiry = sorted(upcoming)[0]
        print(f"\nUsing nearest UPCOMING expiry for the chain call: {first_expiry}")
    else:
        print("\nNo upcoming expiries found in the list.")
except Exception as e:
    print(f"Failed: {e}")

print("\nCalling get_option_chain for NIFTY...")
try:
    if first_expiry is None:
        print("No expiry found above -- edit this script to hardcode a real expiry_date string and rerun.")
    else:
        chain = groww.get_option_chain(exchange=groww.EXCHANGE_NSE, underlying="NIFTY", expiry_date=first_expiry)
        print(json.dumps(chain, indent=2, default=str)[:3000])  # print first 3000 chars, chains can be huge
except Exception as e:
    print(f"Failed: {e}")
