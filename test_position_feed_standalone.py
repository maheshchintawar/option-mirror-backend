"""
Verifies whether get_trade_list_for_order() can fetch trades for an
order from a PREVIOUS day, or whether it shares get_order_list()'s
confirmed today-only limitation. This directly determines whether the
"mirrored P&L" feature can work for anything beyond today's trades.

Fill in a real dest_groww_order_id from a PAST trading day (not today) --
one already visible in your trade history / Groww app from an earlier
day this week.

    python test_historical_trade_lookup.py
"""

import pyotp
from growwapi import GrowwAPI

API_KEY = "eyJraWQiOiJaTUtjVXciLCJhbGciOiJFUzI1NiJ9.eyJleHAiOjI1Nzc1MzkwNDcsImlhdCI6MTc4OTEzOTA0NywibmJmIjoxNzg5MTM5MDQ3LCJzdWIiOiJ7XCJ0b2tlblJlZklkXCI6XCIzNzVmYjFhNy0yMzVlLTRlN2UtYTVjOC05MTA4M2JlMzQxMDNcIixcInZlbmRvckludGVncmF0aW9uS2V5XCI6XCJlMzFmZjIzYjA4NmI0MDZjODg3NGIyZjZkODQ5NTMxM1wiLFwidXNlckFjY291bnRJZFwiOlwiYThhY2U1ZDItNzdlYi00ZTUyLWE1MmYtZmI4ZGU2NzRkNWU2XCIsXCJkZXZpY2VJZFwiOlwiYWE5Y2EyZDMtMjE0YS01MWNiLTljNDQtMzJkZmQ4YTA0ODZkXCIsXCJzZXNzaW9uSWRcIjpcIjI0NzYxZGE3LTBhYTEtNGU1YS1iYTRmLWFmMzM0NmI4OTllN1wiLFwiYWRkaXRpb25hbERhdGFcIjpcIno1NC9NZzltdjE2WXdmb0gvS0EwYk5OZmsrYUhKbTZmcjFaUmRJTGRCeTVSTkczdTlLa2pWZDNoWjU1ZStNZERhWXBOVi9UOUxIRmtQejFFQisybTdRPT1cIixcInJvbGVcIjpcImF1dGgtdG90cFwiLFwic291cmNlSXBBZGRyZXNzXCI6XCIyNDAyOmUyODA6M2UzODoyNzE6MWMwOTo4ZmU2OmY4NDA6ZGU4NywxNzIuNjkuODcuNjksMzUuMjQxLjIzLjEyM1wiLFwidHdvRmFFeHBpcnlUc1wiOjI1Nzc1MzkwNDc5MTIsXCJ2ZW5kb3JOYW1lXCI6XCJncm93d0FwaVwifSIsImlzcyI6ImFwZXgtYXV0aC1wcm9kLWFwcCJ9.WJxOwp2sMnmoDAOzxxNBJAkSGCzccKzdjYpgO4VE1-wIMNOJd9wEC-iX-Ss5GdQoXdKOD_6x9zAJh8JxgQvQ6g"
TOTP_SECRET = "RZQ6HRI7BQP3ND5QJDZVCKD3PRJ4J56F"

# An order ID from a PAST day (not today) -- check your trade history
# or Groww's own order book for one.
PAST_DAY_ORDER_ID = "1789011900002247296"

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

print(f"Fetching trade list for order: {PAST_DAY_ORDER_ID}")
try:
    response = groww.get_trade_list_for_order(groww_order_id=PAST_DAY_ORDER_ID, segment=groww.SEGMENT_FNO)
    print("SUCCESS -- got a response:")
    import json
    print(json.dumps(response, indent=2, default=str))
except Exception as e:
    print(f"FAILED: {type(e).__name__}: {e}")

print("\n" + "=" * 60)
print("If this succeeded with real trade data, get_trade_list_for_order")
print("works for past days -- the mirrored P&L feature is safe to trust")
print("for historical trades. If it failed or returned empty, it likely")
print("shares get_order_list's today-only limitation, and the feature")
print("needs to be redesigned.")
print("=" * 60)