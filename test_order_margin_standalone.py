"""
Discovers the real signature and response shape of
get_order_margin_details() -- needed to build automatic per-trade
capital-percentage sizing (matching what % of A's capital a trade used,
then deploying that same % of B's capital).

Run this against EITHER account's credentials (doesn't place any real
order -- this just calculates required margin for a hypothetical one):

    python test_order_margin_standalone.py

First prints the method's signature/docstring (no network call), then
attempts an actual call using the details below -- edit them to match
a real, current contract before running.
"""

import inspect

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_ACCOUNT_TOTP_TOKEN_JWT_HERE"
TOTP_SECRET = "PASTE_ACCOUNT_TOTP_SECRET_HERE"

# Edit to a real, current contract and a realistic quantity for that account
TRADING_SYMBOL = "NIFTY2691524250CE"
EXCHANGE = "NSE"
QUANTITY = 65
TRANSACTION_TYPE = "SELL"  # writing/selling, per the actual strategy
PRODUCT = "NRML"

print("=" * 60)
print("STEP 1: Inspecting get_order_margin_details' signature")
print("=" * 60)
try:
    print(inspect.signature(GrowwAPI.get_order_margin_details))
except Exception as e:
    print(f"Could not get signature: {e}")

print("\nDocstring:")
print(GrowwAPI.get_order_margin_details.__doc__ or "(no docstring)")

print("\n" + "=" * 60)
print("STEP 2: Attempting an actual call")
print("=" * 60)

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

# Best-guess call based on place_order's parameter pattern -- if this
# errors with a TypeError about unexpected/missing arguments, the error
# message itself will show the real required parameter names.
try:
    response = groww.get_order_margin_details(
        trading_symbol=TRADING_SYMBOL,
        quantity=QUANTITY,
        transaction_type=TRANSACTION_TYPE,
        order_type=groww.ORDER_TYPE_MARKET,
        product=PRODUCT,
        exchange=EXCHANGE,
        segment=groww.SEGMENT_FNO,
    )
    print("RAW RESPONSE:")
    import json
    print(json.dumps(response, indent=2, default=str))
except Exception as e:
    print(f"Call failed: {e}")
    print("\nIf this is a TypeError about arguments, it should reveal the")
    print("real parameter names/requirements directly in the message above.")
