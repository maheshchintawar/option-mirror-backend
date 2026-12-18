"""
Diagnostic: our margin calculation returned Rs.32.8L for what should be
~Rs.2L (one NIFTY lot). This tests a specific theory -- that
get_order_margin_details() might expect LOT COUNT (e.g. "1") rather
than raw quantity (e.g. "65"), unlike place_order() which definitely
uses raw quantity.

    python test_margin_quantity_diagnosis.py

Edit the details below to match a real, current, liquid contract.
"""

import json

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_A1_TOTP_TOKEN_JWT_HERE"
TOTP_SECRET = "PASTE_A1_TOTP_SECRET_HERE"

TRADING_SYMBOL = "NIFTY2691524550CE"  # EDIT to a real, current contract
LOT_SIZE = 65
EXCHANGE = "NSE"
TRANSACTION_TYPE = "SELL"
PRODUCT = "NRML"

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)


def check_margin(quantity, label):
    print(f"\n--- Trying quantity={quantity} ({label}) ---")
    try:
        response = groww.get_order_margin_details(
            segment=groww.SEGMENT_FNO,
            orders=[{
                "trading_symbol": TRADING_SYMBOL,
                "quantity": quantity,
                "transaction_type": TRANSACTION_TYPE,
                "order_type": groww.ORDER_TYPE_MARKET,
                "product": PRODUCT,
                "exchange": EXCHANGE,
                "price": 0,
            }],
        )
        print(json.dumps(response, indent=2, default=str))
    except Exception as e:
        print(f"Failed: {e}")


print("=" * 60)
print(f"Testing {TRADING_SYMBOL}, {TRANSACTION_TYPE}, expecting real margin around Rs.1-2L")
print("=" * 60)

check_margin(LOT_SIZE, "raw quantity -- what we currently send")
check_margin(1, "quantity=1 -- testing if this endpoint actually wants LOT COUNT")

print("\n" + "=" * 60)
print("Whichever number above is close to Rs.1-2L is the correct interpretation.")
print("=" * 60)
