"""
Position reconciliation between the active source account (A) and
Account B.

Two distinct behaviors, matching the spec:
  1. CONTINUOUS drift correction: while sync is actively enabled, runs
     periodically to catch mismatches from feed drops, crashes, or any
     other reliability gap -- NOT from an intentional pause.
  2. ONE-TIME catch-up: when sync transitions from off -> on (whether by
     manual re-enable or the risk monitor's next-day auto-resume), a
     single reconciliation pass runs immediately to sync up whatever
     happened while paused.

Deliberately does NOT auto-correct while sync is off: the whole point of
the pause/kill-switch is to let the user trade A manually without it
being mirrored, so continuously "fixing" that divergence would defeat
the pause's purpose. Catch-up only happens at the moment sync comes back
on, per spec ("turning it back on should check current positions and
sync/catch up B via market orders").

NOTE ON UNCERTAIN FIELDS: same caveat as risk_monitor.py -- get_positions()
and its response field names are inferred, not confirmed against real
Groww output. Verify against real data the first time this runs live.

SETTLE-TIME GUARD: skips correcting any symbol touched (by our own
tracking, either side) more recently than SETTLE_SECONDS. This exists
specifically so this can run fully automatically -- without it, a
sequence of partial exits on the same symbol could get "corrected"
mid-sequence based on a half-finished picture, then a later partial
exit's own processing tries to fix the same gap again.
"""

import threading
import time as time_module
import traceback
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

from app.db.base import SessionLocal
from app.db.models.account import DestinationAccount, SourceAccount
from app.db.models.risk_event import RiskEvent
from app.db.models.trade import TradeCopy
from app.services.copy_engine import _floor_to_lot, _get
from app.services.lot_sizes import get_exchange_for_client, get_exchange_name
from app.services.groww_client import groww_client_manager
from app.services.lot_sizes import get_lot_size

POLL_INTERVAL_SECONDS = 60
SETTLE_SECONDS = 5  # covers the real processing race (well under 1s in practice); shorter than the fills-in-sequence case, by explicit user decision
# How long a watchdog halt keeps reconciliation from auto-correcting the
# same symbol -- deliberately much longer than SETTLE_SECONDS, since a
# halt represents a genuine "not confident enough" decision that should
# stay in force long enough for the user to actually notice and decide
# what to do, not just survive one race-condition-sized window.
WATCHDOG_HALT_GUARD_SECONDS = 300  # 5 minutes


def _recently_touched(db, trading_symbol: str, source_account_id: str, dest_account_id: str) -> bool:
    from app.db.models.position_tracking import DestPosition, SourcePosition

    now = time_module.time()

    src = db.query(SourcePosition).filter(
        SourcePosition.source_account_id == source_account_id, SourcePosition.trading_symbol == trading_symbol
    ).first()
    if src is not None and _seconds_ago(src.updated_at, now) < SETTLE_SECONDS:
        return True

    dst = db.query(DestPosition).filter(
        DestPosition.dest_account_id == dest_account_id, DestPosition.trading_symbol == trading_symbol
    ).first()
    if dst is not None and _seconds_ago(dst.updated_at, now) < SETTLE_SECONDS:
        return True

    return False


def _recently_watchdog_halted(db, trading_symbol: str) -> bool:
    """
    True if this symbol had a watchdog halt recorded (a "skipped" or
    "failed" TradeCopy row whose error message names the watchdog)
    within the last WATCHDOG_HALT_GUARD_SECONDS. See the caller's
    comment for why reconciliation must not auto-correct these.

    Deliberately fetches the most recent matching row and compares its
    age in PYTHON, rather than filtering by created_at in the SQL query
    itself -- confirmed via testing that SQLite's string-based datetime
    storage does not reliably compare correctly through a SQL filter,
    even when the equivalent Python-level comparison is correct. Same
    reasoning _recently_touched already uses.
    """
    most_recent = (
        db.query(TradeCopy)
        .filter(
            TradeCopy.trading_symbol == trading_symbol,
            TradeCopy.status.in_(["skipped", "failed"]),
            TradeCopy.error_message.like("%atchdog%"),
        )
        .order_by(TradeCopy.created_at.desc())
        .first()
    )
    if most_recent is None:
        return False
    return _seconds_ago(most_recent.created_at, time_module.time()) < WATCHDOG_HALT_GUARD_SECONDS


def _seconds_ago(updated_at, now: float) -> float:
    if updated_at is None:
        return float("inf")
    ts = updated_at.replace(tzinfo=timezone.utc).timestamp() if updated_at.tzinfo is None else updated_at.timestamp()
    return now - ts


def _get_positions_by_symbol(client) -> dict[str, int]:
    """Returns {trading_symbol: net_quantity} for open F&O positions."""
    response = client.get_positions_for_user(segment=client.SEGMENT_FNO)
    positions = response.get("positions", response) if isinstance(response, dict) else response
    result = {}
    for p in positions or []:
        symbol = _get(p, "trading_symbol", "contractId")
        qty = int(_get(p, "net_quantity", "quantity", default=0) or 0)
        if symbol:
            result[symbol] = qty
    return result


def run_reconciliation_pass(db) -> list[str]:
    """
    Runs one compare+correct pass. Returns a list of human-readable
    descriptions of any corrections made (empty list if everything
    already matched).

    Scoped to NIFTY/SENSEX only (same allowlist as the live engine, via
    lot_sizes.py) -- filtered out upfront on BOTH sides, so other
    positions the user intentionally holds on either account (unrelated
    to the mirrored strategy) are never compared, never touched, and
    never even logged as noise.

    Sizing measures A's EXISTING position's real capital-% cost via
    close-simulation (position_sizing.get_existing_position_margin) --
    not the "add one more copy" trick live mirroring uses for a brand-
    new fill, which was confirmed via a real incident to misrepresent an
    already-large existing position's true cost (the doubling assumption
    breaks down at scale). What % of A's capital this position genuinely
    represents right now, deploy that same % of B's capital. A
    position's sign (net long vs net short) determines which side's
    capital pool applies (BUY-side for long, SELL-side for short), same
    reasoning as an order's transaction_type.
    """
    source_account = db.query(SourceAccount).filter(SourceAccount.is_active == True).first()  # noqa: E712
    dest_account = db.query(DestinationAccount).first()
    if source_account is None or dest_account is None:
        return []

    source_client = groww_client_manager.get_client_for_source(source_account)
    dest_client = groww_client_manager.get_client_for_destination(dest_account)

    # Full margin snapshot for BOTH accounts, right at the start, before
    # any sizing calculation runs -- requested specifically to make a
    # wrong-looking correction diagnosable directly from the log, rather
    # than needing to reconstruct A's and B's starting state after the
    # fact from scattered per-calculation lines.
    try:
        a_margin_snap = source_client.get_available_margin_details()["fno_margin_details"]
        b_margin_snap = dest_client.get_available_margin_details()["fno_margin_details"]
        logger.info(
            "RECONCILIATION MARGIN SNAPSHOT -- A: sell_avail=%.2f buy_avail=%.2f net_used=%.2f | "
            "B: sell_avail=%.2f buy_avail=%.2f net_used=%.2f",
            float(a_margin_snap["option_sell_balance_available"]), float(a_margin_snap["option_buy_balance_available"]), float(a_margin_snap["net_fno_margin_used"]),
            float(b_margin_snap["option_sell_balance_available"]), float(b_margin_snap["option_buy_balance_available"]), float(b_margin_snap["net_fno_margin_used"]),
        )
    except Exception as e:
        logger.warning("RECONCILIATION MARGIN SNAPSHOT failed: %s", e)

    source_positions = {s: q for s, q in _get_positions_by_symbol(source_client).items() if get_lot_size(s) is not None}
    dest_positions = {s: q for s, q in _get_positions_by_symbol(dest_client).items() if get_lot_size(s) is not None}

    from app.db.models.settings import SETTINGS_SINGLETON_ID, AppSettings
    app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
    scale_multiplier = app_settings.current_scale_multiplier if app_settings else 1.0

    corrections = []

    all_symbols = set(source_positions.keys()) | set(dest_positions.keys())
    logger.info("RECONCILIATION PASS START symbols=%s", sorted(all_symbols))

    # Pre-pass: which symbols are actually eligible for correction (pass
    # both guards, have a nonzero source position), grouped by whatever
    # would make them one "set" for whole-basket sizing -- same criteria
    # as the live watchdog path uses (see calculate_mirrored_quantity_for_batch's
    # own docstring): equal |source_qty|, same direction, same lot_size.
    # Found necessary via a real incident: a genuine equal-quantity
    # multi-leg position (matched exactly like the live-mirroring case)
    # still came out with different quantities on B when corrected via
    # reconciliation, because reconciliation had its own separate,
    # still-independent per-symbol sizing loop that this fix never
    # reached the first time around.
    eligible_symbols = []
    for symbol in all_symbols:
        if _recently_touched(db, symbol, source_account.id, dest_account.id):
            continue
        if _recently_watchdog_halted(db, symbol):
            continue
        if source_positions.get(symbol, 0) == 0:
            continue
        eligible_symbols.append(symbol)

    groups: dict[tuple, list[str]] = {}
    for symbol in eligible_symbols:
        source_qty = source_positions[symbol]
        key = (abs(source_qty), "BUY" if source_qty > 0 else "SELL", get_lot_size(symbol))
        groups.setdefault(key, []).append(symbol)

    for (abs_qty, txn_type, lot_size), symbols_in_group in groups.items():
        logger.info(
            "RECONCILIATION GROUPING key=(qty=%s, txn=%s, lot_size=%s) -> symbols=%s%s",
            abs_qty, txn_type, lot_size, symbols_in_group,
            " (combined sizing will apply)" if len(symbols_in_group) >= 2 else " (single symbol, no combining)",
        )

    precomputed_by_symbol: dict[str, tuple[int, float, float]] = {}
    for (abs_qty, txn_type, lot_size), symbols_in_group in groups.items():
        if len(symbols_in_group) < 2:
            continue  # nothing to combine -- falls through to per-symbol sizing below
        from app.services.position_sizing import calculate_reconciliation_target_quantity, get_existing_position_margin

        a_current_fno_used = float(source_client.get_available_margin_details()["fno_margin_details"]["net_fno_margin_used"])
        # OPPOSITE direction (closing orders), not the same direction --
        # measures this group's real current cost by simulating closing
        # it, rather than the "add one more copy" trick used for a
        # brand-new trade (which doesn't apply here: this position
        # already exists, so there's a real, direct way to measure it --
        # see get_existing_position_margin's own docstring for why this
        # matters, found via a real incident where the doubling
        # assumption broke down for a large, already-existing position).
        closing_txn_type = "BUY" if txn_type == "SELL" else "SELL"
        closing_orders = [(s, abs_qty, closing_txn_type, "NRML") for s in symbols_in_group]
        logger.info(
            "RECONCILIATION COMBINED MARGIN REQUEST (close-simulation) symbols=%s qty_each=%s closing_txn=%s a_current_fno_used=%.2f",
            symbols_in_group, abs_qty, closing_txn_type, a_current_fno_used,
        )
        try:
            formula_total = get_existing_position_margin(source_client, closing_orders, source_client.SEGMENT_FNO, a_current_fno_used)
            batch_items = [{
                "trading_symbol": s, "entry_qty": abs_qty, "transaction_type": txn_type,
                "product": "NRML", "lot_size": lot_size,
            } for s in symbols_in_group]
            b_existing_qty_by_symbol = {s: abs(dest_positions.get(s, 0)) for s in symbols_in_group}
            result = calculate_reconciliation_target_quantity(source_client, dest_client, batch_items, a_current_fno_used, formula_total, b_existing_qty_by_symbol)
            if result is not None:
                for s in symbols_in_group:
                    precomputed_by_symbol[s] = result
                logger.info("RECONCILIATION BATCH SIZING symbols=%s -> %s (same for all)", symbols_in_group, result)
        except Exception as e:
            logger.warning("RECONCILIATION BATCH SIZING failed for symbols=%s, falling back to per-symbol: %s", symbols_in_group, e)

    for symbol in all_symbols:
        # Settle-time guard: skip any symbol we've touched (either side)
        # very recently. A sequence of partial exits on the same symbol
        # can take a little while to fully play out -- correcting mid-
        # sequence risks acting on a half-finished picture, then a LATER
        # partial exit's own natural processing tries to correct the
        # same gap again. Giving genuinely-finished sequences a head
        # start avoids that without needing to disable automation
        # entirely.
        if _recently_touched(db, symbol, source_account.id, dest_account.id):
            logger.info("RECONCILIATION SKIP symbol=%s -- settle-time guard (touched too recently)", symbol)
            continue

        # Watchdog-halt guard: never auto-correct a gap the watchdog
        # deliberately created. Reconciliation's expected-quantity
        # calculation uses the SAME sizing formula the watchdog just
        # flagged as untrustworthy for this specific trade -- "fixing"
        # the gap would just be that same formula overriding its own
        # safety check a cycle later, defeating the entire point of
        # having the watchdog. A halt means "not confident enough to
        # act automatically", and that stays true here too, not just at
        # the moment it fired.
        if _recently_watchdog_halted(db, symbol):
            logger.info("RECONCILIATION SKIP symbol=%s -- watchdog halt guard", symbol)
            continue

        source_qty = source_positions.get(symbol, 0)
        actual_dest_qty = dest_positions.get(symbol, 0)
        lot_size = get_lot_size(symbol)  # guaranteed not None -- already filtered above

        if source_qty == 0:
            # No current position on A -- expected is 0 (close out any
            # stale B position for this symbol). No capital calc needed.
            expected_dest_qty = 0
            pct_used = 0.0
            raw_calculated_qty = 0.0
        elif symbol in precomputed_by_symbol:
            # Part of a matched multi-leg group -- use the ONE combined
            # result calculated for the whole group above, instead of
            # this symbol's own independent calculation.
            unscaled_expected_qty, pct_used, unscaled_raw_qty = precomputed_by_symbol[symbol]
            raw_calculated_qty = unscaled_raw_qty * scale_multiplier
            expected_dest_qty = _floor_to_lot(int(unscaled_expected_qty * scale_multiplier), lot_size)
            if source_qty < 0:
                expected_dest_qty = -expected_dest_qty
        else:
            from app.services.position_sizing import calculate_reconciliation_target_quantity, get_existing_position_margin

            position_transaction_type = "BUY" if source_qty > 0 else "SELL"
            closing_txn_type = "SELL" if position_transaction_type == "BUY" else "BUY"
            a_current_fno_used = float(source_client.get_available_margin_details()["fno_margin_details"]["net_fno_margin_used"])

            try:
                formula_total = get_existing_position_margin(
                    source_client, [(symbol, abs(source_qty), closing_txn_type, "NRML")], source_client.SEGMENT_FNO, a_current_fno_used,
                )
                batch_items = [{
                    "trading_symbol": symbol, "entry_qty": abs(source_qty),
                    "transaction_type": position_transaction_type, "product": "NRML", "lot_size": lot_size,
                }]
                b_existing_qty_by_symbol = {symbol: abs(actual_dest_qty)}
                result = calculate_reconciliation_target_quantity(source_client, dest_client, batch_items, a_current_fno_used, formula_total, b_existing_qty_by_symbol)
                if result is None:
                    # Shouldn't happen for a single item (nothing to
                    # mismatch), but stay safe rather than crash.
                    unscaled_expected_qty, pct_used, unscaled_raw_qty = 0, 0.0, 0.0
                else:
                    unscaled_expected_qty, pct_used, unscaled_raw_qty = result
            except Exception as e:
                logger.warning("RECONCILIATION single-symbol sizing failed for %s: %s", symbol, e)
                unscaled_expected_qty, pct_used, unscaled_raw_qty = 0, 0.0, 0.0

            raw_calculated_qty = unscaled_raw_qty * scale_multiplier
            expected_dest_qty = _floor_to_lot(int(unscaled_expected_qty * scale_multiplier), lot_size)
            if source_qty < 0:
                expected_dest_qty = -expected_dest_qty

        diff = expected_dest_qty - actual_dest_qty
        if diff == 0:
            logger.info("RECONCILIATION OK symbol=%s expected=%s actual=%s -- matches", symbol, expected_dest_qty, actual_dest_qty)
            continue

        transaction_type = "BUY" if diff > 0 else "SELL"
        correction_qty = abs(diff)

        description = (
            f"{symbol}: expected {expected_dest_qty} on B (source qty {source_qty}, {pct_used:.1%} of A's capital), "
            f"actual {actual_dest_qty}. Correcting with {transaction_type} {correction_qty}."
        )
        logger.warning("RECONCILIATION MISMATCH %s", description)
        db.add(RiskEvent(
            event_type="reconciliation_mismatch_found",
            description=description,
            trading_symbol=symbol,
            quantity=diff,
        ))

        from app.services.position_sizing import get_capital_snapshot

        a_capital_snap, b_capital_snap = get_capital_snapshot(source_client, dest_client, transaction_type)

        # Respect trading_mode -- found via a direct question: this
        # previously called place_order() completely unconditionally,
        # regardless of Paper/Manual/Live, unlike every other real-money
        # action in the app (entries, exits, squareoff all already
        # checked this). Matches the same convention used everywhere
        # else: Paper logs only, Manual shows pending for the user to
        # place themselves, Live actually places it.
        if app_settings.trading_mode == "paper":
            logger.info("RECONCILIATION CORRECTION (paper mode -- not actually placed) symbol=%s txn=%s qty=%s", symbol, transaction_type, correction_qty)
            db.add(TradeCopy(
                source_account_id=source_account.id,
                source_groww_order_id="reconciliation",
                trading_symbol=symbol,
                transaction_type=transaction_type,
                source_fill_qty=0,
                mirrored_qty=correction_qty,
                ratio_used=pct_used,
                raw_calculated_qty=raw_calculated_qty,
                status="paper",
                is_correction=True,
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            corrections.append(f"{description} (PAPER MODE -- not actually placed)")
            continue

        if app_settings.trading_mode == "manual":
            logger.info("RECONCILIATION CORRECTION (manual mode -- awaiting user confirm) symbol=%s txn=%s qty=%s", symbol, transaction_type, correction_qty)
            db.add(TradeCopy(
                source_account_id=source_account.id,
                source_groww_order_id="reconciliation",
                trading_symbol=symbol,
                transaction_type=transaction_type,
                source_fill_qty=0,
                mirrored_qty=correction_qty,
                ratio_used=pct_used,
                raw_calculated_qty=raw_calculated_qty,
                status="pending_confirmation",
                is_correction=True,
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            corrections.append(f"{description} (MANUAL MODE -- place this yourself, then confirm)")
            continue

        try:
            logger.info("RECONCILIATION CORRECTION ATTEMPT symbol=%s txn=%s qty=%s", symbol, transaction_type, correction_qty)
            response = dest_client.place_order(
                trading_symbol=symbol,
                quantity=correction_qty,
                validity=dest_client.VALIDITY_DAY,
                exchange=get_exchange_for_client(symbol, dest_client),
                segment=dest_client.SEGMENT_FNO,
                product="NRML",
                order_type=dest_client.ORDER_TYPE_MARKET,
                transaction_type=transaction_type,
            )
            logger.info("RECONCILIATION CORRECTION SUCCESS symbol=%s dest_order_id=%s", symbol, response.get("groww_order_id") if isinstance(response, dict) else None)
            db.add(TradeCopy(
                source_account_id=source_account.id,
                source_groww_order_id="reconciliation",
                trading_symbol=symbol,
                transaction_type=transaction_type,
                source_fill_qty=0,
                mirrored_qty=correction_qty,
                ratio_used=pct_used,
                raw_calculated_qty=raw_calculated_qty,
                status="copied",
                is_correction=True,
                dest_groww_order_id=response.get("groww_order_id") if isinstance(response, dict) else None,
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            corrections.append(description)

            from app.services.whatsapp import send_alert

            send_alert(
                alert_type="reconciliation_correction",
                alert_key=f"reconciliation_correction:{symbol}",
                params=[symbol, transaction_type, str(correction_qty)],
            )
        except Exception as e:
            logger.error("RECONCILIATION CORRECTION FAILED symbol=%s qty=%s error=%s", symbol, correction_qty, str(e))
            db.add(TradeCopy(
                source_account_id=source_account.id,
                source_groww_order_id="reconciliation",
                trading_symbol=symbol,
                transaction_type=transaction_type,
                source_fill_qty=0,
                mirrored_qty=correction_qty,
                ratio_used=pct_used,
                raw_calculated_qty=raw_calculated_qty,
                status="failed",
                is_correction=True,
                error_message=str(e),
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))

    db.commit()
    return corrections


class ReconciliationService:
    def __init__(self):
        self._running = False
        self._thread: threading.Thread | None = None
        self._last_error: str | None = None
        self._last_run_corrections: list[str] = []

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def last_run_corrections(self) -> list[str]:
        return self._last_run_corrections

    def start(self):
        if self._running:
            raise ValueError("Reconciliation service is already running. Call /reconciliation/stop first to restart it.")
        self._running = True
        self._last_error = None
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False

    def _loop(self):
        from app.db.models.settings import SETTINGS_SINGLETON_ID, AppSettings

        while self._running:
            db = SessionLocal()
            try:
                app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
                if app_settings and app_settings.sync_enabled:
                    self._last_run_corrections = run_reconciliation_pass(db)
            except Exception as e:
                self._last_error = f"Reconciliation error: {e}\n{traceback.format_exc()}"
            finally:
                db.close()
            time_module.sleep(POLL_INTERVAL_SECONDS)


reconciliation_service = ReconciliationService()
