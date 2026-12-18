"""
Tests the theory that get_order_margin_details() returns margin for
your WHOLE portfolio (all currently open positions + the hypothetical
order), not the isolated incremental margin for just that one order --
which would explain why it returned Rs.32L for something that should
cost ~Rs.1-2L.

    python test_portfolio_margin_theory.py
"""

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_A1_TOTP_TOKEN_JWT_HERE"
TOTP_SECRET = "PASTE_A1_TOTP_SECRET_HERE"

TRADING_SYMBOL = "NIFTY2691524550CE"  # EDIT to match what you tested before
QUANTITY = 65
EXCHANGE = "NSE"
TRANSACTION_TYPE = "SELL"
PRODUCT = "NRML"

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

print("Step 1: current margin already in use (before this hypothetical order)...")
current = groww.get_available_margin_details()
current_fno_used = abs(current["fno_margin_details"]["net_fno_margin_used"])
print(f"  Current net_fno_margin_used: Rs.{current_fno_used:,.2f}")

print("\nStep 2: margin for the hypothetical order...")
order_margin = groww.get_order_margin_details(
    segment=groww.SEGMENT_FNO,
    orders=[{
        "trading_symbol": TRADING_SYMBOL,
        "quantity": QUANTITY,
        "transaction_type": TRANSACTION_TYPE,
        "order_type": groww.ORDER_TYPE_MARKET,
        "product": PRODUCT,
        "exchange": EXCHANGE,
        "price": 0,
    }],
)
total_requirement = order_margin["total_requirement"]
print(f"  total_requirement: Rs.{total_requirement:,.2f}")

incremental = total_requirement - current_fno_used
print("\n" + "=" * 60)
print(f"If total_requirement is PORTFOLIO-INCLUSIVE, the true incremental")
print(f"margin for just this new order = total_requirement - current usage:")
print(f"  Rs.{total_requirement:,.2f} - Rs.{current_fno_used:,.2f} = Rs.{incremental:,.2f}")
print("=" * 60)
print("\nIf that final number lands around Rs.1-2L, the portfolio theory is confirmed.")
