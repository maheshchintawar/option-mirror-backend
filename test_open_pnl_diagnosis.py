"""
Shows exactly what feeds the OPEN/unrealized P&L calculation for each
currently-open position on B -- Groww's reported net_price, the live
LTP we fetch, and the resulting unrealized P&L per position. Fully
standalone, no app imports needed.

    python test_open_pnl_diagnosis.py
"""

import json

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
print("STEP 1: Raw get_positions_for_user() response")
print("=" * 60)
response = groww.get_positions_for_user(segment=groww.SEGMENT_FNO)
print(json.dumps(response, indent=2, default=str))

positions = response.get("positions", response) if isinstance(response, dict) else response

print("\n" + "=" * 60)
print("STEP 2: Per-position unrealized P&L calculation")
print("=" * 60)

total_unrealized = 0.0
total_realised_from_groww = 0.0

for p in positions or []:
    qty = int(_get(p, "quantity", "net_quantity", default=0) or 0)
    if qty == 0:
        continue

    symbol = _get(p, "trading_symbol", "contractId")
    net_price = float(_get(p, "net_price", default=0) or 0)
    realised = float(_get(p, "realised_pnl", default=0) or 0)
    exchange = _get(p, "exchange", default="NSE")

    ltp_key = f"{exchange}_{symbol}"
    try:
        ltp_response = groww.get_ltp(exchange_trading_symbols=(ltp_key,), segment=groww.SEGMENT_FNO)
        ltp = ltp_response.get(ltp_key)
    except Exception as e:
        ltp = None
        print(f"\n{symbol}: get_ltp FAILED for key '{ltp_key}': {e}")

    print(f"\n{symbol}: qty={qty}, net_price(Groww's own avg entry)={net_price}, realised_pnl(Groww)={realised}, LTP={ltp}")

    if ltp is not None:
        unrealized = (ltp - net_price) * qty
        print(f"  unrealized = ({ltp} - {net_price}) * {qty} = {unrealized:.2f}")
        total_unrealized += unrealized
    else:
        print("  SKIPPED -- no LTP available")

    total_realised_from_groww += realised

print(f"\n\nTotal unrealized (open positions): {total_unrealized:.2f}")
print(f"Total realised_pnl as reported by Groww's OWN positions endpoint: {total_realised_from_groww:.2f}")
print("(the second number should normally be 0 -- Groww only reports realised_pnl as 0 for open positions, per earlier findings)")
