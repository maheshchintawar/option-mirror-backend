"""
Computes REALIZED P&L specifically from trades OUR APP actually placed
on B (TradeCopy rows with status="copied" -- this includes both regular
live mirroring AND reconciliation's own corrective orders, since both
use that same status; it deliberately EXCLUDES Manual mode trades,
where the user placed the order themselves and the app only calculated
the quantity).

Uses B's OWN actual fill price for each trade (fetched via
get_trade_list_for_order, using the dest_groww_order_id we already
store) rather than the source fill price recorded at mirror time --
these are usually close for market orders, but genuinely can differ,
and the user explicitly asked for precision here over speed.

Deliberately REALIZED ONLY, matching what was asked for -- "P&L for
settled orders, not the ones which are open". This falls out naturally
from average-cost matching: P&L is only realized on an exit fill, never
on the still-open remainder of a running position, so nothing extra is
needed to exclude open positions.

This is meant to be triggered on demand (a button), not polled
continuously -- it makes one extra API call per mirrored trade to fetch
B's real fill price, which can take a real amount of time on a day with
many mirrors.
"""

from app.services.copy_engine import _get


def calculate_mirrored_pnl(db, dest_client) -> dict:
    from app.db.models.trade import TradeCopy

    mirrored_trades = (
        db.query(TradeCopy)
        .filter(TradeCopy.status == "copied", TradeCopy.dest_groww_order_id.isnot(None))
        .order_by(TradeCopy.created_at.asc())
        .all()
    )

    by_symbol: dict[str, list] = {}
    for trade in mirrored_trades:
        by_symbol.setdefault(trade.trading_symbol, []).append(trade)

    symbol_results = []
    total_realized = 0.0
    fetch_failures = []

    for symbol, trades in by_symbol.items():
        running_qty = 0
        running_avg_price = 0.0
        realized = 0.0
        still_open_qty = 0

        for trade in trades:
            fill_price = _fetch_dest_fill_price(dest_client, trade.dest_groww_order_id, dest_client.SEGMENT_FNO)
            if fill_price is None:
                # Couldn't get B's real price for this specific trade --
                # skip it from the calculation rather than silently using
                # a wrong number, but keep going for the rest.
                fetch_failures.append(f"{symbol} (order {trade.dest_groww_order_id})")
                continue

            qty = int(trade.mirrored_qty)
            signed_qty = qty if trade.transaction_type == "BUY" else -qty

            if running_qty == 0 or (running_qty > 0) == (signed_qty > 0):
                new_total_qty = running_qty + signed_qty
                if new_total_qty != 0:
                    running_avg_price = (
                        (running_avg_price * abs(running_qty)) + (fill_price * abs(signed_qty))
                    ) / abs(new_total_qty)
                running_qty = new_total_qty
            else:
                closing_qty = min(abs(signed_qty), abs(running_qty))
                if running_qty > 0:
                    realized += (fill_price - running_avg_price) * closing_qty
                else:
                    realized += (running_avg_price - fill_price) * closing_qty

                if abs(signed_qty) > abs(running_qty):
                    leftover_signed_qty = signed_qty + running_qty
                    running_qty = leftover_signed_qty
                    running_avg_price = fill_price
                else:
                    running_qty = running_qty + signed_qty

        still_open_qty = running_qty
        symbol_results.append({
            "trading_symbol": symbol,
            "realized_pnl": realized,
            "still_open_qty": still_open_qty,
            "trade_count": len(trades),
        })
        total_realized += realized

    return {
        "total_realized_pnl": total_realized,
        "by_symbol": symbol_results,
        "fetch_failures": fetch_failures,
    }


def _fetch_dest_fill_price(dest_client, groww_order_id: str, segment: str) -> float | None:
    """
    Returns the quantity-weighted average fill price for this order on
    B, fetched from B's own trade list -- or None if it couldn't be
    determined (order not found, no fills recorded, or a fetch error).
    """
    try:
        response = dest_client.get_trade_list_for_order(groww_order_id=groww_order_id, segment=segment)
        trades = response.get("trade_list", response) if isinstance(response, dict) else response
        if not trades:
            return None

        total_qty = 0
        weighted_price_sum = 0.0
        for t in trades:
            qty = int(_get(t, "quantity", default=0) or 0)
            price = float(_get(t, "price", default=0) or 0)
            total_qty += qty
            weighted_price_sum += price * qty

        if total_qty == 0:
            return None
        return weighted_price_sum / total_qty
    except Exception:
        return None
