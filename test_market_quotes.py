"""
Standalone diagnostic v3 -- final check before wiring the real endpoint.

Confirmed already (from v2's real output):
  - Spot quotes: get_quote(trading_symbol="NIFTY"/"BANKNIFTY"/"SENSEX",
    exchange=NSE/NSE/BSE, segment=CASH) all work.
  - Current NIFTY future: NSE-NIFTY-29Sep26-FUT (expiry 2026-09-29)
  - Current SENSEX future: BSE-SENSEX-29Oct26-FUT (expiry 2026-10-29)

Still unconfirmed: does get_quote/get_ltp accept that exact string (as
returned by get_contracts, with the "NSE-"/"BSE-" prefix baked in) as
trading_symbol? Real filled orders use a different format entirely
(e.g. "NIFTY2691524100CE", no exchange prefix) -- so this is a real
open question, not a safe assumption.

Fill in Account B's credentials, run, send back the output.
"""

import pyotp
from growwapi import GrowwAPI

API_KEY = "eyJraWQiOiJaTUtjVXciLCJhbGciOiJFUzI1NiJ9.eyJleHAiOjI1Nzc1MzkwNDcsImlhdCI6MTc4OTEzOTA0NywibmJmIjoxNzg5MTM5MDQ3LCJzdWIiOiJ7XCJ0b2tlblJlZklkXCI6XCIzNzVmYjFhNy0yMzVlLTRlN2UtYTVjOC05MTA4M2JlMzQxMDNcIixcInZlbmRvckludGVncmF0aW9uS2V5XCI6XCJlMzFmZjIzYjA4NmI0MDZjODg3NGIyZjZkODQ5NTMxM1wiLFwidXNlckFjY291bnRJZFwiOlwiYThhY2U1ZDItNzdlYi00ZTUyLWE1MmYtZmI4ZGU2NzRkNWU2XCIsXCJkZXZpY2VJZFwiOlwiYWE5Y2EyZDMtMjE0YS01MWNiLTljNDQtMzJkZmQ4YTA0ODZkXCIsXCJzZXNzaW9uSWRcIjpcIjI0NzYxZGE3LTBhYTEtNGU1YS1iYTRmLWFmMzM0NmI4OTllN1wiLFwiYWRkaXRpb25hbERhdGFcIjpcIno1NC9NZzltdjE2WXdmb0gvS0EwYk5OZmsrYUhKbTZmcjFaUmRJTGRCeTVSTkczdTlLa2pWZDNoWjU1ZStNZERhWXBOVi9UOUxIRmtQejFFQisybTdRPT1cIixcInJvbGVcIjpcImF1dGgtdG90cFwiLFwic291cmNlSXBBZGRyZXNzXCI6XCIyNDAyOmUyODA6M2UzODoyNzE6MWMwOTo4ZmU2OmY4NDA6ZGU4NywxNzIuNjkuODcuNjksMzUuMjQxLjIzLjEyM1wiLFwidHdvRmFFeHBpcnlUc1wiOjI1Nzc1MzkwNDc5MTIsXCJ2ZW5kb3JOYW1lXCI6XCJncm93d0FwaVwifSIsImlzcyI6ImFwZXgtYXV0aC1wcm9kLWFwcCJ9.WJxOwp2sMnmoDAOzxxNBJAkSGCzccKzdjYpgO4VE1-wIMNOJd9wEC-iX-Ss5GdQoXdKOD_6x9zAJh8JxgQvQ6g"
TOTP_SECRET = "RZQ6HRI7BQP3ND5QJDZVCKD3PRJ4J56F"

def connect():
    totp_code = pyotp.TOTP(TOTP_SECRET).now()
    token_resp = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp_code)
    access_token = token_resp["token"] if isinstance(token_resp, dict) and "token" in token_resp else token_resp
    return GrowwAPI(access_token)


def safe_call(label, fn):
    print(f"\n{'='*70}\n{label}\n{'='*70}")
    try:
        result = fn()
        print(result)
        return result
    except Exception as e:
        print(f"FAILED: {type(e).__name__}: {e}")
        return None


def main():
    client = connect()

    # Try the exact strings get_contracts gave us, as-is, against get_quote.
    candidates = [
        ("NSE-NIFTY-29Sep26-FUT", client.EXCHANGE_NSE, "NIFTY future, exact get_contracts string"),
        ("BSE-SENSEX-29Oct26-FUT", client.EXCHANGE_BSE, "SENSEX future, exact get_contracts string"),
    ]
    for symbol, exchange, label in candidates:
        safe_call(
            f"get_quote: {label} (trading_symbol={symbol!r}, exchange={exchange}, segment=FNO)",
            lambda s=symbol, e=exchange: client.get_quote(
                trading_symbol=s, exchange=e, segment=client.SEGMENT_FNO
            ),
        )

    # Also try get_ltp with the same strings, in case get_quote and get_ltp
    # expect different formats.
    safe_call(
        "get_ltp: both futures, batch call",
        lambda: client.get_ltp(
            exchange_trading_symbols=("NSE_NSE-NIFTY-29Sep26-FUT", "BSE_BSE-SENSEX-29Oct26-FUT"),
            segment=client.SEGMENT_FNO,
        ),
    )

    # If the exact string fails, try common alternate formats people expect
    # (no exchange prefix, different date casing) just in case.
    alt_candidates = [
        ("NIFTY-29Sep26-FUT", client.EXCHANGE_NSE, "NIFTY future, no exchange prefix"),
        ("NIFTYSEPFUT", client.EXCHANGE_NSE, "NIFTY future, compact SEP style"),
        ("SENSEX-29Oct26-FUT", client.EXCHANGE_BSE, "SENSEX future, no exchange prefix"),
    ]
    for symbol, exchange, label in alt_candidates:
        safe_call(
            f"get_quote: {label} (trading_symbol={symbol!r})",
            lambda s=symbol, e=exchange: client.get_quote(
                trading_symbol=s, exchange=e, segment=client.SEGMENT_FNO
            ),
        )

    print("\n\nDONE. Send back everything above -- whichever call(s) succeeded")
    print("tell us the exact trading_symbol format get_quote needs for futures.")


if __name__ == "__main__":
    main()