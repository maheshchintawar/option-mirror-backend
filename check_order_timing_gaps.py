"""
Checks orders for ONE specific date (Groww's order-list API appears to
only return the current trading day's orders, with no date-range
parameter -- confirmed via testing on a market holiday, which returned
zero orders even before any date filtering ran). So this is designed
to be run FRESH on each real trading day, with TARGET_DATE changed
before each run, rather than pulling multi-day history in one shot.

Groups orders by trading_symbol (same strike), and shows the time gap
between consecutive orders on the same symbol -- purely for gathering
real data on how close together related fills tend to land, to inform
the watchdog debounce window design (0.5s / 2s hard cap). Doesn't place
or change anything.

Works for either account -- just paste in whichever account's
credentials you want to check.

    python check_order_timing_gaps.py
"""

from datetime import date, datetime

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_TOTP_TOKEN_JWT_HERE"
TOTP_SECRET = "PASTE_TOTP_SECRET_HERE"

TARGET_DATE = date(2026, 9, 11)  # change this before each run


def _get(d, *keys, default=None):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

print(f"Fetching orders for {TARGET_DATE.isoformat()}...")

all_orders = []
page = 0
while True:
    response = groww.get_order_list(segment=groww.SEGMENT_FNO, page=page, page_size=100)
    orders = response.get("order_list", response) if isinstance(response, dict) else response
    if not orders:
        break
    all_orders.extend(orders)
    if len(orders) < 100:
        break
    page += 1
    if page > 20:
        break

print(f"Total orders fetched: {len(all_orders)}")

target_day_orders = []
for order in all_orders:
    status_val = str(_get(order, "order_status", "orderStatus", default="")).upper()
    if status_val not in ("EXECUTED", "COMPLETE", "FILLED"):
        continue
    ts = _get(order, "created_at", "exchange_time", "trade_date", default=None)
    if not ts:
        continue
    try:
        order_dt = datetime.fromisoformat(str(ts).replace("Z", ""))
    except ValueError:
        continue
    if order_dt.date() == TARGET_DATE:
        target_day_orders.append((order_dt, order))

print(f"Orders on {TARGET_DATE.isoformat()}: {len(target_day_orders)}\n")

by_symbol = {}
for order_dt, order in target_day_orders:
    symbol = _get(order, "trading_symbol", "contractId")
    by_symbol.setdefault(symbol, []).append((order_dt, order))

print("=" * 70)
print("BURSTS OF RELATED ORDERS ON THE SAME SYMBOL")
print("(a new burst starts whenever the gap to the previous order on")
print(" that symbol exceeds 5 seconds -- so anything further apart is")
print(" correctly treated as unrelated, not part of the same batch)")
print("=" * 70)

BURST_GAP_THRESHOLD_SECONDS = 5  # anything closer together than this is treated as "the same batch"

within_burst_gaps = []
for symbol, entries in by_symbol.items():
    entries.sort(key=lambda x: x[0])
    if len(entries) < 2:
        continue

    # Split into bursts first.
    bursts = [[entries[0]]]
    for i in range(1, len(entries)):
        gap = (entries[i][0] - entries[i - 1][0]).total_seconds()
        if gap <= BURST_GAP_THRESHOLD_SECONDS:
            bursts[-1].append(entries[i])
        else:
            bursts.append([entries[i]])

    print(f"\n--- {symbol} ({len(entries)} orders, {len(bursts)} separate burst(s)) ---")
    for burst_num, burst in enumerate(bursts, 1):
        print(f"  Burst {burst_num}: {len(burst)} order(s)")
        for i, (order_dt, order) in enumerate(burst):
            qty = _get(order, "filled_quantity", "filledQty", "quantity", default="?")
            txn = _get(order, "transaction_type", "transactionType", default="?")
            if i == 0:
                print(f"    {order_dt.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}  {txn} {qty}")
            else:
                gap = (order_dt - burst[i - 1][0]).total_seconds()
                within_burst_gaps.append(gap)
                flag = "  <-- within 0.5s" if gap <= 0.5 else ("  <-- within 2s" if gap <= 2 else "")
                print(f"    {order_dt.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}  {txn} {qty}   (+{gap:.2f}s){flag}")

print("\n" + "=" * 70)
print("SUMMARY (within-burst gaps only -- unrelated later re-entries excluded)")
print("=" * 70)
if within_burst_gaps:
    within_half_sec = sum(1 for g in within_burst_gaps if g <= 0.5)
    within_2_sec = sum(1 for g in within_burst_gaps if g <= 2)
    print(f"Total within-burst gaps measured: {len(within_burst_gaps)}")
    print(f"Within 0.5s: {within_half_sec} ({100*within_half_sec/len(within_burst_gaps):.1f}%)")
    print(f"Within 2s:   {within_2_sec} ({100*within_2_sec/len(within_burst_gaps):.1f}%)")
    print(f"Min gap: {min(within_burst_gaps):.2f}s, Max gap: {max(within_burst_gaps):.2f}s, Median: {sorted(within_burst_gaps)[len(within_burst_gaps)//2]:.2f}s")
else:
    print("No symbol had more than one order within a single burst (i.e. every same-symbol order on this date was more than 5s apart from the last) -- nothing to measure.")
