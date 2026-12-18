"""
Verifies whether get_trade_list_for_order() can fetch trades for an
order from a PREVIOUS day, or whether it shares get_order_list()'s
confirmed today-only limitation. This directly determines whether the
"mirrored P&L" feature can work for anything beyond today's trades.

Fill in a real dest_groww_order_id from a PAST trading day (not today) --
one already visible in your trade history / Groww app from an earlier
day this week.

    python test_historical_trade_lookup.py
"""

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_B_TOTP_TOKEN_JWT_HERE"
TOTP_SECRET = "PASTE_B_TOTP_SECRET_HERE"

# An order ID from a PAST day (not today) -- check your trade history
# or Groww's own order book for one.
PAST_DAY_ORDER_ID = "PASTE_A_PAST_DAY_DEST_ORDER_ID_HERE"

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

print(f"Fetching trade list for order: {PAST_DAY_ORDER_ID}")
try:
    response = groww.get_trade_list_for_order(groww_order_id=PAST_DAY_ORDER_ID, segment=groww.SEGMENT_FNO)
    print("SUCCESS -- got a response:")
    import json
    print(json.dumps(response, indent=2, default=str))
except Exception as e:
    print(f"FAILED: {type(e).__name__}: {e}")

print("\n" + "=" * 60)
print("If this succeeded with real trade data, get_trade_list_for_order")
print("works for past days -- the mirrored P&L feature is safe to trust")
print("for historical trades. If it failed or returned empty, it likely")
print("shares get_order_list's today-only limitation, and the feature")
print("needs to be redesigned.")
print("=" * 60)
