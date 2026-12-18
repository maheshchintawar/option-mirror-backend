"""
NIFTY2691524500CE is confirmed (via get_positions_for_user) to be fully
closed with a real Rs.1040 realized gain -- but our order-list fetch
only found 2 BUY orders for it (both opening), no exits at all. This
tries several variations to find out why the closing orders are
missing from get_order_list()'s response.

    python test_missing_orders.py
"""

import json

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_B_TOTP_TOKEN_JWT_HERE"
TOTP_SECRET = "PASTE_B_TOTP_SECRET_HERE"

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

print("=" * 60)
print("TEST 1: Much larger page_size in one call (rule out a pagination boundary issue)")
print("=" * 60)
response = groww.get_order_list(segment=groww.SEGMENT_FNO, page=0, page_size=200)
orders = response.get("order_list", response) if isinstance(response, dict) else response
print(f"Total orders returned: {len(orders) if orders else 0}")
nifty500_orders = [o for o in (orders or []) if "24500" in str(o.get("trading_symbol", ""))]
print(f"Orders matching NIFTY24500CE: {len(nifty500_orders)}")
for o in nifty500_orders:
    print(f"  {o.get('transaction_type')} {o.get('filled_quantity')} @ {o.get('average_fill_price')} -- {o.get('created_at')}")

print("\n" + "=" * 60)
print("TEST 2: Without the segment filter at all")
print("=" * 60)
try:
    response2 = groww.get_order_list(page=0, page_size=200)
    orders2 = response2.get("order_list", response2) if isinstance(response2, dict) else response2
    print(f"Total orders returned: {len(orders2) if orders2 else 0}")
    nifty500_orders2 = [o for o in (orders2 or []) if "24500" in str(o.get("trading_symbol", ""))]
    print(f"Orders matching NIFTY24500CE: {len(nifty500_orders2)}")
    for o in nifty500_orders2:
        print(f"  {o.get('transaction_type')} {o.get('filled_quantity')} @ {o.get('average_fill_price')} -- {o.get('created_at')}")
except Exception as e:
    print(f"Failed: {e}")

print("\n" + "=" * 60)
print("TEST 3: get_trade_list_for_order for the two KNOWN NIFTY24500CE order IDs")
print("(this shows FILLS for those specific orders -- not the missing ones, but confirms the API works)")
print("=" * 60)
known_order_ids = []
for o in nifty500_orders:
    known_order_ids.append(o.get("groww_order_id"))
for oid in known_order_ids:
    try:
        trades = groww.get_trade_list_for_order(groww_order_id=oid, segment=groww.SEGMENT_FNO)
        print(f"\nOrder {oid}:")
        print(json.dumps(trades, indent=2, default=str))
    except Exception as e:
        print(f"\nOrder {oid}: failed -- {e}")

print("\n" + "=" * 60)
print("TEST 4: Full raw order list, ALL symbols, for manual inspection")
print("=" * 60)
print(json.dumps(orders, indent=2, default=str))
