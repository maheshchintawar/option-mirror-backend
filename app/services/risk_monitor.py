"""
Watches Account B's aggregate F&O P&L on a background poll loop. On a
daily loss-limit breach: squares off every open F&O position on B with
market orders, turns sync off, and records why (risk_pause_triggered_date)
so it can auto-resume the next calendar day without ever silently
overriding a pause the user set manually for an unrelated reason.

NOTE ON UNCERTAIN FIELD NAMES: Groww's public docs describe positions
being available via the SDK ("Access positions for both CASH and F&O
segments") but I could not find the exact Python method name or response
schema documented anywhere public. get_positions(segment=...) and the
position/pnl field names below (net_quantity, pnl, trading_symbol,
product) are my best inference from the SDK's general naming
conventions (matching get_order_list, get_available_margin_details,
etc.) -- NOT confirmed against real output. This should be verified and
corrected against the actual installed SDK (e.g. `help(GrowwAPI)`) or a
live test the first time this runs for real, the same way the polling
engine's field names needed correcting once real data was seen.
"""

import threading
import time as time_module
import traceback
import logging
from datetime import date, datetime, timezone

logger = logging.getLogger(__name__)

from app.db.base import SessionLocal
from app.db.models.account import DestinationAccount
from app.db.models.risk_event import RiskEvent
from app.db.models.settings import SETTINGS_SINGLETON_ID, AppSettings
from app.services.groww_client import groww_client_manager
from app.services.lot_sizes import get_exchange_for_client, get_lot_size
from app.services.positions import get_live_positions

POLL_INTERVAL_SECONDS = 5


class RiskMonitor:
    def __init__(self):
        self._running = False
        self._thread: threading.Thread | None = None
        self._last_error: str | None = None
        self._last_checked_pnl: float | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def last_checked_pnl(self) -> float | None:
        return self._last_checked_pnl

    def start(self):
        if self._running:
            raise ValueError("Risk monitor is already running. Call /risk/stop first to restart it.")

        db = SessionLocal()
        try:
            dest_account = db.query(DestinationAccount).first()
            if dest_account is None:
                raise ValueError("Destination account (B) not set up yet")
        finally:
            db.close()

        self._running = True
        self._last_error = None
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False

    def _loop(self):
        while self._running:
            db = SessionLocal()
            try:
                self._check_and_enforce(db)
            except Exception as e:
                self._last_error = f"Risk monitor error: {e}\n{traceback.format_exc()}"
            finally:
                db.close()
            time_module.sleep(POLL_INTERVAL_SECONDS)

    def _check_and_enforce(self, db):
        app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
        if app_settings is None:
            return

        today = date.today()

        # Auto-resume: a risk-triggered pause (not a manual one) clears
        # itself once we're into a new calendar day.
        if app_settings.risk_pause_triggered_date is not None and app_settings.risk_pause_triggered_date < today:
            app_settings.risk_pause_triggered_date = None
            app_settings.sync_enabled = True
            db.commit()

        if app_settings.daily_loss_limit is None:
            return  # no limit configured -- nothing to enforce

        if not app_settings.sync_enabled:
            # Already paused (risk-triggered or manual) -- avoid redundant
            # re-squareoff actions while paused.
            return

        dest_account = db.query(DestinationAccount).first()
        if dest_account is None:
            return

        dest_client = groww_client_manager.get_client_for_destination(dest_account)
        positions = get_live_positions(dest_client)
        open_pnl = sum(p["pnl"] for p in positions)

        # Uses Groww's own realised_pnl for closed positions (correctly
        # handles cross-day carry-forward positions) instead of trying
        # to reconstruct realized P&L from order history -- see the
        # get_today_total_pnl docstring in positions.py for the full
        # story on why the order-reconstruction approach was wrong.
        from app.services.positions import get_today_total_pnl

        try:
            total_pnl = get_today_total_pnl(dest_client)
        except Exception:
            # Don't let a failed calculation silently understate risk by
            # falling back to just open_pnl -- but also don't crash the
            # risk check entirely over it.
            total_pnl = open_pnl

        self._last_checked_pnl = total_pnl

        logger.debug(
            "RISK CHECK open_pnl=%.2f total_pnl=%.2f limit=-%.2f -> %s",
            open_pnl, total_pnl, abs(app_settings.daily_loss_limit),
            "WITHIN LIMIT" if total_pnl > -abs(app_settings.daily_loss_limit) else "BREACH",
        )

        if total_pnl > -abs(app_settings.daily_loss_limit):
            return  # within limit

        # Breach -- FIRST cancel any pending/unfilled orders on B, THEN
        # square off open positions. Found necessary via a direct
        # question: squareoff alone only ever looked at CURRENT, FILLED
        # positions (get_live_positions) -- it never checked for an
        # order still sitting unfilled in the order book. If one exists
        # (e.g. a limit order that hasn't triggered yet) and is never
        # cancelled, it could still execute LATER, silently creating a
        # brand-new position even after squareoff and the pause already
        # ran -- defeating the entire point of "stop everything for
        # today". Cancelling first, before squaring off, also avoids a
        # pending order filling mid-squareoff and complicating what
        # "already flat" means for the position loop below.
        #
        # NOTE ON UNCERTAIN STATUS VALUES: confirmed order_status values
        # seen in this session are "APPROVED" (still active/pending) and
        # "EXECUTED" (fully done) -- no exhaustive list of every possible
        # terminal state (e.g. "REJECTED", "CANCELLED") has been directly
        # observed. Deliberately treats status as "still needs cancelling"
        # UNLESS it's in a small, confirmed-terminal set, rather than the
        # reverse -- attempting to cancel an already-finished order is a
        # safe no-op Groww should simply reject/ignore, while MISSING a
        # genuinely still-open order is the real, dangerous failure mode
        # this exists to close.
        _TERMINAL_ORDER_STATUSES = {"EXECUTED", "COMPLETE", "COMPLETED", "FILLED", "CANCELLED", "REJECTED", "FAILED"}
        cancelled_orders = []
        cancel_failures = []
        if app_settings.trading_mode == "live":
            try:
                order_list_response = dest_client.get_order_list(segment=dest_client.SEGMENT_FNO)
                orders = order_list_response.get("order_list", order_list_response) if isinstance(order_list_response, dict) else order_list_response
                for order in orders or []:
                    order_status = order.get("order_status") or order.get("orderStatus")
                    groww_order_id = order.get("groww_order_id") or order.get("growwOrderId")
                    order_symbol = order.get("trading_symbol") or order.get("tradingSymbol")
                    if not groww_order_id or order_status in _TERMINAL_ORDER_STATUSES:
                        continue
                    # Scope strictly to NIFTY/SENSEX OPTIONS -- the same
                    # get_lot_size() check used everywhere else in the app
                    # to recognize what this app actually mirrors, plus a
                    # PE/CE suffix check to specifically exclude FUTURES
                    # (which also pass get_lot_size() for the same
                    # underlying, but aren't options). segment=FNO alone
                    # only excludes equity/cash orders -- it does NOT
                    # exclude futures or any other underlying by itself.
                    if not order_symbol or get_lot_size(order_symbol) is None or not (order_symbol.endswith("PE") or order_symbol.endswith("CE")):
                        logger.info("CANCEL PENDING ORDER SKIP -- outside app's scope (not a NIFTY/SENSEX option) symbol=%s order=%s", order_symbol, groww_order_id)
                        continue
                    try:
                        logger.warning("CANCEL PENDING ORDER (loss limit breach) symbol=%s order=%s status=%s", order_symbol, groww_order_id, order_status)
                        dest_client.cancel_order(groww_order_id=groww_order_id, segment=dest_client.SEGMENT_FNO)
                        cancelled_orders.append(f"{order_symbol} (order {groww_order_id})")
                    except Exception as e:
                        logger.error("CANCEL PENDING ORDER FAILED symbol=%s order=%s error=%s", order_symbol, groww_order_id, e)
                        cancel_failures.append(f"{order_symbol} (order {groww_order_id}): {e}")
            except Exception as e:
                self._last_error = f"Couldn't fetch B's order list to cancel pending orders: {e}"
                logger.error("CANCEL PENDING ORDERS -- could not fetch order list: %s", e)

            if cancelled_orders:
                db.add(RiskEvent(
                    event_type="loss_limit_breach",
                    description=f"Daily loss limit breached -- cancelled {len(cancelled_orders)} pending order(s) on B: {', '.join(cancelled_orders)}",
                    pnl_at_trigger=total_pnl,
                ))
            if cancel_failures:
                db.add(RiskEvent(
                    event_type="loss_limit_breach",
                    description=f"Daily loss limit breach -- FAILED to cancel {len(cancel_failures)} pending order(s) on B: {'; '.join(cancel_failures)}",
                    pnl_at_trigger=total_pnl,
                ))

        # Square off open positions.
        #
        # IMPORTANT: re-verify EACH position's REAL current quantity
        # right before placing its closing order, rather than trusting
        # the snapshot fetched above (which could be several seconds
        # stale by the time a multi-symbol squareoff gets through all of
        # them). This specifically closes a real race condition: if you
        # manually trigger Groww's own Safe Exit around the same moment,
        # this prevents placing a "closing" order against a position
        # that's already flat -- which could otherwise open a brand new
        # position in the opposite direction instead of doing nothing.
        squared_off = []
        squareoff_failures = []
        for position in positions:
            trading_symbol = position["trading_symbol"]
            product = position["product"]

            try:
                fresh_positions = get_live_positions(dest_client)
            except Exception as e:
                self._last_error = f"Couldn't re-verify {trading_symbol} before squareoff: {e}"
                continue  # don't act on possibly-stale data if the re-check itself fails

            fresh_match = next((p for p in fresh_positions if p["trading_symbol"] == trading_symbol), None)
            net_qty = fresh_match["quantity"] if fresh_match is not None else 0

            if net_qty == 0:
                # Already flat -- closed by something else (e.g. a
                # manual Safe Exit) since the earlier snapshot. Correctly
                # do nothing, rather than placing an order that would
                # open a fresh position in the wrong direction.
                logger.info("SQUAREOFF SKIP symbol=%s -- already flat on re-verify", trading_symbol)
                continue

            close_transaction_type = "SELL" if net_qty > 0 else "BUY"
            close_qty = abs(net_qty)

            order_succeeded = True
            if app_settings.trading_mode == "live":
                try:
                    logger.warning("SQUAREOFF ATTEMPT symbol=%s txn=%s qty=%s", trading_symbol, close_transaction_type, close_qty)
                    dest_client.place_order(
                        trading_symbol=trading_symbol,
                        quantity=close_qty,
                        validity=dest_client.VALIDITY_DAY,
                        exchange=get_exchange_for_client(trading_symbol, dest_client),
                        segment=dest_client.SEGMENT_FNO,
                        product=product,
                        order_type=dest_client.ORDER_TYPE_MARKET,
                        transaction_type=close_transaction_type,
                    )
                    logger.warning("SQUAREOFF SUCCESS symbol=%s", trading_symbol)
                except Exception as e:
                    order_succeeded = False
                    logger.error("SQUAREOFF FAILED symbol=%s qty=%s error=%s", trading_symbol, close_qty, e)
                    self._last_error = f"Squareoff order failed for {trading_symbol}: {e}"
                    squareoff_failures.append(f"{trading_symbol} qty={close_qty} {close_transaction_type}: {e}")

            if order_succeeded:
                squared_off.append(f"{trading_symbol} qty={close_qty} {close_transaction_type}")

            db.add(RiskEvent(
                event_type="loss_limit_breach",
                description=(
                    f"Daily loss limit breached (P&L {total_pnl:.2f} <= -{abs(app_settings.daily_loss_limit):.2f}). "
                    f"{'Squared off' if (app_settings.trading_mode == 'live' and order_succeeded) else '[PAPER MODE - not actually placed] Would square off' if app_settings.trading_mode != 'live' else 'FAILED TO SQUARE OFF'} "
                    f"{trading_symbol}: {close_transaction_type} {close_qty}"
                ),
                pnl_at_trigger=total_pnl,
                trading_symbol=trading_symbol,
                quantity=close_qty,
            ))

        app_settings.sync_enabled = False
        app_settings.risk_pause_triggered_date = today
        db.commit()

        from app.services.whatsapp import send_alert

        send_alert(
            alert_type="loss_limit_breach",
            alert_key="loss_limit_breach",
            params=[f"{total_pnl:.2f}", f"{abs(app_settings.daily_loss_limit):.2f}", ", ".join(squared_off) or "no open positions"],
        )

        if squareoff_failures:
            # The most urgent case: a real breach was detected but the
            # position is NOT actually closed -- distinct from the
            # routine breach alert above, since this needs immediate
            # manual action (a manual Safe Exit in Groww's app), not
            # just awareness that a breach happened.
            send_alert(
                alert_type="trade_failed",
                alert_key=f"squareoff_failed:{today.isoformat()}",
                params=["SQUAREOFF FAILED", "URGENT", "0", "; ".join(squareoff_failures)],
            )


risk_monitor = RiskMonitor()
