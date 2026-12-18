"""
Standalone test script -- verifies the reconciliation correction-quantity
calculation directly against REAL account data, before wiring anything
into the main app. Run this on your own machine (it needs real network
access to Groww's API, which the assistant's own sandbox does not have).

WHY THIS EXISTS: several rounds of shipping a "fix" straight into the app,
then discovering via your real numbers that it was still wrong, wasted a
lot of back-and-forth today. This script lets us settle on the right
answer FIRST, against real data, before touching reconciliation.py again.

SETUP:
    pip install growwapi pyotp

    Fill in the four values below (A_API_KEY, A_TOTP_SECRET, B_API_KEY,
    B_TOTP_SECRET) with your real credentials before running.

    ** DO NOT share, commit, or upload this file once filled in -- it
    will contain real account credentials. Delete it or clear the
    values back out when you're done testing. **

    (Groww's own naming is confusing here: the "api_key" parameter in the
    TOTP auth flow is actually what Groww's dashboard calls the "TOTP
    key", not a separate API key. api_secret is not used by this flow at
    all -- only totp_secret and the TOTP key matter.)

USAGE:
    python test_correction_calc.py NIFTY26SEP23950CE NIFTY26SEP21950PE

    Pass the trading symbols of the matched group you want to check
    (must share the same |quantity|, direction, and lot size on A --
    the same grouping rule reconciliation itself uses). For a
    single-symbol check, just pass one symbol.
"""
import sys
import pyotp
from growwapi import GrowwAPI

# ============================================================
# FILL THESE IN with your real credentials before running.
# DO NOT share or commit this file once filled in.
# ============================================================
B_API_KEY = "eyJraWQiOiJaTUtjVXciLCJhbGciOiJFUzI1NiJ9.eyJleHAiOjI1Nzc1MzkwNDcsImlhdCI6MTc4OTEzOTA0NywibmJmIjoxNzg5MTM5MDQ3LCJzdWIiOiJ7XCJ0b2tlblJlZklkXCI6XCIzNzVmYjFhNy0yMzVlLTRlN2UtYTVjOC05MTA4M2JlMzQxMDNcIixcInZlbmRvckludGVncmF0aW9uS2V5XCI6XCJlMzFmZjIzYjA4NmI0MDZjODg3NGIyZjZkODQ5NTMxM1wiLFwidXNlckFjY291bnRJZFwiOlwiYThhY2U1ZDItNzdlYi00ZTUyLWE1MmYtZmI4ZGU2NzRkNWU2XCIsXCJkZXZpY2VJZFwiOlwiYWE5Y2EyZDMtMjE0YS01MWNiLTljNDQtMzJkZmQ4YTA0ODZkXCIsXCJzZXNzaW9uSWRcIjpcIjI0NzYxZGE3LTBhYTEtNGU1YS1iYTRmLWFmMzM0NmI4OTllN1wiLFwiYWRkaXRpb25hbERhdGFcIjpcIno1NC9NZzltdjE2WXdmb0gvS0EwYk5OZmsrYUhKbTZmcjFaUmRJTGRCeTVSTkczdTlLa2pWZDNoWjU1ZStNZERhWXBOVi9UOUxIRmtQejFFQisybTdRPT1cIixcInJvbGVcIjpcImF1dGgtdG90cFwiLFwic291cmNlSXBBZGRyZXNzXCI6XCIyNDAyOmUyODA6M2UzODoyNzE6MWMwOTo4ZmU2OmY4NDA6ZGU4NywxNzIuNjkuODcuNjksMzUuMjQxLjIzLjEyM1wiLFwidHdvRmFFeHBpcnlUc1wiOjI1Nzc1MzkwNDc5MTIsXCJ2ZW5kb3JOYW1lXCI6XCJncm93d0FwaVwifSIsImlzcyI6ImFwZXgtYXV0aC1wcm9kLWFwcCJ9.WJxOwp2sMnmoDAOzxxNBJAkSGCzccKzdjYpgO4VE1-wIMNOJd9wEC-iX-Ss5GdQoXdKOD_6x9zAJh8JxgQvQ6g"
B_TOTP_SECRET = "RZQ6HRI7BQP3ND5QJDZVCKD3PRJ4J56F"

A_API_KEY = "eyJraWQiOiJaTUtjVXciLCJhbGciOiJFUzI1NiJ9.eyJleHAiOjI1Nzc0MDk1MTEsImlhdCI6MTc4OTAwOTUxMSwibmJmIjoxNzg5MDA5NTExLCJzdWIiOiJ7XCJ0b2tlblJlZklkXCI6XCJhMDYwNjJkNS0xYmIyLTRmM2YtOGY1My0zNDE4ZWZhZGZkOWRcIixcInZlbmRvckludGVncmF0aW9uS2V5XCI6XCJlMzFmZjIzYjA4NmI0MDZjODg3NGIyZjZkODQ5NTMxM1wiLFwidXNlckFjY291bnRJZFwiOlwiNzhmOGU2ODctZTlkZS00ZjdhLWIxZDAtYTJjZWM2OTM4MDI4XCIsXCJkZXZpY2VJZFwiOlwiYWE5Y2EyZDMtMjE0YS01MWNiLTljNDQtMzJkZmQ4YTA0ODZkXCIsXCJzZXNzaW9uSWRcIjpcIjMzYzFiNjIzLTNhOTEtNGVmNy1hMTZlLTY4NDQ2NzI4Y2M0N1wiLFwiYWRkaXRpb25hbERhdGFcIjpcIno1NC9NZzltdjE2WXdmb0gvS0EwYkEwOGpDVEtOUnBidndjQUdnY3gwNkZSTkczdTlLa2pWZDNoWjU1ZStNZERhWXBOVi9UOUxIRmtQejFFQisybTdRPT1cIixcInJvbGVcIjpcImF1dGgtdG90cFwiLFwic291cmNlSXBBZGRyZXNzXCI6XCIyNDAyOmUyODA6M2UzODoyNzE6MWMwOTo4ZmU2OmY4NDA6ZGU4NywxNzIuNjkuODcuNjksMzUuMjQxLjIzLjEyM1wiLFwidHdvRmFFeHBpcnlUc1wiOjI1Nzc0MDk1MTE2NzUsXCJ2ZW5kb3JOYW1lXCI6XCJncm93d0FwaVwifSIsImlzcyI6ImFwZXgtYXV0aC1wcm9kLWFwcCJ9.WgD-6pfLAqTtLEFXNvzXRqfShYrwPi7Q8Ppw0njGJQ1BS7XeMabyaUx8aZTRgz1TXoWxoAL4v6vY3O1prNuWjA"
A_TOTP_SECRET = "ZUTOILGJI7AFJZKAR5X6DZEES335MKTV"
# ============================================================


def get_client(api_key: str, totp_secret: str) -> GrowwAPI:
    totp = pyotp.TOTP(totp_secret).now()
    access_token = GrowwAPI.get_access_token(api_key=api_key, totp=totp)
    return GrowwAPI(access_token)


def get_positions_by_symbol(client: GrowwAPI, segment: str) -> dict:
    response = client.get_positions_for_user(segment=segment)
    positions = response.get("positions", response) if isinstance(response, dict) else response
    result = {}
    for p in positions or []:
        symbol = p.get("trading_symbol") or p.get("tradingSymbol")
        qty = p.get("quantity", 0)
        if symbol:
            result[symbol] = int(qty)
    return result


def margin_for_orders(client: GrowwAPI, orders: list[dict], segment: str) -> float:
    response = client.get_order_margin_details(segment=segment, orders=orders)
    return float(response["total_requirement"])


def build_order(symbol: str, qty: int, txn_type: str, product: str, exchange: str, client: GrowwAPI) -> dict:
    return {
        "trading_symbol": symbol,
        "quantity": qty,
        "transaction_type": txn_type,
        "order_type": client.ORDER_TYPE_MARKET,
        "product": product,
        "exchange": exchange,
        "price": 0,
    }


def main():
    if len(sys.argv) < 2:
        print("Usage: python test_correction_calc.py SYMBOL1 [SYMBOL2 ...]")
        sys.exit(1)

    symbols = sys.argv[1:]

    required = {"A_API_KEY": A_API_KEY, "A_TOTP_SECRET": A_TOTP_SECRET, "B_API_KEY": B_API_KEY, "B_TOTP_SECRET": B_TOTP_SECRET}
    missing = [name for name, value in required.items() if not value]
    if missing:
        print(f"ERROR: these variables at the top of the file are still empty: {', '.join(missing)}")
        print("Fill them in with your real credentials before running.")
        sys.exit(1)

    a_api_key = A_API_KEY
    a_totp_secret = A_TOTP_SECRET
    b_api_key = B_API_KEY
    b_totp_secret = B_TOTP_SECRET

    print("Authenticating...")
    a_client = get_client(a_api_key, a_totp_secret)
    b_client = get_client(b_api_key, b_totp_secret)

    SEGMENT = a_client.SEGMENT_FNO
    EXCHANGE_NSE = a_client.EXCHANGE_NSE
    PRODUCT = "NRML"

    print("\n--- Fetching real positions ---")
    a_positions = get_positions_by_symbol(a_client, SEGMENT)
    b_positions = get_positions_by_symbol(b_client, SEGMENT)

    a_qtys = {}
    b_qtys = {}
    for s in symbols:
        a_qty = a_positions.get(s, 0)
        b_qty = b_positions.get(s, 0)
        a_qtys[s] = a_qty
        b_qtys[s] = b_qty
        print(f"  A {s}: {a_qty}")
        print(f"  B {s}: {b_qty}")

    # Validate the group -- same rule reconciliation itself uses.
    abs_qtys = {abs(q) for q in a_qtys.values()}
    txn_types = {"BUY" if q > 0 else "SELL" for q in a_qtys.values()}
    if len(abs_qtys) != 1 or len(txn_types) != 1:
        print("\nERROR: these symbols don't share the same |quantity| and direction on A -- not a valid group.")
        sys.exit(1)
    a_abs_qty = abs_qtys.pop()
    a_txn_type = txn_types.pop()
    closing_txn_a = "SELL" if a_txn_type == "BUY" else "BUY"

    print(f"\n--- A's real margin ---")
    a_margin = a_client.get_available_margin_details()["fno_margin_details"]
    balance_field = "option_buy_balance_available" if a_txn_type == "BUY" else "option_sell_balance_available"
    a_free = float(a_margin[balance_field])
    a_used = abs(float(a_margin["net_fno_margin_used"]))
    print(f"  A free ({balance_field}): {a_free:,.2f}")
    print(f"  A used (net_fno_margin_used): {a_used:,.2f}")
    print(f"  A total capital: {a_free + a_used:,.2f}")

    print(f"\n--- Measuring A's group cost via close-simulation ---")
    a_closing_orders = [build_order(s, a_abs_qty, closing_txn_a, PRODUCT, EXCHANGE_NSE, a_client) for s in symbols]
    a_margin_after_closing = margin_for_orders(a_client, a_closing_orders, SEGMENT)
    a_group_cost = max(a_used - a_margin_after_closing, 0.0)
    print(f"  Margin if this group were closed: {a_margin_after_closing:,.2f}")
    print(f"  => This group's real cost on A: {a_group_cost:,.2f}")

    a_capital_before = a_free + a_group_cost
    pct_of_a_used = a_group_cost / a_capital_before if a_capital_before > 0 else 0.0
    print(f"\n  A's total capital: {a_capital_before:,.2f}")
    print(f"  => Percentage of A's capital this group uses: {pct_of_a_used*100:.2f}%")

    print(f"\n--- B's real margin ---")
    b_margin = b_client.get_available_margin_details()["fno_margin_details"]
    b_free = float(b_margin[balance_field])
    b_used = abs(float(b_margin["net_fno_margin_used"]))
    print(f"  B free ({balance_field}): {b_free:,.2f}")
    print(f"  B used (net_fno_margin_used): {b_used:,.2f}")

    b_abs_qtys = {abs(q) for q in b_qtys.values()}
    if len(b_abs_qtys) != 1:
        print("\nWARNING: B's quantities across these symbols aren't matched -- using each symbol's own qty for the closing simulation.")
    closing_txn_b = "SELL" if a_txn_type == "BUY" else "BUY"  # B's existing position is presumed same direction as A's

    print(f"\n--- Measuring B's EXISTING group cost via close-simulation ---")
    b_closing_orders = [build_order(s, abs(b_qtys[s]), closing_txn_b, PRODUCT, EXCHANGE_NSE, b_client) for s in symbols if b_qtys[s] != 0]
    if b_closing_orders:
        b_margin_after_closing = margin_for_orders(b_client, b_closing_orders, SEGMENT)
        b_existing_cost = max(b_used - b_margin_after_closing, 0.0)
    else:
        b_existing_cost = 0.0
    print(f"  B's existing position's real cost: {b_existing_cost:,.2f}")

    b_capital_total = b_free + b_existing_cost
    print(f"\n  B's TOTAL capital (free + existing position cost): {b_capital_total:,.2f}")

    target_capital_b = pct_of_a_used * b_capital_total
    print(f"\n=== TARGET: {pct_of_a_used*100:.2f}% of B's total capital = Rs.{target_capital_b:,.2f} ===")

    # --- The fixed step: find the ACTUAL quantity whose REAL, directly-
    # measured cost matches target_capital_b -- by simulating the exact
    # order that takes B from its CURRENT position to each candidate
    # target, and reading Groww's own real total_requirement for it.
    # No marginal-price division, no linear-scaling assumption anywhere.
    lot_size = 65  # NIFTY; adjust if testing SENSEX (20)

    def margin_at_target_qty(target_qty: int) -> float:
        """Real, direct margin if B held target_qty of each symbol
        instead of its current amount -- via the actual net order that
        would take it there."""
        orders = []
        for s in symbols:
            current = b_qtys[s]
            desired = -target_qty if a_txn_type == "SELL" else target_qty  # match A's direction
            delta = desired - current
            if delta == 0:
                continue
            txn = "BUY" if delta > 0 else "SELL"
            orders.append(build_order(s, abs(delta), txn, PRODUCT, EXCHANGE_NSE, b_client))
        if not orders:
            return b_used  # no change needed
        return margin_for_orders(b_client, orders, SEGMENT)

    base_margin = b_margin_after_closing if b_closing_orders else b_used  # margin if B held ZERO of this group

    print(f"\n--- Searching for the target quantity via DIRECT measurement (no marginal-price division) ---")
    # Start from a naive estimate, then do a small local search around it
    # in both directions, since we don't know the shape of the cost curve.
    if b_existing_cost > 0 and b_abs_qtys:
        naive_per_lot = b_existing_cost / (b_abs_qtys.pop() / lot_size)
    else:
        naive_per_lot = target_capital_b  # fallback guess
    naive_estimate_lots = max(int(target_capital_b / naive_per_lot), 0) if naive_per_lot > 0 else 0

    best_qty = 0
    best_diff = float("inf")
    search_range = range(max(naive_estimate_lots - 5, 0), naive_estimate_lots + 6)
    for lots in search_range:
        qty = lots * lot_size
        measured_total = margin_at_target_qty(qty)
        marginal_cost = max(measured_total - base_margin, 0.0)
        diff = target_capital_b - marginal_cost
        print(f"  {lots} lots (qty={qty}): real marginal cost = Rs.{marginal_cost:,.2f} (target - cost = {diff:,.2f})")
        if 0 <= diff < best_diff:  # closest WITHOUT exceeding target
            best_diff = diff
            best_qty = qty

    print(f"\n=== FINAL ANSWER: correction target quantity = {best_qty} per symbol ===")
    for s in symbols:
        current = b_qtys[s]
        desired = -best_qty if a_txn_type == "SELL" else best_qty
        delta = desired - current
        if delta == 0:
            print(f"  {s}: already at target, no correction needed")
        else:
            txn = "BUY" if delta > 0 else "SELL"
            print(f"  {s}: current={current}, target={desired}, correction = {txn} {abs(delta)}")


if __name__ == "__main__":
    main()