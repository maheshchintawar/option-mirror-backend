"""
Shows EVERY step of today's realized P&L calculation for Account B, so
we can see exactly where it diverges from the real number -- rather
than guessing at what's wrong. Fully standalone -- no app imports
needed (fixed after the first version accidentally required sqlalchemy).

    python test_pnl_diagnosis.py
"""

import json
from datetime import date, datetime

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_B_TOTP_TOKEN_JWT_HERE"
TOTP_SECRET = "PASTE_B_TOTP_SECRET_HERE"


def _get(d, *keys, default=None):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

print("=" * 60)
print("STEP 1: Fetching ALL orders (paginated)")
print("=" * 60)
all_orders = []
page = 0
while True:
    response = groww.get_order_list(segment=groww.SEGMENT_FNO, page=page, page_size=25)
    orders = response.get("order_list", response) if isinstance(response, dict) else response
    if not orders:
        break
    all_orders.extend(orders)
    if len(orders) < 25:
        break
    page += 1
    if page > 10:
        break

print(f"Total orders fetched across all pages: {len(all_orders)}\n")

today = date.today()
print("=" * 60)
print(f"STEP 2: Every order, extracted fields, and whether it counts as TODAY ({today.isoformat()})")
print("=" * 60)

today_orders = []
for i, order in enumerate(all_orders):
    symbol = _get(order, "trading_symbol", "contractId")
    status_val = _get(order, "order_status", "orderStatus", default="")
    qty = _get(order, "filled_quantity", "filledQty", "quantity", default=None)
    price = _get(order, "average_fill_price", "avgFillPrice", "price", default=None)
    txn = _get(order, "transaction_type", "transactionType", default=None)
    ts = _get(order, "created_at", "order_timestamp", "exchange_time", "trade_date", "created_time", "timestamp", "order_date", default=None)

    is_today = False
    if ts:
        try:
            order_date = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).date()
            is_today = order_date == today
        except (ValueError, AttributeError):
            pass

    is_executed = str(status_val).upper() in ("EXECUTED", "COMPLETE", "FILLED")
    counts = is_today and is_executed

    if counts:
        today_orders.append(order)

    print(f"Order {i}: symbol={symbol}, status={status_val}, qty={qty}, price={price}, txn={txn}, ts={ts}, COUNTS={counts}")

print(f"\nOrders counted as today+executed: {len(today_orders)}")

print("\n" + "=" * 60)
print("STEP 3: Manual realized P&L reconstruction (average-cost matching), symbol by symbol")
print("=" * 60)

by_symbol = {}
for order in today_orders:
    symbol = _get(order, "trading_symbol", "contractId")
    by_symbol.setdefault(symbol, []).append(order)

grand_total = 0.0
for symbol, orders in by_symbol.items():
    orders.sort(key=lambda o: _get(o, "created_at", "order_timestamp", "exchange_time", "trade_date", "created_time", "timestamp", "order_date", default=""))
    print(f"\n--- {symbol} ({len(orders)} orders, chronological) ---")

    running_qty = 0
    running_avg_price = 0.0
    realized = 0.0

    for order in orders:
        qty = int(_get(order, "filled_quantity", "filledQty", "quantity", default=0) or 0)
        price = float(_get(order, "average_fill_price", "avgFillPrice", "price", default=0) or 0)
        txn_type = str(_get(order, "transaction_type", "transactionType", default="")).upper()
        signed_qty = qty if txn_type == "BUY" else -qty

        print(f"  {txn_type} {qty} @ {price} -- running_qty before: {running_qty}, avg_price before: {running_avg_price:.4f}")

        if running_qty == 0 or (running_qty > 0) == (signed_qty > 0):
            new_total_qty = running_qty + signed_qty
            if new_total_qty != 0:
                running_avg_price = ((running_avg_price * abs(running_qty)) + (price * abs(signed_qty))) / abs(new_total_qty)
            running_qty = new_total_qty
            print(f"    -> ENTRY. running_qty after: {running_qty}, avg_price after: {running_avg_price:.4f}")
        else:
            closing_qty = min(abs(signed_qty), abs(running_qty))
            if running_qty > 0:
                this_realized = (price - running_avg_price) * closing_qty
            else:
                this_realized = (running_avg_price - price) * closing_qty
            realized += this_realized
            print(f"    -> EXIT. closing_qty={closing_qty}, realized this fill: {this_realized:.2f}")

            if abs(signed_qty) > abs(running_qty):
                leftover_signed_qty = signed_qty + running_qty
                running_qty = leftover_signed_qty
                running_avg_price = price
                print(f"    -> crosses zero, new position: {running_qty} @ {running_avg_price}")
            else:
                running_qty = running_qty + signed_qty
                print(f"    -> running_qty after: {running_qty}")

    print(f"  SYMBOL TOTAL realized: {realized:.2f} (final running_qty: {running_qty})")
    grand_total += realized

print(f"\n\nGRAND TOTAL realized P&L: {grand_total:.2f}")
print("Compare this against the real 1043.25 you mentioned.")
