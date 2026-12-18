"""
F&O lot sizes by underlying. Per spec, current values are Nifty=65,
Sensex=20 -- these change periodically (NSE/BSE revise lot sizes every
few months), so this dict will need occasional manual updates. Kept as a
plain dict rather than hardcoded inline in the engine so it's easy to
find and edit later, and easy to move into the DB-backed Settings/config
in a later step if we want it admin-editable.

If an underlying isn't in this dict, we deliberately do NOT guess -- an
unrecognized/stale lot size could produce a badly wrong order quantity,
which is worse than skipping the trade and logging it for manual review.
"""

import re

LOT_SIZES: dict[str, int] = {
    "NIFTY": 65,
    "SENSEX": 20,
}

# Which exchange each underlying actually trades on -- NIFTY options are
# NSE, SENSEX options are BSE. Found via a real incident: code elsewhere
# had hardcoded EXCHANGE_NSE unconditionally in several places (watchdog
# margin checks, order placement, reconciliation, squareoff), which
# silently failed every SENSEX order with "Instrument not found" since
# SENSEX genuinely doesn't exist on NSE. Centralized here as the single
# source of truth, reusing the same underlying-extraction logic as lot
# sizes, rather than duplicating this mapping in multiple places again.
UNDERLYING_EXCHANGE: dict[str, str] = {
    "NIFTY": "NSE",
    "SENSEX": "BSE",
}


def extract_underlying(trading_symbol: str) -> str | None:
    """
    Groww FNO trading symbols look like 'NIFTY2522025400CE' -- the
    underlying is the leading alphabetic prefix.
    """
    match = re.match(r"^([A-Z]+)", trading_symbol)
    return match.group(1) if match else None


def get_lot_size(trading_symbol: str) -> int | None:
    underlying = extract_underlying(trading_symbol)
    if underlying is None:
        return None
    return LOT_SIZES.get(underlying)


def get_exchange_name(trading_symbol: str) -> str | None:
    """Returns 'NSE' or 'BSE' as a plain string -- caller maps this to the
    client's own EXCHANGE_NSE/EXCHANGE_BSE constant, since which constant
    object to use depends on which client (source vs dest) is calling."""
    underlying = extract_underlying(trading_symbol)
    if underlying is None:
        return None
    return UNDERLYING_EXCHANGE.get(underlying)


def get_exchange_for_client(trading_symbol: str, client):
    """
    Convenience wrapper: returns the client's own EXCHANGE_NSE or
    EXCHANGE_BSE constant directly, so call sites don't each need to
    repeat the NSE/BSE if/else themselves. Falls back to EXCHANGE_NSE if
    the underlying isn't recognized -- matches every call site's
    previous (buggy) hardcoded default, so an unrecognized underlying
    fails the same way it always did rather than a new, different way.
    """
    exchange_name = get_exchange_name(trading_symbol)
    if exchange_name == "BSE":
        return client.EXCHANGE_BSE
    return client.EXCHANGE_NSE
