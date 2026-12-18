"""
Fetches live open positions directly from Groww, with real P&L (not
from our own DB -- this is live market data, recomputed continuously).

CONFIRMED FIELD NAMES (verified against real Groww output on 2026-09):
get_positions_for_user(segment=...) returns {"positions": [...]}, each
position has: trading_symbol, exchange, quantity (net, signed -- negative
for a short), net_price (weighted average entry price of the current net
position), realised_pnl, product.

IMPORTANT: Groww's positions endpoint only gives REALIZED P&L --
`realised_pnl` is 0 for a position that's still fully open, even if it's
sitting on a large unrealized gain or loss. For risk-monitoring purposes
(the whole point of the daily loss limit is to catch a bad drawdown
*before* it's realized), we compute unrealized P&L ourselves using a
live LTP (last traded price) lookup per symbol:

    unrealized_pnl = (current_ltp - net_price) * quantity

This formula handles both directions correctly via quantity's sign: for
a long (quantity > 0), profit when ltp > net_price; for a short
(quantity < 0), profit when ltp < net_price, and the sign flip happens
automatically through quantity being negative.

get_ltp()'s return shape has NOT been independently verified yet --
extraction below is defensive (tries a few plausible shapes) but should
be double-checked against real output the first time this runs.
"""

from app.services.copy_engine import _get


def get_live_positions(client) -> list[dict]:
    """
    Returns [{trading_symbol, quantity, realised_pnl, unrealized_pnl,
    total_pnl, product}, ...] for open F&O positions, with total_pnl
    being the number that actually matters for risk monitoring and
    dashboard display.
    """
    response = client.get_positions_for_user(segment=client.SEGMENT_FNO)
    raw_positions = response.get("positions", response) if isinstance(response, dict) else response
    raw_positions = raw_positions or []

    open_positions = []
    for p in raw_positions:
        qty = int(_get(p, "quantity", "net_quantity", default=0) or 0)
        if qty == 0:
            continue
        open_positions.append({
            "trading_symbol": _get(p, "trading_symbol", "contractId"),
            "exchange": _get(p, "exchange", default="NSE"),
            "quantity": qty,
            "net_price": float(_get(p, "net_price", "avg_price", default=0) or 0),
            "realised_pnl": float(_get(p, "realised_pnl", "realized_pnl", default=0) or 0),
            "product": _get(p, "product", default="NRML"),
        })

    if not open_positions:
        return []

    ltp_by_symbol = _fetch_ltps(client, open_positions)

    result = []
    for p in open_positions:
        ltp = ltp_by_symbol.get(p["trading_symbol"])
        unrealized_pnl = (ltp - p["net_price"]) * p["quantity"] if ltp is not None else 0.0
        result.append({
            "trading_symbol": p["trading_symbol"],
            "quantity": p["quantity"],
            "realised_pnl": p["realised_pnl"],
            "unrealized_pnl": unrealized_pnl,
            "pnl": p["realised_pnl"] + unrealized_pnl,  # "pnl" kept as the combined total for backward compatibility
            "product": p["product"],
        })
    return result


def get_today_total_pnl(client) -> float:
    """
    Returns the TRUE total P&L for today: unrealized on currently-open
    positions + realized on anything fully closed today.

    IMPORTANT (found via a real discrepancy -- dashboard showed 3.25,
    real was 1043.25): this deliberately does NOT reconstruct realized
    P&L from order history (that approach, tried first, is fundamentally
    broken for any position opened on a PRIOR day and closed today --
    it has no visibility into the prior day's entry at all, so it
    misread a carry-forward position's closing trades as a fresh,
    still-open entry). Groww's own realised_pnl field on each position
    already correctly handles this (confirmed: it exactly matched
    independently-reconstructed values for same-day round trips, AND
    correctly filled in a cross-day position our reconstruction
    couldn't see at all) -- so for closed positions (quantity == 0), we
    just trust Groww's own number directly instead of reinventing it.
    """
    response = client.get_positions_for_user(segment=client.SEGMENT_FNO)
    raw_positions = response.get("positions", response) if isinstance(response, dict) else response
    raw_positions = raw_positions or []

    total = 0.0
    open_positions = []
    for p in raw_positions:
        qty = int(_get(p, "quantity", "net_quantity", default=0) or 0)
        realised = float(_get(p, "realised_pnl", "realized_pnl", default=0) or 0)

        if qty == 0:
            # Fully closed (today, per this response) -- Groww's own
            # realised_pnl is authoritative here, including for
            # carry-forward positions opened on a prior day.
            total += realised
        else:
            open_positions.append({
                "trading_symbol": _get(p, "trading_symbol", "contractId"),
                "exchange": _get(p, "exchange", default="NSE"),
                "quantity": qty,
                "net_price": float(_get(p, "net_price", "avg_price", default=0) or 0),
            })

    if open_positions:
        ltp_by_symbol = _fetch_ltps(client, open_positions)
        for p in open_positions:
            ltp = ltp_by_symbol.get(p["trading_symbol"])
            if ltp is not None:
                total += (ltp - p["net_price"]) * p["quantity"]

    return total


def _fetch_ltps(client, open_positions: list[dict]) -> dict[str, float]:
    """
    Batch-fetches LTPs for all given positions in one call.
    exchange_trading_symbol format is "EXCHANGE_SYMBOL", e.g.
    "BSE_SENSEX2691076500CE" -- confirmed from the exchange field seen
    in real position data.
    """
    exchange_symbols = tuple(f"{p['exchange']}_{p['trading_symbol']}" for p in open_positions)
    try:
        response = client.get_ltp(exchange_symbols, segment=client.SEGMENT_FNO)
    except Exception:
        return {}

    result = {}
    for p in open_positions:
        key = f"{p['exchange']}_{p['trading_symbol']}"
        raw = response.get(key) if isinstance(response, dict) else None
        if raw is None:
            continue
        if isinstance(raw, dict):
            ltp = _get(raw, "ltp", "last_price", "value", default=None)
        else:
            ltp = raw
        if ltp is not None:
            try:
                result[p["trading_symbol"]] = float(ltp)
            except (TypeError, ValueError):
                pass
    return result
