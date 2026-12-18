"""
Calls the REAL production sizing logic (app/services/position_sizing.py
-- not a reimplementation) against your live A1 and B account data, to
preview what quantity B would get for a hypothetical A trade, WITHOUT
actually placing anything.

Run this from the backend/ folder (needs the app package importable):

    python test_capital_sizing_live.py

Edit the trade details below to whatever you're about to place on A1.
"""

import sys
sys.path.insert(0, ".")

import pyotp
from growwapi import GrowwAPI

from app.services.position_sizing import calculate_mirrored_quantity
from app.services.lot_sizes import get_lot_size

# --- A1's credentials ---
A_API_KEY = "PASTE_A1_TOTP_TOKEN_JWT_HERE"
A_TOTP_SECRET = "PASTE_A1_TOTP_SECRET_HERE"

# --- B's credentials ---
B_API_KEY = "PASTE_B_TOTP_TOKEN_JWT_HERE"
B_TOTP_SECRET = "PASTE_B_TOTP_SECRET_HERE"

# --- The hypothetical trade on A1 ---
TRADING_SYMBOL = "NIFTY2691524250CE"  # EDIT: real, current contract
QUANTITY = 65                          # EDIT: how much you're about to trade on A
TRANSACTION_TYPE = "SELL"              # BUY or SELL
PRODUCT = "NRML"
EXCHANGE = "NSE"                       # NSE for NIFTY, BSE for SENSEX

lot_size = get_lot_size(TRADING_SYMBOL)
if lot_size is None:
    print(f"Unknown lot size for {TRADING_SYMBOL} -- not NIFTY or SENSEX?")
    raise SystemExit(1)

a_totp = pyotp.TOTP(A_TOTP_SECRET).now()
a_token = GrowwAPI.get_access_token(api_key=A_API_KEY, totp=a_totp)
a_client = GrowwAPI(a_token)

b_totp = pyotp.TOTP(B_TOTP_SECRET).now()
b_token = GrowwAPI.get_access_token(api_key=B_API_KEY, totp=b_totp)
b_client = GrowwAPI(b_token)

print(f"Calculating what B would get for: {TRANSACTION_TYPE} {QUANTITY} {TRADING_SYMBOL} on A1...\n")

from app.services.position_sizing import InsufficientCapitalError

try:
    mirrored_qty, pct_used = calculate_mirrored_quantity(
        source_client=a_client,
        dest_client=b_client,
        trading_symbol=TRADING_SYMBOL,
        transaction_type=TRANSACTION_TYPE,
        product=PRODUCT,
        exchange=EXCHANGE,
        segment=a_client.SEGMENT_FNO,
        delta_qty=QUANTITY,
        lot_size=lot_size,
        already_executed=False,  # this is a preview of a trade that hasn't happened -- matches the real /sizing/preview endpoint
    )
except InsufficientCapitalError as e:
    print(f"A CANNOT afford this trade: {e}")
    raise SystemExit(0)

print("=" * 50)
print(f"This trade would use {pct_used:.2%} of A's available capital")
print(f"B would be sized to: {mirrored_qty} qty ({mirrored_qty // lot_size} lot(s) of {lot_size})")
if mirrored_qty == 0:
    print("(0 means B's capital can't support even one lot at this %)")
print("=" * 50)
