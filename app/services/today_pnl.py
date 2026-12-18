"""
Reconstructs TODAY's realized P&L on Account B from raw order history --
Groww's SDK has no dedicated "today's P&L" or trade-book-with-P&L
endpoint (confirmed via introspection: only get_order_list and
get_trade_list_for_order exist, both raw order/trade data with no P&L
calculation).

WHY THIS MATTERS: the dashboard's existing P&L only reflects currently
OPEN positions (get_positions_for_user only returns open positions;
Groww's realised_pnl field is always 0 for anything still open). A
position fully closed earlier today contributes NOTHING to that number
-- so both the dashboard display and, more importantly, the risk
monitor's daily-loss-limit check were blind to real losses/gains
already locked in today. This fixes that specifically for B (the only
account we place automated orders on -- A is manual, human-only, so we
have no comparable need or ability to reconstruct A's full day here).

METHOD: average-cost matching, per symbol, walking today's fills in
chronological order. Whenever a fill reduces the absolute position size
(a closing fill), realized P&L for that piece = (exit_price -
running_avg_entry_price) * closed_qty, sign-adjusted for long vs short.

UNVERIFIED: get_order_list()'s real field names for order date/timestamp
and per-fill price haven't been confirmed against real output yet --
extraction below is defensive (tries multiple plausible key names) but
needs a real test run to confirm, same caveat as other recently-built
pieces.
"""

from datetime import date, datetime

from app.services.copy_engine import _get


def get_todays_realized_pnl(client, segment: str) -> float:
    """
    Returns total realized P&L on this account for TODAY only, computed
    from actual order fills -- NOT from currently-open positions (those
    are handled separately by positions.py's unrealized P&L).
    """
    today = date.today()
    all_orders = _fetch_all_orders_today(client, segment, today)

    # Group today's EXECUTED orders by symbol, in chronological order.
    by_symbol: dict[str, list[dict]] = {}
    for order in all_orders:
        symbol = _get(order, "trading_symbol", "contractId")
        if not symbol:
            continue
        by_symbol.setdefault(symbol, []).append(order)

    total_realized = 0.0
    for symbol, orders in by_symbol.items():
        orders.sort(key=lambda o: _order_timestamp(o) or "")
        total_realized += _realized_pnl_for_symbol(orders)

    return total_realized


def _fetch_all_orders_today(client, segment: str, today: date) -> list[dict]:
    """Paginates through get_order_list(), keeping only today's EXECUTED orders."""
    results = []
    page = 0
    page_size = 100
    while True:
        response = client.get_order_list(segment=segment, page=page, page_size=page_size)
        orders = response.get("order_list", response) if isinstance(response, dict) else response
        if not orders:
            break

        for order in orders:
            status_val = str(_get(order, "order_status", "orderStatus", default="")).upper()
            if status_val not in ("EXECUTED", "COMPLETE", "FILLED"):
                continue
            ts = _order_timestamp(order)
            if ts is None:
                continue
            try:
                order_date = datetime.fromisoformat(ts.replace("Z", "+00:00")).date()
            except (ValueError, AttributeError):
                continue
            if order_date == today:
                results.append(order)

        if len(orders) < page_size:
            break
        page += 1
        if page > 20:  # safety cap against an unexpected infinite loop
            break

    return results


def _order_timestamp(order: dict) -> str | None:
    return _get(
        order,
        "created_at", "order_timestamp", "exchange_time", "trade_date",
        "created_time", "timestamp", "order_date",
        default=None,
    )


def _realized_pnl_for_symbol(orders: list[dict]) -> float:
    """
    Average-cost matching across a chronological sequence of fills for
    ONE symbol. running_qty is signed (positive=long, negative=short);
    running_avg_price is the average entry price of the CURRENT open
    portion, updated only on entries, never on exits.
    """
    running_qty = 0
    running_avg_price = 0.0
    realized = 0.0

    for order in orders:
        qty = int(_get(order, "filled_quantity", "filledQty", "quantity", default=0) or 0)
        if qty == 0:
            continue
        price = float(_get(order, "average_fill_price", "avgFillPrice", "price", default=0) or 0)
        txn_type = str(_get(order, "transaction_type", "transactionType", default="")).upper()
        signed_qty = qty if txn_type == "BUY" else -qty

        if running_qty == 0 or (running_qty > 0) == (signed_qty > 0):
            # Entry (or adding to same-direction position) -- update
            # average cost, no realized P&L from this fill.
            new_total_qty = running_qty + signed_qty
            if new_total_qty != 0:
                running_avg_price = (
                    (running_avg_price * abs(running_qty)) + (price * abs(signed_qty))
                ) / abs(new_total_qty)
            running_qty = new_total_qty
        else:
            # Exit (fully or partially reducing the position) -- realize
            # P&L on the closed portion using the average entry price.
            closing_qty = min(abs(signed_qty), abs(running_qty))
            if running_qty > 0:
                # Was long, closing with a SELL -- profit if price > avg entry.
                realized += (price - running_avg_price) * closing_qty
            else:
                # Was short, closing with a BUY -- profit if price < avg entry.
                realized += (running_avg_price - price) * closing_qty

            if abs(signed_qty) > abs(running_qty):
                # Crosses zero -- closes everything, then opens fresh in
                # the new (opposite) direction at THIS fill's price.
                leftover_signed_qty = signed_qty + running_qty
                running_qty = leftover_signed_qty
                running_avg_price = price
            else:
                # Pure exit, doesn't cross zero.
                running_qty = running_qty + signed_qty

    return realized
