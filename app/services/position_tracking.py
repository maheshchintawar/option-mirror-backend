"""
Get-and-verify helpers for SourcePosition/DestPosition.

IMPORTANT CHANGE (found via a real live incident): this used to seed
ONCE from Groww's live position the first time a symbol was seen, then
trust internal incremental tracking forever after. That's fast, but it
means any drift between our tracking and reality -- from any cause,
known or not -- goes completely undetected and silently corrupts every
future classification decision for that symbol.

Now: re-verifies against Groww's real live position on every call for B
(destination), and on every call except within a short grace period for
A (source).

Why the difference: the grace period protects against a narrow risk --
OUR OWN automated processing outrunning Groww's position API (e.g. two
legs of a flip happening within the same second, if Groww's own data
has any propagation lag -- unconfirmed but plausible given this
morning's finding that margin data is volatile between rapid calls).
That risk only applies to A, since A's tracking only ever changes from
our own fill processing.

B is different: its real position routinely changes from MANUAL
placement outside anything the app calculated -- exactly what happened
in the real incident this was built for. A grace period on B would let
a manual change slip through unnoticed for that window, so B always
verifies live, no exception, no matter how recently we last touched it.
"""

import time as time_module
import logging

from app.db.models.position_tracking import DestPosition, SourcePosition
from app.services.copy_engine import _get

logger = logging.getLogger(__name__)

VERIFY_GRACE_SECONDS = 8  # skip live re-verification if we updated this symbol ourselves more recently than this


def get_or_seed_source_position(db, source_account_id: str, trading_symbol: str, source_client, signed_delta: int) -> SourcePosition:
    """
    signed_delta is THIS event's own contribution (positive for BUY,
    negative for SELL) -- REQUIRED, not optional, because of a real,
    confirmed bug found via a live incident:

    By the time we process an "EXECUTED" feed event for A, that trade
    has ALREADY happened on Groww's own side -- there's no way to query
    Groww "before" it, only "now", which already includes it. So
    fetching A's live position here returns the state AFTER this event,
    not before it, even though callers need "before" to correctly
    classify entry vs exit vs flip.

    Confirmed via a real trade: an exit (a BUY closing an existing SELL
    position) got its own live query back showing 0 (already reflecting
    the exit's own effect), which was then wrongly used AS IF it were
    the pre-trade baseline -- misclassifying a genuine exit as a fresh
    entry, sending it through the watchdog (which then halted it) instead
    of the exit path (which would have handled it immediately, correctly).

    Fix: back OUT this event's own signed_delta from whatever live_qty
    comes back, before using it as "before" for seeding or drift-checks.
    """
    pos = (
        db.query(SourcePosition)
        .filter(SourcePosition.source_account_id == source_account_id, SourcePosition.trading_symbol == trading_symbol)
        .first()
    )

    if pos is not None and _within_grace_period(pos.updated_at):
        logger.info("SOURCE POS LOOKUP symbol=%s -- within grace period, using tracked=%s (no live check)", trading_symbol, pos.net_quantity)
        return pos

    live_qty_after = _fetch_live_net_quantity(source_client, trading_symbol)
    implied_before = (live_qty_after - signed_delta) if live_qty_after is not None else None

    if implied_before is not None and live_qty_after is not None:
        logger.info(
            "SOURCE POS LIVE FETCH symbol=%s live_qty(after this trade)=%s signed_delta=%s -> implied_before=%s",
            trading_symbol, live_qty_after, signed_delta, implied_before,
        )

    if pos is None:
        seeded = implied_before if implied_before is not None else 0
        logger.info("SOURCE POS SEED symbol=%s -- no prior row, seeded from implied_before=%s -> %s", trading_symbol, implied_before, seeded)
        pos = SourcePosition(source_account_id=source_account_id, trading_symbol=trading_symbol, net_quantity=seeded)
        db.add(pos)
        db.flush()
        return pos

    if implied_before is None:
        logger.warning("SOURCE POS LOOKUP symbol=%s -- live fetch FAILED, falling back to tracked=%s", trading_symbol, pos.net_quantity)
        return pos

    if pos.net_quantity != implied_before:
        logger.warning("SOURCE POS LOOKUP symbol=%s -- DRIFT tracked=%s implied_before=%s (live_after=%s, signed_delta=%s), correcting", trading_symbol, pos.net_quantity, implied_before, live_qty_after, signed_delta)
        _log_drift(db, "source", trading_symbol, tracked=pos.net_quantity, live=implied_before)
        pos.net_quantity = implied_before
    else:
        logger.info("SOURCE POS LOOKUP symbol=%s -- live-verified, matches tracked=%s", trading_symbol, pos.net_quantity)

    return pos


def get_or_seed_dest_position(db, dest_account_id: str, trading_symbol: str, dest_client, paper_mode: bool = False) -> DestPosition:
    pos = (
        db.query(DestPosition)
        .filter(DestPosition.dest_account_id == dest_account_id, DestPosition.trading_symbol == trading_symbol)
        .first()
    )

    # No grace period for B, unlike A -- the grace period exists to
    # protect against OUR OWN rapid automated processing outrunning
    # Groww's API (e.g. two legs of a flip within the same second). B is
    # different: you routinely change B's real position MANUALLY,
    # outside anything the app calculated (exactly what happened in the
    # real incident this was built for) -- an 8-second grace window
    # would let a manual change slip through unnoticed. B always
    # verifies live, every time, no exception -- EXCEPT in paper mode,
    # where B's tracking is deliberately simulated (nothing real ever
    # happens on B), so live-verifying would just overwrite the
    # simulation with B's real, unrelated position and break paper-mode
    # testing entirely.
    if pos is not None and paper_mode:
        logger.info("DEST POS LOOKUP symbol=%s -- paper mode, using tracked=%s (no live check)", trading_symbol, pos.net_quantity)
        return pos

    live_qty = _fetch_live_net_quantity(dest_client, trading_symbol)

    if pos is None:
        seeded = live_qty if live_qty is not None else 0
        logger.info("DEST POS SEED symbol=%s -- no prior row, seeded from live=%s -> %s", trading_symbol, live_qty, seeded)
        pos = DestPosition(dest_account_id=dest_account_id, trading_symbol=trading_symbol, net_quantity=seeded)
        db.add(pos)
        db.flush()
        return pos

    if live_qty is None:
        logger.warning("DEST POS LOOKUP symbol=%s -- live fetch FAILED, falling back to tracked=%s", trading_symbol, pos.net_quantity)
        return pos

    if pos.net_quantity != live_qty:
        logger.warning("DEST POS LOOKUP symbol=%s -- DRIFT tracked=%s live=%s, correcting", trading_symbol, pos.net_quantity, live_qty)
        _log_drift(db, "destination", trading_symbol, tracked=pos.net_quantity, live=live_qty)
        pos.net_quantity = live_qty
    else:
        logger.info("DEST POS LOOKUP symbol=%s -- live-verified, matches tracked=%s", trading_symbol, pos.net_quantity)

    return pos


def _within_grace_period(updated_at) -> bool:
    from datetime import timezone

    if updated_at is None:
        return False
    now = time_module.time()
    ts = updated_at.replace(tzinfo=timezone.utc).timestamp() if updated_at.tzinfo is None else updated_at.timestamp()
    return (now - ts) < VERIFY_GRACE_SECONDS


def _log_drift(db, side: str, trading_symbol: str, tracked: int, live: int):
    from app.db.models.risk_event import RiskEvent

    logger.warning("POSITION DRIFT side=%s symbol=%s tracked=%s live=%s -- corrected to match live", side, trading_symbol, tracked, live)
    db.add(RiskEvent(
        event_type="position_tracking_drift",
        description=(
            f"{side} tracking for {trading_symbol} disagreed with Groww's real position "
            f"(tracked {tracked}, real {live}) -- corrected to match real. This is exactly the "
            f"kind of drift live-verification exists to catch."
        ),
        trading_symbol=trading_symbol,
    ))


def _fetch_live_net_quantity(client, trading_symbol: str) -> int | None:
    """Returns None (not 0) on a genuine fetch failure, so callers can
    tell "confirmed zero position" apart from "couldn't check right now"."""
    try:
        response = client.get_positions_for_user(segment=client.SEGMENT_FNO)
        positions = response.get("positions", response) if isinstance(response, dict) else response
        for p in positions or []:
            if _get(p, "trading_symbol", "contractId") == trading_symbol:
                return int(_get(p, "quantity", "net_quantity", default=0) or 0)
        return 0
    except Exception:
        return None
