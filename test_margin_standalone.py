"""
Prints the RAW response of get_available_margin_details() for whichever
account's credentials you plug in below. Run this once for A1, once for
B, to see exactly what fields Groww returns -- our ratio calculation
currently uses only "clear_cash", which may not capture pledged
shares/collateral used as margin.

    python test_margin_standalone.py
"""

import json

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_ACCOUNT_TOTP_TOKEN_JWT_HERE"
TOTP_SECRET = "PASTE_ACCOUNT_TOTP_SECRET_HERE"

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

print("Calling get_available_margin_details()...\n")
try:
    response = groww.get_available_margin_details()
    print("RAW RESPONSE:")
    print(json.dumps(response, indent=2, default=str))
except Exception as e:
    print(f"get_available_margin_details() failed: {e}")
