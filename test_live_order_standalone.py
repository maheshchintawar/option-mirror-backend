"""
Tests placing ONE real live order on Account B in isolation -- separate
from the full engine, so you can verify live order placement actually
works (now that static IP is whitelisted) without trusting the whole
automated pipeline on the first attempt.

SAFETY: this will place a REAL order with REAL money if you flip
CONFIRM_PLACE_ORDER to True below. Read the order details printed before
it fires -- it prints them and waits for you to press Enter before
actually sending the order, as one more manual check.

Run this only AFTER test_positions_standalone.py has succeeded, and only
after you've whitelisted the static IP on Groww's dashboard for Account
B specifically.

    python test_live_order_standalone.py
"""

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_B_TOTP_TOKEN_JWT_HERE"        # Account B's long eyJ... value
TOTP_SECRET = "PASTE_B_TOTP_SECRET_HERE"       # Account B's short base32 secret

# --- Order details -- edit these to a real, liquid, small-lot contract ---
TRADING_SYMBOL = "NIFTY2522025400CE"  # EDIT: use a real, current, liquid contract
QUANTITY = 65                          # EDIT: one lot size for whatever underlying you use
TRANSACTION_TYPE = "BUY"               # BUY or SELL

# Must be manually flipped to True -- the whole point of this script is
# that it does NOT fire by default.
CONFIRM_PLACE_ORDER = False

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

print("=" * 60)
print("ABOUT TO PLACE A REAL LIVE ORDER:")
print(f"  Symbol:  {TRADING_SYMBOL}")
print(f"  Qty:     {QUANTITY}")
print(f"  Side:    {TRANSACTION_TYPE}")
print(f"  Type:    MARKET")
print("=" * 60)

if not CONFIRM_PLACE_ORDER:
    print("\nCONFIRM_PLACE_ORDER is False -- stopping here. Edit the script")
    print("to set it to True once you're sure the details above are correct.")
    raise SystemExit(0)

input("\nPress Enter to actually send this order, or Ctrl+C to abort...")

response = groww.place_order(
    trading_symbol=TRADING_SYMBOL,
    quantity=QUANTITY,
    validity=groww.VALIDITY_DAY,
    exchange=groww.EXCHANGE_NSE,
    segment=groww.SEGMENT_FNO,
    product=groww.PRODUCT_NRML if hasattr(groww, "PRODUCT_NRML") else "NRML",
    order_type=groww.ORDER_TYPE_MARKET,
    transaction_type=TRANSACTION_TYPE,
)

print("\nORDER RESPONSE:")
print(response)
print("\nCheck the Groww app to confirm this order and its status directly.")
