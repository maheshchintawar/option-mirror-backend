"""
Prints the RAW response of get_positions() for A1, so we can confirm the
actual field names Groww uses (net_quantity vs quantity, pnl vs
net_pnl, trading_symbol vs contractId, etc.) -- these are currently
inferred/guessed in app/services/positions.py, risk_monitor.py, and
reconciliation.py, and have never been checked against real data.

Run this BEFORE trusting live P&L, the risk monitor, or reconciliation
with real money:

    python test_positions_standalone.py

If you have an open position on A1 right now, this will show its real
field names directly. If you don't, it'll still confirm the call
succeeds and show an empty list, which is useful too.
"""

import json

import pyotp
from growwapi import GrowwAPI

API_KEY = "PASTE_A1_TOTP_TOKEN_JWT_HERE"       # the long eyJ... value
TOTP_SECRET = "PASTE_A1_TOTP_SECRET_HERE"      # short base32 secret

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

print("Calling get_positions_for_user(segment=FNO)...\n")
try:
    response = groww.get_positions_for_user(segment=groww.SEGMENT_FNO)
    print("RAW RESPONSE:")
    print(json.dumps(response, indent=2, default=str))

    positions = response.get("positions", response) if isinstance(response, dict) else response
    if positions:
        first = positions[0]
        exchange = first.get("exchange", "NSE")
        symbol = first.get("trading_symbol")
        exchange_symbol = f"{exchange}_{symbol}"
        print(f"\nCalling get_ltp(('{exchange_symbol}',), segment=FNO)...\n")
        try:
            ltp_response = groww.get_ltp((exchange_symbol,), segment=groww.SEGMENT_FNO)
            print("RAW LTP RESPONSE:")
            print(json.dumps(ltp_response, indent=2, default=str))
        except Exception as e:
            print(f"get_ltp() failed: {e}")
    else:
        print("\nNo open positions to test get_ltp() against.")
except Exception as e:
    print(f"get_positions_for_user() failed: {e}")
