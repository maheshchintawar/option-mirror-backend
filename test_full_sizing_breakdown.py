"""
Prints EVERY intermediate number in the capital-percentage sizing
calculation for a specific real trade, on BOTH accounts -- to find
exactly where a result of 0 lots is coming from, given B has
substantial available capital.

    python test_full_sizing_breakdown.py
"""

import pyotp
from growwapi import GrowwAPI

A_API_KEY = "PASTE_A1_TOTP_TOKEN_JWT_HERE"
A_TOTP_SECRET = "PASTE_A1_TOTP_SECRET_HERE"
B_API_KEY = "PASTE_B_TOTP_TOKEN_JWT_HERE"
B_TOTP_SECRET = "PASTE_B_TOTP_SECRET_HERE"

TRADING_SYMBOL = "NIFTY2691524050CE"  # EDIT to match the real trade
QUANTITY = 1040                       # A's real quantity for this position
TRANSACTION_TYPE = "SELL"
EXCHANGE = "NSE"
PRODUCT = "NRML"
LOT_SIZE = 65

a_totp = pyotp.TOTP(A_TOTP_SECRET).now()
a_token = GrowwAPI.get_access_token(api_key=A_API_KEY, totp=a_totp)
a_client = GrowwAPI(a_token)

b_totp = pyotp.TOTP(B_TOTP_SECRET).now()
b_token = GrowwAPI.get_access_token(api_key=B_API_KEY, totp=b_totp)
b_client = GrowwAPI(b_token)

balance_field = "option_sell_balance_available" if TRANSACTION_TYPE == "SELL" else "option_buy_balance_available"

print("=" * 60)
print("STEP 1: A's current margin state")
print("=" * 60)
a_margin = a_client.get_available_margin_details()["fno_margin_details"]
a_capital_current = a_margin[balance_field]
a_current_used = a_margin["net_fno_margin_used"]
print(f"A's {balance_field}: {a_capital_current:,.2f}")
print(f"A's net_fno_margin_used: {a_current_used:,.2f}")

print("\n" + "=" * 60)
print(f"STEP 2: margin for A's order ({TRANSACTION_TYPE} {QUANTITY} {TRADING_SYMBOL})")
print("=" * 60)
a_order_margin_response = a_client.get_order_margin_details(
    segment=a_client.SEGMENT_FNO,
    orders=[{
        "trading_symbol": TRADING_SYMBOL, "quantity": QUANTITY, "transaction_type": TRANSACTION_TYPE,
        "order_type": a_client.ORDER_TYPE_MARKET, "product": PRODUCT, "exchange": EXCHANGE, "price": 0,
    }],
)
a_total_requirement = a_order_margin_response["total_requirement"]
print(f"total_requirement (portfolio-inclusive): {a_total_requirement:,.2f}")

margin_used_a = max(a_total_requirement - abs(a_current_used), 0.0)
print(f"\n=> incremental margin_used_a = {a_total_requirement:,.2f} - {abs(a_current_used):,.2f} = {margin_used_a:,.2f}")

a_capital_before = a_capital_current + margin_used_a
pct_of_a_used = margin_used_a / a_capital_before if a_capital_before > 0 else 0
print(f"=> a_capital_before = {a_capital_current:,.2f} + {margin_used_a:,.2f} = {a_capital_before:,.2f}")
print(f"=> pct_of_a_used = {margin_used_a:,.2f} / {a_capital_before:,.2f} = {pct_of_a_used:.4%}")

print("\n" + "=" * 60)
print("STEP 3: B's current margin state")
print("=" * 60)
b_margin = b_client.get_available_margin_details()["fno_margin_details"]
b_capital_current = b_margin[balance_field]
b_current_used = b_margin["net_fno_margin_used"]
print(f"B's {balance_field}: {b_capital_current:,.2f}")
print(f"B's net_fno_margin_used: {b_current_used:,.2f}")

target_capital_b = pct_of_a_used * b_capital_current
print(f"\n=> target_capital_b = {pct_of_a_used:.4%} * {b_capital_current:,.2f} = {target_capital_b:,.2f}")

print("\n" + "=" * 60)
print(f"STEP 4: margin for ONE LOT on B ({LOT_SIZE} qty)")
print("=" * 60)
b_order_margin_response = b_client.get_order_margin_details(
    segment=b_client.SEGMENT_FNO,
    orders=[{
        "trading_symbol": TRADING_SYMBOL, "quantity": LOT_SIZE, "transaction_type": TRANSACTION_TYPE,
        "order_type": b_client.ORDER_TYPE_MARKET, "product": PRODUCT, "exchange": EXCHANGE, "price": 0,
    }],
)
b_total_requirement = b_order_margin_response["total_requirement"]
print(f"total_requirement (portfolio-inclusive): {b_total_requirement:,.2f}")

margin_per_lot_b = max(b_total_requirement - abs(b_current_used), 0.0)
print(f"\n=> incremental margin_per_lot_b = {b_total_requirement:,.2f} - {abs(b_current_used):,.2f} = {margin_per_lot_b:,.2f}")

print("\n" + "=" * 60)
print("FINAL: how many lots?")
print("=" * 60)
if margin_per_lot_b > 0:
    num_lots = int(target_capital_b // margin_per_lot_b)
    print(f"num_lots = floor({target_capital_b:,.2f} / {margin_per_lot_b:,.2f}) = {num_lots}")
    print(f"mirrored_qty = {num_lots * LOT_SIZE}")
else:
    print("margin_per_lot_b came out to 0 or negative -- can't safely size (this is the safety-guard path).")
print("=" * 60)
