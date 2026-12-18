"""
Tests placing ONE real order on Account B, using the exact same contract
that was just observed live on A1 (SENSEX2691076000CE, BSE, NRML) --
so this test mirrors the real trade currently in play.

SAFETY: this places a REAL order with REAL money if you flip
CONFIRM_PLACE_ORDER to True below. It prints the order details and
waits for Enter before actually sending it, as one more manual check.

    python test_place_order_B.py
"""

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_B_TOTP_TOKEN_JWT_HERE"        # Account B's long eyJ... value
TOTP_SECRET = "PASTE_B_TOTP_SECRET_HERE"       # Account B's short base32 secret

# --- Matches the real contract seen live on A1 just now ---
TRADING_SYMBOL = "SENSEX2691076000CE"
EXCHANGE = "BSE"
QUANTITY = 20            # one SENSEX lot (per lot_sizes.py)
TRANSACTION_TYPE = "BUY"  # matches A1's real trade direction
PRODUCT = "NRML"

# Must be manually flipped to True -- this script does NOT fire by default.
CONFIRM_PLACE_ORDER = False

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

print("=" * 60)
print("ABOUT TO PLACE A REAL LIVE ORDER ON ACCOUNT B:")
print(f"  Symbol:   {TRADING_SYMBOL}")
print(f"  Exchange: {EXCHANGE}")
print(f"  Qty:      {QUANTITY}")
print(f"  Side:     {TRANSACTION_TYPE}")
print(f"  Product:  {PRODUCT}")
print(f"  Type:     MARKET")
print("=" * 60)

if not CONFIRM_PLACE_ORDER:
    print("\nCONFIRM_PLACE_ORDER is False -- stopping here. Edit the script")
    print("to set it to True once you're sure the details above are correct.")
    raise SystemExit(0)

input("\nPress Enter to actually send this order, or Ctrl+C to abort...")

try:
    response = groww.place_order(
        trading_symbol=TRADING_SYMBOL,
        quantity=QUANTITY,
        validity=groww.VALIDITY_DAY,
        exchange=EXCHANGE,
        segment=groww.SEGMENT_FNO,
        product=PRODUCT,
        order_type=groww.ORDER_TYPE_MARKET,
        transaction_type=TRANSACTION_TYPE,
    )
    print("\nORDER RESPONSE:")
    print(response)
except Exception as e:
    print(f"\nORDER FAILED: {e}")
    print("\nThis is genuinely useful either way -- paste this exact error")
    print("back so we know precisely what place_order() rejects, if anything.")

print("\nCheck the Groww app for Account B to confirm this order directly.")
