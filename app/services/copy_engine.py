"""
The order-listener / copy engine.

Flow per fill event:
  1. GrowwFeed pushes an FNO order-update event (qty, filledQty, orderStatus,
     growwOrderId, contractId, product, ...) -- NOTE: no transaction_type.
  2. We look up (and cache in SourceOrderFillState) the order's
     transaction_type + trading_symbol via one order-detail lookup per
     new order id, so we don't re-fetch on every partial-fill tick.
  3. delta = new filled_qty - last_known_filled_qty. If delta <= 0,
     nothing new happened (duplicate/late event) -- ignore.
  4. mirrored_qty = floor_to_lot(delta * ratio). If that rounds to 0,
     skip and log (status="skipped") rather than silently drop it.
  5. If trading_mode == "paper": log a TradeCopy row (status="paper"),
     no real order placed. If "live": place the mirrored order on
     Account B, log the result (status="copied" or "failed").

Threading model: GrowwFeed's subscribe call is documented as blocking,
so it runs in its own daemon thread. The callback only enqueues the raw
event onto a queue.Queue; a single separate worker thread drains that
queue and does all the actual processing, in order, one event at a time.
A single-consumer queue is what gives us "no race conditions / strict
ordering" per source account.
"""

import queue
import threading
import time as time_module
import traceback
import logging
from types import SimpleNamespace

logger = logging.getLogger(__name__)

from growwapi import GrowwFeed

from app.db.base import SessionLocal
from app.db.models.account import DestinationAccount, SourceAccount
from app.db.models.settings import SETTINGS_SINGLETON_ID, AppSettings
from app.db.models.trade import SourceOrderFillState, TradeCopy
from app.services.groww_client import groww_client_manager
from app.services.lot_sizes import get_lot_size, get_exchange_for_client, get_exchange_name
from app.services.ratio import ratio_service


def _floor_to_lot(qty: int, lot_size: int) -> int:
    return (qty // lot_size) * lot_size


# --- Entry watchdog: an independent safety net, additive on top of the
# existing sizing engine, not a replacement for it. Exits already have a
# real-world cap (checked against B's actual live position before
# placing); entries never had an equivalent, since there's nothing real
# yet to check a calculated quantity against. This closes that gap using
# a genuinely different signal: A's OWN real capital, observed before
# and after a batch of entries, cross-checked against what the existing
# formula (unchanged, untouched) calculated it should have used. If they
# roughly agree, the batch proceeds exactly as it always would have. If
# they disagree, the whole batch is halted and alerted on instead of
# placed -- a gate, never a corrector; it can't know what the "right"
# quantity should have been, only whether the formula's own answer looks
# sane against independent reality.
#
# Batching (not per-order): entries from separate orders arriving close
# together (e.g. two legs of a basket) are grouped into one batch, since
# capital is a single account-level number that can't be cleanly split
# per-symbol if orders overlap in time. WATCHDOG_SILENCE_SECONDS extends
# on every new arrival (debounce); WATCHDOG_HARDCAP_SECONDS closes the
# batch regardless, so a genuinely busy burst can't delay mirroring
# indefinitely.
WATCHDOG_SILENCE_SECONDS = 0.5
WATCHDOG_HARDCAP_SECONDS = 2.0
# How far the formula's implied total may differ from what was actually
# observed on A's capital before being treated as a real problem, not
# normal price movement in the gap between calculation and observation.
# A starting point, not measured from real data yet -- check_order_timing_gaps.py-style
# empirical validation against real trading days is still pending.
WATCHDOG_TOLERANCE_PCT = 0.15


def _get(d: dict, *keys, default=None):
    """Try several possible key names in order; return the first present."""
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


class CopyEngine:
    def __init__(self):
        self._queue: queue.Queue = queue.Queue()
        self._feed_thread: threading.Thread | None = None
        self._worker_thread: threading.Thread | None = None
        self._running = False
        self._feed = None
        self._active_source_account_id: str | None = None
        self._last_error: str | None = None
        # Diagnostics: updated unconditionally, before any filtering, so we
        # can tell "is any data arriving at all" apart from "data arrives
        # but gets filtered out" -- the two look identical from outside
        # without this.
        self._raw_events_received = 0
        self._last_raw_meta: dict | None = None
        self._last_processed_debug: dict | None = None
        self._last_classification_debug: dict | None = None
        self._mode: str = "feed"
        # Feed health tracking: when did we last actually hear ANYTHING
        # from the feed, and when did Groww's own underlying connection
        # last report an error/disconnect? Combining both -- long
        # silence AND a recent connection error -- gives a much more
        # reliable "the feed is genuinely down" signal than silence
        # alone, which can't tell "feed is down" apart from "nothing has
        # traded in a while" (a real, false-positive-prone ambiguity).
        self._last_event_received_at: float | None = None
        self._last_nats_error_at: float | None = None

        # Entry watchdog state -- see the module-level docstring above
        # _floor_to_lot for the full design rationale.
        self._watchdog_lock = threading.Lock()
        self._watchdog_batch: list[dict] = []
        self._watchdog_batch_before_margin: float | None = None
        self._watchdog_silence_timer: threading.Timer | None = None
        self._watchdog_hardcap_timer: threading.Timer | None = None
        self._last_watchdog_debug: dict | None = None
        # Persists the real margin-used value observed after the MOST
        # RECENT mirror action of any kind (entry OR exit), reused
        # directly as the next entry-batch's "before" baseline --
        # critical because reconstructing "before" via
        # get_order_margin_details() would use the SAME function the
        # cross-check is meant to audit; if THAT function has a bug
        # (exactly like the real portfolio-inclusive margin bug found
        # earlier this session), both sides of the comparison would be
        # wrong in the same way and the check would never catch it.
        #
        # IMPORTANT: this must be refreshed after EVERY mirror action,
        # not just after watchdog batches -- confirmed via a real
        # incident where every single watchdog check failed, 100% of the
        # time, because exits (which bypass the watchdog entirely, via
        # their own separate real-position cap) were never updating this
        # value, leaving it stale by the time the next entry came in.
        self._last_known_a_margin_used: float | None = None

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def last_watchdog_debug(self) -> dict | None:
        return self._last_watchdog_debug

    @property
    def raw_events_received(self) -> int:
        return self._raw_events_received

    @property
    def last_event_received_at(self) -> float | None:
        return self._last_event_received_at

    @property
    def last_nats_error_at(self) -> float | None:
        return self._last_nats_error_at

    def record_nats_error(self):
        self._last_nats_error_at = time_module.time()

    @property
    def last_raw_meta(self) -> dict | None:
        return self._last_raw_meta

    @property
    def last_processed_debug(self) -> dict | None:
        return self._last_processed_debug

    @property
    def last_classification_debug(self) -> dict | None:
        return self._last_classification_debug

    @property
    def last_error(self) -> str | None:
        return self._last_error

    # ---------- lifecycle ----------

    def start(self, mode: str = "feed"):
        logger.info("ENGINE START requested mode=%s", mode)
        if self._running:
            logger.warning("ENGINE START rejected -- already running in mode=%s", self._mode)
            raise ValueError(
                f"Engine is already running in '{self._mode}' mode. "
                "Call /engine/stop first if you want to restart it (e.g. to switch modes)."
            )
        if mode not in ("feed", "polling", "position_feed_diagnostic"):
            raise ValueError("mode must be 'feed', 'polling', or 'position_feed_diagnostic'")

        # Reset diagnostics so raw_events_received reliably answers "did
        # this genuinely just (re)start" -- previously this stayed stale
        # across restarts, which is exactly what caused confusion about
        # whether a restart had actually taken effect.
        self._raw_events_received = 0
        self._last_raw_meta = None

        db = SessionLocal()
        try:
            source_account = db.query(SourceAccount).filter(SourceAccount.is_active == True).first()  # noqa: E712
            if source_account is None:
                logger.error("ENGINE START FAILED -- no active source account")
                raise ValueError("No active source account -- activate one before starting the engine")
            dest_account = db.query(DestinationAccount).first()
            if dest_account is None:
                logger.error("ENGINE START FAILED -- no destination account configured")
                raise ValueError("Destination account (B) not set up yet")

            self._active_source_account_id = source_account.id
            logger.info("ENGINE START -- active source account label=%s id=%s", source_account.label, source_account.id)
            source_client = groww_client_manager.get_client_for_source(source_account)

            # Capture A's real margin RIGHT NOW, before any trade has
            # been processed this session -- a genuinely independent
            # baseline for the watchdog's very first batch, closing the
            # "cold-start gap" flagged earlier: without this, the first
            # batch after any restart has no prior observation to use,
            # so it falls back to reconstructing a baseline from ONLY
            # the first-arriving leg of that batch -- which is wrong for
            # a genuine multi-leg basket, since the reconstruction can't
            # see the other legs yet (they haven't arrived within the
            # batching window when the reconstruction runs). Confirmed
            # via a real incident: a fresh restart's first trade was a
            # 2-leg SENSEX basket, and the single-leg reconstruction
            # baseline mismatched the correctly batch-aware formula
            # total by 28.3%, falsely halting a legitimate basket order.
            # A failure here doesn't block startup -- it just means this
            # session's first batch falls back to reconstruction, same
            # as before this fix existed.
            try:
                margin_details = source_client.get_available_margin_details()["fno_margin_details"]
                self._last_known_a_margin_used = abs(float(margin_details["net_fno_margin_used"]))
                logger.info("ENGINE START -- captured initial A margin baseline=%.2f", self._last_known_a_margin_used)
            except Exception as e:
                logger.warning("ENGINE START -- could not capture initial A margin baseline (will reconstruct on first batch instead): %s", e)
        finally:
            db.close()

        self._mode = mode
        self._running = True
        self._last_error = None
        logger.info("ENGINE START SUCCESS mode=%s", mode)

        # Always turn the risk monitor on when the engine starts, and
        # reset the daily loss limit to a standard 15,000 -- regardless
        # of which mode (feed/polling) or trading mode (paper/manual/
        # live) this is. Per direct instruction: this should be a
        # simple, predictable starting point every time the engine
        # starts, not dependent on any of those other settings. Once
        # started this way, the risk monitor can still be independently
        # turned on/off afterward via its own /risk/start, /risk/stop --
        # this only fires at the MOMENT the engine starts, it doesn't
        # force it to stay on for the rest of the session.
        db2 = SessionLocal()
        try:
            app_settings = db2.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
            if app_settings is not None:
                app_settings.daily_loss_limit = 15000.0
                app_settings.risk_monitor_should_run = True
                db2.commit()
                logger.info("ENGINE START -- reset daily_loss_limit to 15000")
        except Exception as e:
            logger.warning("ENGINE START -- could not reset daily_loss_limit: %s", e)
        finally:
            db2.close()

        try:
            from app.services.risk_monitor import risk_monitor

            if not risk_monitor.is_running:
                risk_monitor.start()
                logger.info("ENGINE START -- risk monitor started")
        except Exception as e:
            logger.warning("ENGINE START -- could not start risk monitor: %s", e)

        self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self._worker_thread.start()

        if mode == "feed":
            self._feed_thread = threading.Thread(
                target=self._feed_loop, args=(source_client,), daemon=True
            )
            self._feed_thread.start()
        elif mode == "polling":
            self._feed_thread = threading.Thread(
                target=self._polling_loop, args=(source_client,), daemon=True
            )
            self._feed_thread.start()
        else:  # position_feed_diagnostic
            self._feed_thread = threading.Thread(
                target=self._position_feed_diagnostic_loop, args=(source_client,), daemon=True
            )
            self._feed_thread.start()

    def stop(self):
        logger.info("ENGINE STOP requested (was running=%s, mode=%s)", self._running, self._mode)
        self._running = False
        if self._feed is not None:
            try:
                if self._mode == "position_feed_diagnostic":
                    self._feed.unsubscribe_fno_position_updates()
                else:
                    self._feed.unsubscribe_fno_order_updates()
            except Exception:
                pass
        self._feed = None
        # Worker thread exits on its own once _running is False and it
        # drains a poison-pill None from the queue.
        self._queue.put(None)

        # A pending watchdog batch's timers are independent threading.Timer
        # objects -- they don't know or care that the engine just
        # stopped, and would otherwise fire later regardless, potentially
        # placing a real order on B after the user believes everything is
        # off. Cancel them, and record whatever was pending as skipped
        # rather than silently discarding it (matches this session's
        # standing rule: never let a pending trade vanish with no trace).
        with self._watchdog_lock:
            if self._watchdog_silence_timer is not None:
                self._watchdog_silence_timer.cancel()
                self._watchdog_silence_timer = None
            if self._watchdog_hardcap_timer is not None:
                self._watchdog_hardcap_timer.cancel()
                self._watchdog_hardcap_timer = None
            stranded_batch = self._watchdog_batch
            self._watchdog_batch = []
            self._watchdog_batch_before_margin = None

        if stranded_batch:
            db = SessionLocal()
            try:
                for item in stranded_batch:
                    db.add(TradeCopy(
                        source_account_id=item["source_account_id"],
                        source_groww_order_id=item["groww_order_id"],
                        trading_symbol=item["trading_symbol"],
                        transaction_type=item["transaction_type"],
                        source_fill_qty=item["entry_qty"],
                        mirrored_qty=0,
                        ratio_used=0,
                        price=_safe_float(item["update"].get("avgFillPrice")),
                        status="skipped",
                        error_message="Engine stopped while this entry was pending in the watchdog batch -- never evaluated or placed. Reconciliation should catch this if enabled; otherwise resync manually.",
                    ))
                db.commit()
            finally:
                db.close()

    # ---------- feed thread ----------

    def _feed_loop(self, source_client):
        try:
            self._feed = GrowwFeed(source_client)

            def on_data_received(meta):
                # Record every raw callback invocation FIRST, unconditionally
                # -- before any filtering -- so /engine/status can show
                # whether the feed is receiving anything at all, separate
                # from whether our filter logic matches it correctly.
                self._raw_events_received += 1
                self._last_event_received_at = time_module.time()
                self._last_raw_meta = dict(meta) if meta else meta

                try:
                    # Originally this only queued the event when
                    # meta["feed_type"] == "order_updates" and
                    # meta["segment"] == source_client.SEGMENT_FNO, per
                    # Groww's documented example. That filter is removed
                    # here: since we only ever called
                    # subscribe_fno_order_updates() (not any other feed
                    # type), every callback on this subscription should
                    # already be an FNO order update, and if the exact
                    # string value of SEGMENT_FNO or "order_updates" was
                    # even slightly different from what Groww actually
                    # sends, the filter would silently swallow every
                    # event with no error -- exactly the symptom being
                    # debugged. Calling get_fno_order_update() directly
                    # and catching any resulting error is safer.
                    update = self._feed.get_fno_order_update()
                    self._queue.put(update)
                except Exception as e:
                    logger.error("FEED CALLBACK ERROR: %s\n%s", e, traceback.format_exc())
                    self._last_error = f"Callback error: {e}\n{traceback.format_exc()}"

            # Blocking call -- this thread parks here until unsubscribe/disconnect.
            self._feed.subscribe_fno_order_updates(on_data_received=on_data_received)
            # subscribe_fno_order_updates() only REGISTERS the callback --
            # consume() is what actually starts pulling messages off the
            # connection and dispatching them. Without this, the
            # connection sat idle/retrying and no event ever reached our
            # callback, regardless of whether the underlying trade was
            # placed manually or via the API. This was the real root
            # cause of everything diagnosed as "push feed doesn't cover
            # manual trades" -- it wasn't a Groww API limitation at all.
            self._feed.consume()
        except Exception as e:
            logger.error("FEED LOOP CRASHED -- engine stopping: %s\n%s", e, traceback.format_exc())
            self._last_error = f"Feed error: {e}\n{traceback.format_exc()}"
            self._running = False

    # ---------- position-update feed (diagnostic mode) ----------
    #
    # Groww has a SEPARATE push feed for FNO position updates
    # (subscribe_fno_position_updates), distinct from order updates.
    # Docs describe it as firing on "creation and execution of
    # derivatives positions" -- there's a real chance this covers
    # manually-placed trades even though the order-update feed didn't.
    # This mode is intentionally diagnostic only: it does NOT attempt to
    # parse fields or mirror anything yet, since Groww's docs don't show
    # the actual payload shape for get_fno_position_update(). It just
    # proves whether this feed fires at all for a manual trade, and
    # captures the real payload via last_raw_meta so accurate parsing
    # logic can be built next, instead of guessing field names again.

    def _position_feed_diagnostic_loop(self, source_client):
        try:
            self._feed = GrowwFeed(source_client)

            def on_data_received(meta):
                self._raw_events_received += 1
                self._last_event_received_at = time_module.time()
                try:
                    position_update = self._feed.get_fno_position_update()
                    self._last_raw_meta = {
                        "callback_meta": dict(meta) if meta else meta,
                        "position_update": position_update,
                    }
                except Exception as e:
                    logger.error("POSITION FEED CALLBACK ERROR: %s\n%s", e, traceback.format_exc())
                    self._last_error = f"Position feed callback error: {e}\n{traceback.format_exc()}"

            self._feed.subscribe_fno_position_updates(on_data_received=on_data_received)
            self._feed.consume()
        except Exception as e:
            logger.error("POSITION FEED LOOP CRASHED -- engine stopping: %s\n%s", e, traceback.format_exc())
            self._last_error = f"Position feed error: {e}\n{traceback.format_exc()}"
            self._running = False

    # ---------- polling thread (fallback when the push feed doesn't cover
    # manually-placed orders, or while static IP / feed access is unresolved) ----------

    POLL_INTERVAL_SECONDS = 2  # Groww's documented Non-Trading limit is 10/sec, 250/min -- comfortably safe at this pace for a single clean instance

    def _polling_loop(self, source_client):
        """
        Periodically calls get_order_list() and diffs against what we've
        already seen (via SourceOrderFillState, same table the feed path
        uses) to detect new fills. Field names here are defensive/
        multi-key since REST responses use snake_case
        (filled_quantity/groww_order_id/...) while the feed uses
        camelCase (filledQty/growwOrderId/...) per Groww's own docs
        examples -- _get() below tries several key variants so a naming
        mismatch doesn't silently drop everything the way the feed
        filter bug did earlier.
        """
        while self._running:
            try:
                response = source_client.get_order_list(segment=source_client.SEGMENT_FNO, timeout=5)
                orders = response.get("order_list", response) if isinstance(response, dict) else response

                self._raw_events_received += 1
                self._last_event_received_at = time_module.time()
                self._last_raw_meta = {"polled_order_count": len(orders) if orders else 0}

                for order in orders or []:
                    normalized = {
                        "growwOrderId": _get(order, "groww_order_id", "growwOrderId"),
                        "filledQty": _get(order, "filled_quantity", "filledQty", default=0),
                        "orderStatus": _get(order, "order_status", "orderStatus"),
                        "contractId": _get(order, "trading_symbol", "contractId"),
                        "product": _get(order, "product"),
                        "avgFillPrice": _get(order, "average_fill_price", "avgFillPrice"),
                        "transaction_type": _get(order, "transaction_type"),
                        # Field names here are best-effort guesses (not yet
                        # confirmed against a real polling response, unlike
                        # the fields above) -- needed so completion
                        # detection (waiting for an order to fully settle
                        # before calculating sizing) also works correctly
                        # in polling mode, not just feed mode.
                        "remainingQty": _get(order, "remaining_quantity", "remainingQty", "pending_quantity"),
                        "qty": _get(order, "quantity", "qty", "order_quantity", default=0),
                    }
                    if normalized["growwOrderId"]:
                        self._queue.put(normalized)
            except Exception as e:
                logger.error("POLLING ERROR: %s\n%s", e, traceback.format_exc())
                self._last_error = f"Polling error: {e}\n{traceback.format_exc()}"

            time_module.sleep(self.POLL_INTERVAL_SECONDS)



    def _worker_loop(self):
        while True:
            item = self._queue.get()
            if item is None or not self._running:
                break
            try:
                self._process_update(item)
            except Exception as e:
                # Top-level catch-all for the ENTIRE event-processing
                # pipeline -- anything not caught by a more specific
                # inner try/except lands here. Found via a real incident:
                # this previously only set self._last_error, meaning a
                # failure here made the log file go completely silent
                # right in the middle of processing an event, with zero
                # trace of what happened or why.
                logger.error("WORKER LOOP PROCESSING ERROR: %s\n%s", e, traceback.format_exc())
                self._last_error = f"Processing error: {e}\n{traceback.format_exc()}"

    def _process_update(self, update: dict):
        db = SessionLocal()
        try:
            groww_order_id = update["growwOrderId"]
            new_filled_qty = int(update.get("filledQty", 0))
            contract_id = update.get("contractId")
            product = update.get("product")

            logger.info(
                "EVENT RECEIVED order=%s symbol=%s filledQty=%s status=%s remainingQty=%s txn=%s",
                groww_order_id, contract_id, new_filled_qty, update.get("orderStatus"),
                update.get("remainingQty"), update.get("transactionType") or update.get("transaction_type"),
            )

            state = db.query(SourceOrderFillState).filter(SourceOrderFillState.groww_order_id == groww_order_id).first()

            if state is None:
                # Polling mode already gives us transaction_type directly
                # from get_order_list() -- only fall back to the extra
                # order-detail lookup (feed mode) when it's genuinely
                # missing.
                # Confirmed from real feed data: the order-update event
                # includes direction under "transactionType" (camelCase),
                # not "transaction_type" -- checking both means this
                # works whether the event came from the feed (camelCase)
                # or polling's normalized dict (snake_case).
                transaction_type = update.get("transactionType") or update.get("transaction_type")
                trading_symbol = contract_id
                resolved_product = product

                if not transaction_type:
                    source_account = db.query(SourceAccount).filter(
                        SourceAccount.id == self._active_source_account_id
                    ).first()
                    source_client = groww_client_manager.get_client_for_source(source_account)
                    order_detail = source_client.get_order_detail(groww_order_id=groww_order_id, segment=source_client.SEGMENT_FNO)
                    transaction_type = order_detail.get("transaction_type")
                    trading_symbol = trading_symbol or order_detail.get("trading_symbol")
                    resolved_product = resolved_product or order_detail.get("product")

                state = SourceOrderFillState(
                    source_account_id=self._active_source_account_id,
                    groww_order_id=groww_order_id,
                    trading_symbol=trading_symbol,
                    transaction_type=transaction_type,
                    product=resolved_product,
                    last_filled_qty=0,
                    order_status=update.get("orderStatus", "OPEN"),
                    pending_entry_qty=0,
                    pending_exit_qty=0,
                    exit_position_before=None,
                    total_order_qty=0,
                )
                db.add(state)

            previous_filled_qty = state.last_filled_qty
            delta = new_filled_qty - previous_filled_qty
            state.last_filled_qty = new_filled_qty
            state.order_status = update.get("orderStatus", state.order_status)

            logger.info(
                "DELTA order=%s symbol=%s previous_filled=%s new_filled=%s delta=%s",
                groww_order_id, state.trading_symbol, previous_filled_qty, new_filled_qty, delta,
            )

            # Debug visibility into every processed event's delta
            # calculation -- exposed via GET /engine/status so we can see
            # exactly why an event did or didn't trigger a mirror,
            # without guessing.
            self._last_processed_debug = {
                "groww_order_id": groww_order_id,
                "trading_symbol": state.trading_symbol,
                "new_filled_qty": new_filled_qty,
                "previous_filled_qty": previous_filled_qty,
                "delta": delta,
                "order_status": update.get("orderStatus"),
                "remaining_qty": update.get("remainingQty"),
                "total_order_qty": update.get("qty"),
            }

            if delta <= 0:
                order_seems_complete = update.get("remainingQty") == 0 or update.get("orderStatus") in ("EXECUTED", "COMPLETE", "FILLED")
                if not order_seems_complete:
                    logger.info("NO-OP order=%s delta<=0 and order not yet complete -- ignoring", groww_order_id)
                    db.commit()
                    return  # nothing new, and not yet done -- true no-op event
                # No new fill quantity, but this event marks the order as
                # done -- still need to flush anything accumulated from
                # earlier tranches, in case the final confirmation arrives
                # as its own separate event rather than attached to the
                # last fill.

            self._classify_and_mirror(db, state, max(delta, 0), update)
            db.commit()
        finally:
            db.close()

    def _classify_and_mirror(self, db, state: SourceOrderFillState, delta_qty: int, update: dict):
        """
        Splits a fill into its entry portion and exit portion (a fill can
        be BOTH at once if it flips a position from long to short or vice
        versa), by comparing A's tracked position immediately before this
        fill against immediately after. Entries are sized by capital %
        (unchanged logic); exits are sized by "% of A's position closed",
        applied to B's own tracked position -- see position_sizing.py and
        position_tracking.py for the full rationale on each.

        IMPORTANT: entry/exit quantities are ACCUMULATED here but the
        actual capital-based sizing calculation is DEFERRED until the
        order is fully filled -- see the pending_entry_qty/pending_exit_qty
        docstring in trade.py for why: recalculating live margin on every
        fast partial tranche is fragile (confirmed via a real production
        over-mirror) since Groww's own account state can shift between
        rapid successive queries for reasons unrelated to this specific
        order. One calculation per order, done once it's fully settled,
        sidesteps that entirely.
        """
        lot_size = get_lot_size(state.trading_symbol)
        if lot_size is None:
            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=state.transaction_type,
                source_fill_qty=delta_qty,
                mirrored_qty=0,
                ratio_used=0,
                price=_safe_float(update.get("avgFillPrice")),
                status="skipped",
                error_message=f"Unknown lot size for underlying of {state.trading_symbol}",
            ))
            return

        source_account = db.query(SourceAccount).filter(SourceAccount.id == state.source_account_id).first()
        dest_account = db.query(DestinationAccount).first()
        source_client = groww_client_manager.get_client_for_source(source_account)

        from app.services.position_tracking import get_or_seed_source_position

        # Computed BEFORE the position lookup now (was after) -- the
        # lookup itself needs this event's own contribution to correctly
        # back it out of whatever Groww's live position returns, since
        # that live value always already reflects this trade (see
        # get_or_seed_source_position's own docstring for the real
        # incident that made this necessary).
        signed_delta = delta_qty if state.transaction_type == "BUY" else -delta_qty

        source_pos = get_or_seed_source_position(db, state.source_account_id, state.trading_symbol, source_client, signed_delta)
        position_before = source_pos.net_quantity
        position_after = position_before + signed_delta

        if position_before == 0 or (position_before > 0) == (signed_delta > 0):
            # Starting fresh, or adding to an existing same-direction
            # position -- pure entry, nothing being closed.
            entry_qty, exit_qty = abs(signed_delta), 0
        elif abs(signed_delta) <= abs(position_before):
            # Reducing an existing position without crossing zero -- pure exit.
            entry_qty, exit_qty = 0, abs(signed_delta)
        else:
            # Crosses zero: closes the entire existing position AND opens
            # a new one in the opposite direction (e.g. was long 50,
            # sold 100 -> closes the 50 long, opens a fresh 50 short).
            exit_qty = abs(position_before)
            entry_qty = abs(signed_delta) - exit_qty

        # Direct visibility into exactly what drove this classification --
        # exposed via GET /engine/status so a wrong call is caught with
        # real evidence next time, not reconstructed after the fact.
        self._last_classification_debug = {
            "groww_order_id": state.groww_order_id,
            "trading_symbol": state.trading_symbol,
            "transaction_type": state.transaction_type,
            "delta_qty": delta_qty,
            "position_before": position_before,
            "signed_delta": signed_delta,
            "position_after": position_after,
            "entry_qty": entry_qty,
            "exit_qty": exit_qty,
        }

        logger.info(
            "CLASSIFY order=%s symbol=%s txn=%s delta=%s position_before=%s position_after=%s entry_qty=%s exit_qty=%s",
            state.groww_order_id, state.trading_symbol, state.transaction_type, delta_qty,
            position_before, position_after, entry_qty, exit_qty,
        )

        # A's true position updates regardless of anything below -- this
        # must stay accurate even if sync is paused or something fails,
        # so future fills classify correctly.
        source_pos.net_quantity = position_after

        app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
        sync_enabled = app_settings.sync_enabled if app_settings else True

        if not sync_enabled:
            logger.info("SYNC PAUSED -- skipping order=%s symbol=%s", state.groww_order_id, state.trading_symbol)
            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=state.transaction_type,
                source_fill_qty=delta_qty,
                mirrored_qty=0,
                ratio_used=0,
                price=_safe_float(update.get("avgFillPrice")),
                status="skipped",
                error_message="Sync is currently paused",
            ))
            return

        # Accumulate -- don't calculate/mirror yet.
        if entry_qty > 0:
            state.pending_entry_qty += entry_qty
        if exit_qty > 0:
            if state.pending_exit_qty == 0:
                # First exit-contributing tranche for this order --
                # capture the baseline once, reused for every subsequent
                # tranche's contribution to this same batched exit.
                state.exit_position_before = position_before
            state.pending_exit_qty += exit_qty

        # Has this order fully settled? Prefer remainingQty (explicit,
        # direct signal) when present; fall back to comparing against
        # the order's own total qty otherwise.
        total_qty = int(update.get("qty", 0)) or state.total_order_qty
        state.total_order_qty = total_qty
        remaining_qty = update.get("remainingQty")
        order_status = update.get("orderStatus", state.order_status)

        if remaining_qty is not None:
            is_final = remaining_qty == 0
        elif total_qty > 0:
            is_final = state.last_filled_qty >= total_qty
        else:
            # Neither of the primary signals is available (e.g. an
            # unconfirmed polling-mode field name) -- fall back to
            # orderStatus, which is confirmed reliable in both feed and
            # polling modes.
            is_final = order_status in ("EXECUTED", "COMPLETE", "FILLED")

        if not is_final:
            logger.info(
                "TRANCHE order=%s symbol=%s not yet final -- accumulated pending_entry=%s pending_exit=%s, waiting for more",
                state.groww_order_id, state.trading_symbol, state.pending_entry_qty, state.pending_exit_qty,
            )
            return  # more tranches likely coming -- wait for them

        logger.info(
            "ORDER FINAL order=%s symbol=%s total_pending_entry=%s total_pending_exit=%s",
            state.groww_order_id, state.trading_symbol, state.pending_entry_qty, state.pending_exit_qty,
        )

        trading_mode = app_settings.trading_mode if app_settings else "paper"
        scale_multiplier = app_settings.current_scale_multiplier if app_settings else 1.0

        # Order fully settled -- do the ONE real calculation for each
        # portion now, using everything accumulated across all tranches.
        # Exit first (closing what's already open) -- exits already have
        # their own real-world cap (checked against B's actual position),
        # so no watchdog batching needed here, unchanged from before.
        if state.pending_exit_qty > 0:
            self._mirror_exit(db, state, state.pending_exit_qty, state.exit_position_before, update, dest_account, trading_mode, lot_size)

        # Entries go through the watchdog batch instead of mirroring
        # immediately -- see WATCHDOG_SILENCE_SECONDS/HARDCAP docstring
        # above _floor_to_lot for why.
        if state.pending_entry_qty > 0:
            self._add_to_watchdog_batch(
                db=db,
                trading_symbol=state.trading_symbol,
                transaction_type=state.transaction_type,
                product=state.product,
                source_account_id=state.source_account_id,
                groww_order_id=state.groww_order_id,
                entry_qty=state.pending_entry_qty,
                update=update,
                dest_account_id=dest_account.id,
                trading_mode=trading_mode,
                lot_size=lot_size,
                scale_multiplier=scale_multiplier,
            )

        # Reset now that this order's pending portions have been handled.
        state.pending_entry_qty = 0
        state.pending_exit_qty = 0
        state.exit_position_before = None

    def _add_to_watchdog_batch(
        self, db, trading_symbol: str, transaction_type: str, product: str, source_account_id: str,
        groww_order_id: str, entry_qty: int, update: dict, dest_account_id: str,
        trading_mode: str, lot_size: int, scale_multiplier: float,
    ):
        """
        Adds one order's entry portion to the current watchdog batch,
        starting a new batch (and capturing A's "before" capital) if
        none is currently open. Uses the CALLER's db session (the same
        one _process_update already has open) for anything that needs
        to write here -- opening a second, separate session and
        committing it while the caller's own session is still open
        caused real "database is locked" errors under SQLite (confirmed
        via testing), since SQLite doesn't handle concurrent write
        transactions the way a server database would.

        _close_watchdog_batch, in contrast, fires from a SEPARATE
        threading.Timer thread later, well after the caller's session
        has already been committed and closed -- that path correctly
        opens its own fresh session, since there's nothing to reuse by
        then.
        """
        with self._watchdog_lock:
            if not self._watchdog_batch:
                try:
                    source_account = db.query(SourceAccount).filter(SourceAccount.id == source_account_id).first()
                    source_client = groww_client_manager.get_client_for_source(source_account)

                    # Use the value refreshed after the most recent
                    # mirror action (entry or exit) if we have one --
                    # genuinely independent of get_order_margin_details().
                    # Only reconstruct (which DOES depend on that
                    # function) when we truly have no prior observation
                    # yet, e.g. right after a restart.
                    if self._last_known_a_margin_used is not None:
                        self._watchdog_batch_before_margin = self._last_known_a_margin_used
                        logger.info(
                            "WATCHDOG BASELINE symbol=%s using last-known real margin=%.2f",
                            trading_symbol, self._watchdog_batch_before_margin,
                        )
                    else:
                        from app.services.position_sizing import _get_incremental_order_margin

                        margin_details = source_client.get_available_margin_details()["fno_margin_details"]
                        current_margin = abs(float(margin_details["net_fno_margin_used"]))
                        item1_incremental = _get_incremental_order_margin(
                            source_client, trading_symbol, entry_qty, transaction_type, product,
                            get_exchange_for_client(trading_symbol, source_client), source_client.SEGMENT_FNO, current_margin,
                        )
                        self._watchdog_batch_before_margin = current_margin - item1_incremental
                        logger.info(
                            "WATCHDOG BASELINE symbol=%s no prior observation -- reconstructed current=%.2f item1_incremental=%.2f -> before=%.2f",
                            trading_symbol, current_margin, item1_incremental, self._watchdog_batch_before_margin,
                        )
                except Exception as e:
                    # Couldn't even start the batch (e.g. a network
                    # error) -- record THIS item as failed rather than
                    # letting the exception propagate and silently lose
                    # it with no trace. Uses the caller's own db session
                    # (see docstring) -- the caller commits it afterward.
                    #
                    # Found via a real incident: this previously only
                    # set self._last_error (visible via the API) without
                    # ever calling logger.error() -- meaning the log file
                    # itself just went silent right after "ORDER FINAL",
                    # with zero trace of what happened, even though the
                    # failure WAS being recorded correctly as a "failed"
                    # trade the whole time.
                    logger.error("WATCHDOG BATCH COULD NOT START symbol=%s error=%s\n%s", trading_symbol, e, traceback.format_exc())
                    self._last_error = f"Watchdog batch could not start: {e}"
                    db.add(TradeCopy(
                        source_account_id=source_account_id,
                        source_groww_order_id=groww_order_id,
                        trading_symbol=trading_symbol,
                        transaction_type=transaction_type,
                        source_fill_qty=entry_qty,
                        mirrored_qty=0,
                        ratio_used=0,
                        price=_safe_float(update.get("avgFillPrice")),
                        status="failed",
                        error_message=f"Watchdog batch could not start: {e}",
                    ))
                    return

                self._watchdog_hardcap_timer = threading.Timer(WATCHDOG_HARDCAP_SECONDS, self._close_watchdog_batch)
                self._watchdog_hardcap_timer.daemon = True
                self._watchdog_hardcap_timer.start()

                logger.info(
                    "WATCHDOG BATCH START symbol=%s before_margin=%.2f",
                    trading_symbol, self._watchdog_batch_before_margin,
                )

            self._watchdog_batch.append({
                "trading_symbol": trading_symbol,
                "transaction_type": transaction_type,
                "product": product,
                "source_account_id": source_account_id,
                "groww_order_id": groww_order_id,
                "entry_qty": entry_qty,
                "update": update,
                "dest_account_id": dest_account_id,
                "trading_mode": trading_mode,
                "lot_size": lot_size,
                "scale_multiplier": scale_multiplier,
            })
            logger.info(
                "WATCHDOG BATCH ADD symbol=%s entry_qty=%s -- batch now has %s item(s)",
                trading_symbol, entry_qty, len(self._watchdog_batch),
            )

            # Debounce: extend the silence window on every new arrival.
            if self._watchdog_silence_timer is not None:
                self._watchdog_silence_timer.cancel()
            self._watchdog_silence_timer = threading.Timer(WATCHDOG_SILENCE_SECONDS, self._close_watchdog_batch)
            self._watchdog_silence_timer.daemon = True
            self._watchdog_silence_timer.start()

    def _close_watchdog_batch(self):
        """
        Fires when either timer wins the race (silence elapsed, or the
        hard cap reached). Whichever fires first grabs the batch and
        clears state under the lock; the other timer's callback, if it
        also fires, finds an empty batch and does nothing -- this is the
        mechanism that prevents double-processing.
        """
        with self._watchdog_lock:
            if not self._watchdog_batch:
                return  # already closed by the other timer
            batch = self._watchdog_batch
            before_margin = self._watchdog_batch_before_margin
            self._watchdog_batch = []
            self._watchdog_batch_before_margin = None
            if self._watchdog_silence_timer is not None:
                self._watchdog_silence_timer.cancel()
                self._watchdog_silence_timer = None
            if self._watchdog_hardcap_timer is not None:
                self._watchdog_hardcap_timer.cancel()
                self._watchdog_hardcap_timer = None

        self._process_watchdog_batch(batch, before_margin)

    def _process_watchdog_batch(self, batch: list[dict], before_margin: float):
        from app.services.position_sizing import _get_incremental_order_margin

        db = SessionLocal()
        try:
            try:
                source_account_id = batch[0]["source_account_id"]
                source_account = db.query(SourceAccount).filter(SourceAccount.id == source_account_id).first()
                source_client = groww_client_manager.get_client_for_source(source_account)

                after_margin_details = source_client.get_available_margin_details()["fno_margin_details"]
                after_margin = abs(float(after_margin_details["net_fno_margin_used"]))
                observed_delta = after_margin - before_margin

                self._last_known_a_margin_used = after_margin

                # Formula's implied total: the WHOLE batch's combined
                # incremental margin, calculated in ONE request -- not
                # each item's own SEPARATELY-calculated incremental
                # margin summed together. Found necessary via a real
                # incident: summing independent per-leg calculations
                # can't see a genuine cross-margin/hedging discount
                # Groww's own SPAN margining gives a combined multi-leg
                # basket (e.g. a strangle), which caused a real, correct
                # basket order to be falsely halted at a ~2x mismatch.
                # See _get_incremental_batch_margin's own docstring.
                #
                # IMPORTANT: the reference point for "current portfolio
                # state" here must be after_margin (the real, current
                # state, which by now already reflects every item in
                # this batch), matching the SAME "duplicate order costs
                # the same" logic position_sizing.py already relies on --
                # get_order_margin_details() itself is portfolio-
                # inclusive, queried against whatever the CURRENT real
                # state is, so the current_fno_margin_used argument must
                # be that same current state, not the batch's earlier
                # before-baseline.
                from app.services.position_sizing import _get_incremental_batch_margin

                batch_orders = [{
                    "trading_symbol": item["trading_symbol"],
                    "quantity": item["entry_qty"],
                    "transaction_type": item["transaction_type"],
                    "order_type": source_client.ORDER_TYPE_MARKET,
                    "product": item["product"],
                    "exchange": get_exchange_for_client(item["trading_symbol"], source_client),
                    "price": 0,
                    "segment": source_client.SEGMENT_FNO,
                } for item in batch]
                formula_total = _get_incremental_batch_margin(source_client, batch_orders, after_margin)

                is_hedge_batch = formula_total == 0.0
                if formula_total > 0:
                    pct_diff = abs(observed_delta - formula_total) / formula_total
                elif is_hedge_batch:
                    # A genuine hedge/offsetting batch -- Groww's own
                    # margin calc says this trade needs zero or negative
                    # additional margin (it reduces overall portfolio
                    # risk rather than consuming more), which is exactly
                    # why calculate_hedge_quantity switched to a
                    # different sizing approach for it. The normal "is
                    # observed capital movement close to the formula's
                    # prediction" check is meaningless here -- there's no
                    # formula prediction to compare against, by design,
                    # not because anything went wrong. Pass rather than
                    # treating this as an unmeasurable mismatch (which
                    # previously halted every hedge trade, 100% of the
                    # time, regardless of how correctly it was sized).
                    pct_diff = 0.0
                else:
                    # Formula thinks nothing was used but something WAS
                    # observed -- can't express as a %, treat as a hard
                    # mismatch rather than dividing by zero.
                    pct_diff = float("inf") if observed_delta > 0 else 0.0

                passed = pct_diff <= WATCHDOG_TOLERANCE_PCT

                logger.info(
                    "WATCHDOG CHECK symbols=%s before=%.2f after=%.2f observed_delta=%.2f formula_total=%.2f pct_diff=%.1f%% tolerance=%.0f%% hedge_batch=%s -> %s",
                    [item["trading_symbol"] for item in batch], before_margin, after_margin,
                    observed_delta, formula_total, pct_diff * 100, WATCHDOG_TOLERANCE_PCT * 100, is_hedge_batch,
                    "PASS" if passed else "HALT",
                )

                self._last_watchdog_debug = {
                    "batch_size": len(batch),
                    "symbols": [item["trading_symbol"] for item in batch],
                    "before_margin": before_margin,
                    "after_margin": after_margin,
                    "observed_delta": observed_delta,
                    "formula_total": formula_total,
                    "pct_diff": pct_diff,
                    "passed": passed,
                }

                if passed:
                    precomputed_sizing = None
                    if len(batch) > 1 and not ratio_service.has_manual_override():
                        # Multi-leg batch -- try whole-basket sizing so
                        # every leg gets the SAME quantity (matching A's
                        # own equal-quantity legs) instead of each leg
                        # rounding to its own, possibly different,
                        # independently-calculated number. Falls back to
                        # per-leg sizing (precomputed_sizing stays None)
                        # if the legs don't share lot_size/transaction_type/
                        # entry_qty -- see calculate_mirrored_quantity_for_batch's
                        # own docstring.
                        from app.services.position_sizing import calculate_mirrored_quantity_for_batch

                        dest_client = groww_client_manager.get_client_for_destination(
                            db.query(DestinationAccount).filter(DestinationAccount.id == batch[0]["dest_account_id"]).first()
                        )
                        precomputed_sizing = calculate_mirrored_quantity_for_batch(
                            source_client, dest_client, batch, after_margin, formula_total,
                        )
                        if precomputed_sizing is not None:
                            mirrored_qty, ratio, raw_qty = precomputed_sizing
                            precomputed_sizing = (
                                _floor_to_lot(int(mirrored_qty * batch[0]["scale_multiplier"]), batch[0]["lot_size"]),
                                ratio,
                                raw_qty * batch[0]["scale_multiplier"],
                            )

                    for item in batch:
                        logger.info("WATCHDOG MIRRORING symbol=%s entry_qty=%s", item["trading_symbol"], item["entry_qty"])
                        self._mirror_entry_from_batch_item(db, item, precomputed_sizing)
                else:
                    logger.warning(
                        "WATCHDOG HALT -- placing NOTHING on B for symbols=%s",
                        [item["trading_symbol"] for item in batch],
                    )
                    self._halt_watchdog_batch(db, batch, observed_delta, formula_total, pct_diff)
            except Exception as e:
                # A failure ANYWHERE in the watchdog check itself (a
                # network error calling get_available_margin_details,
                # source account missing, etc.) must never mean the
                # batch's entries just silently vanish with no trace --
                # record each as failed, matching this session's standing
                # rule for every other failure path.
                logger.error("WATCHDOG BATCH PROCESSING FAILED symbols=%s error=%s\n%s", [item["trading_symbol"] for item in batch], e, traceback.format_exc())
                self._last_error = f"Watchdog batch processing failed: {e}"
                for item in batch:
                    db.add(TradeCopy(
                        source_account_id=item["source_account_id"],
                        source_groww_order_id=item["groww_order_id"],
                        trading_symbol=item["trading_symbol"],
                        transaction_type=item["transaction_type"],
                        source_fill_qty=item["entry_qty"],
                        mirrored_qty=0,
                        ratio_used=0,
                        price=_safe_float(item["update"].get("avgFillPrice")),
                        status="failed",
                        error_message=f"Watchdog check itself failed: {e}",
                    ))

            db.commit()
        finally:
            db.close()

    def _mirror_entry_from_batch_item(self, db, item: dict, precomputed_sizing: tuple[int, float, float] | None = None):
        state_stub = SimpleNamespace(
            source_account_id=item["source_account_id"],
            groww_order_id=item["groww_order_id"],
            trading_symbol=item["trading_symbol"],
            transaction_type=item["transaction_type"],
            product=item["product"],
        )
        dest_account = db.query(DestinationAccount).filter(DestinationAccount.id == item["dest_account_id"]).first()
        source_account = db.query(SourceAccount).filter(SourceAccount.id == item["source_account_id"]).first()
        self._mirror_entry(
            db, state_stub, item["entry_qty"], item["update"], source_account, dest_account,
            item["trading_mode"], item["lot_size"], item["scale_multiplier"], precomputed_sizing,
        )

    def _halt_watchdog_batch(self, db, batch: list[dict], observed_delta: float, formula_total: float, pct_diff: float):
        """
        The formula's own numbers don't roughly match what actually
        happened on A's capital -- halt the WHOLE batch rather than
        placing anything on B, and alert. This never tries to guess a
        "corrected" quantity: there's no way to know what the right
        answer should have been from this check alone, only that the
        formula's answer doesn't look trustworthy right now.
        """
        from app.services.whatsapp import send_alert
        from app.services.position_sizing import get_capital_snapshot

        reason = (
            f"Watchdog halted {len(batch)} entry order(s): formula calculated "
            f"Rs.{formula_total:,.2f} total incremental margin on A, but observed "
            f"Rs.{observed_delta:,.2f} actually consumed ({pct_diff*100:.1f}% difference, "
            f"tolerance {WATCHDOG_TOLERANCE_PCT*100:.0f}%). Nothing placed on B for this batch."
        )

        try:
            source_account = db.query(SourceAccount).filter(SourceAccount.id == batch[0]["source_account_id"]).first()
            dest_account = db.query(DestinationAccount).filter(DestinationAccount.id == batch[0]["dest_account_id"]).first()
            source_client = groww_client_manager.get_client_for_source(source_account)
            dest_client = groww_client_manager.get_client_for_destination(dest_account)
            a_capital_snap, b_capital_snap = get_capital_snapshot(source_client, dest_client, batch[0]["transaction_type"])
        except Exception:
            a_capital_snap, b_capital_snap = None, None

        for item in batch:
            db.add(TradeCopy(
                source_account_id=item["source_account_id"],
                source_groww_order_id=item["groww_order_id"],
                trading_symbol=item["trading_symbol"],
                transaction_type=item["transaction_type"],
                source_fill_qty=item["entry_qty"],
                mirrored_qty=0,
                ratio_used=0,
                price=_safe_float(item["update"].get("avgFillPrice")),
                status="skipped",
                error_message=reason,
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))

        symbols = ", ".join(item["trading_symbol"] for item in batch)
        send_alert(
            alert_type="trade_failed",
            alert_key=f"watchdog_halt:{symbols}",
            params=["WATCHDOG HALT", symbols, "0", reason],
        )

    def _mirror_exit(self, db, state: SourceOrderFillState, exit_qty: int, position_before: int, update: dict, dest_account, trading_mode: str, lot_size: int):
        from app.services.position_tracking import get_or_seed_dest_position
        from app.services.position_sizing import get_capital_snapshot

        dest_client = groww_client_manager.get_client_for_destination(dest_account)
        dest_pos = get_or_seed_dest_position(db, dest_account.id, state.trading_symbol, dest_client, paper_mode=(trading_mode == "paper"))

        source_account = db.query(SourceAccount).filter(SourceAccount.id == state.source_account_id).first()
        source_client = groww_client_manager.get_client_for_source(source_account)

        # Refresh the watchdog's persisted "last known A margin" here too
        # -- exits change A's real margin usage (freeing it up) but
        # bypass the watchdog entirely (they have their own separate
        # real-position cap instead), so without this refresh the
        # watchdog's baseline would go stale every time an exit happens
        # in between entries. Confirmed via a real incident: this gap
        # caused every single watchdog check in a live session to
        # falsely halt, 100% of the time.
        try:
            margin_details = source_client.get_available_margin_details()["fno_margin_details"]
            self._last_known_a_margin_used = abs(float(margin_details["net_fno_margin_used"]))
            logger.info("WATCHDOG BASELINE REFRESH (after exit) symbol=%s new_baseline=%.2f", state.trading_symbol, self._last_known_a_margin_used)
        except Exception as e:
            # Don't let a failed refresh block the exit itself -- the
            # NEXT entry's watchdog will just fall back to reconstruction
            # if this value is still None, or use a slightly stale one
            # otherwise. Either is better than blocking the exit.
            logger.warning("WATCHDOG BASELINE REFRESH failed after exit for symbol=%s: %s", state.trading_symbol, e)

        a_capital_snap, b_capital_snap = get_capital_snapshot(source_client, dest_client, state.transaction_type)

        if dest_pos.net_quantity == 0:
            logger.warning(
                "EXIT SKIP symbol=%s -- B has no tracked position to exit (order=%s)",
                state.trading_symbol, state.groww_order_id,
            )
            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=state.transaction_type,
                source_fill_qty=exit_qty,
                mirrored_qty=0,
                ratio_used=0,
                price=_safe_float(update.get("avgFillPrice")),
                status="skipped",
                error_message="B has no tracked position in this symbol to exit",
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            return

        fraction_closed = exit_qty / abs(position_before)
        raw_exit_qty_on_b = fraction_closed * abs(dest_pos.net_quantity)
        exit_qty_on_b = _floor_to_lot(int(raw_exit_qty_on_b), lot_size)
        exit_qty_on_b = min(exit_qty_on_b, abs(dest_pos.net_quantity))  # never exit more than B is tracked to hold

        logger.info(
            "EXIT CALC symbol=%s position_before=%s exit_qty=%s fraction_closed=%.4f b_tracked_qty=%s raw_exit_on_b=%.2f exit_qty_on_b=%s",
            state.trading_symbol, position_before, exit_qty, fraction_closed, dest_pos.net_quantity, raw_exit_qty_on_b, exit_qty_on_b,
        )

        if exit_qty_on_b <= 0:
            logger.warning("EXIT SKIP symbol=%s -- rounded down to less than one lot", state.trading_symbol)
            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=state.transaction_type,
                source_fill_qty=exit_qty,
                mirrored_qty=0,
                ratio_used=fraction_closed,
                raw_calculated_qty=raw_exit_qty_on_b,
                price=_safe_float(update.get("avgFillPrice")),
                status="skipped",
                error_message="Exit fraction rounded down to less than one lot on B",
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            return

        # Direction that REDUCES B's tracked position toward zero.
        exit_transaction_type = "SELL" if dest_pos.net_quantity > 0 else "BUY"

        if trading_mode == "manual":
            # Doesn't place anything, doesn't update tracking yet -- shows
            # up on the dashboard awaiting the user's explicit confirm
            # (POST /trades/{id}/confirm) once they've placed it
            # themselves. Tracking only updates on that confirm, so the
            # NEXT order correctly waits for real confirmation rather
            # than assuming this one happened.
            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=exit_transaction_type,
                source_fill_qty=exit_qty,
                mirrored_qty=exit_qty_on_b,
                ratio_used=fraction_closed,
                raw_calculated_qty=raw_exit_qty_on_b,
                price=_safe_float(update.get("avgFillPrice")),
                status="pending_confirmation",
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            return

        if trading_mode == "paper":
            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=exit_transaction_type,
                source_fill_qty=exit_qty,
                mirrored_qty=exit_qty_on_b,
                ratio_used=fraction_closed,
                raw_calculated_qty=raw_exit_qty_on_b,
                price=_safe_float(update.get("avgFillPrice")),
                status="paper",
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            # Keep paper-mode tracking self-consistent for further testing.
            dest_pos.net_quantity += exit_qty_on_b if exit_transaction_type == "BUY" else -exit_qty_on_b
            return

        try:
            logger.info(
                "EXIT PLACE ATTEMPT symbol=%s txn=%s qty=%s (order=%s)",
                state.trading_symbol, exit_transaction_type, exit_qty_on_b, state.groww_order_id,
            )
            response = dest_client.place_order(
                trading_symbol=state.trading_symbol,
                quantity=exit_qty_on_b,
                validity=dest_client.VALIDITY_DAY,
                exchange=get_exchange_for_client(state.trading_symbol, dest_client),
                segment=dest_client.SEGMENT_FNO,
                product=state.product,
                order_type=dest_client.ORDER_TYPE_MARKET,
                transaction_type=exit_transaction_type,
            )
            logger.info(
                "EXIT PLACE SUCCESS symbol=%s dest_order_id=%s",
                state.trading_symbol, response.get("groww_order_id") if isinstance(response, dict) else None,
            )
            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=exit_transaction_type,
                source_fill_qty=exit_qty,
                mirrored_qty=exit_qty_on_b,
                ratio_used=fraction_closed,
                raw_calculated_qty=raw_exit_qty_on_b,
                price=_safe_float(update.get("avgFillPrice")),
                status="copied",
                dest_groww_order_id=response.get("groww_order_id") if isinstance(response, dict) else None,
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            dest_pos.net_quantity += exit_qty_on_b if exit_transaction_type == "BUY" else -exit_qty_on_b
        except Exception as e:
            error_str = str(e)
            logger.error("EXIT PLACE FAILED symbol=%s qty=%s error=%s", state.trading_symbol, exit_qty_on_b, error_str)

            from app.services.whatsapp import send_alert

            send_alert(
                alert_type="trade_failed",
                alert_key=f"trade_failed:{state.trading_symbol}",
                params=[state.trading_symbol, exit_transaction_type, str(exit_qty_on_b), error_str],
            )

            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=exit_transaction_type,
                source_fill_qty=exit_qty,
                mirrored_qty=exit_qty_on_b,
                ratio_used=fraction_closed,
                raw_calculated_qty=raw_exit_qty_on_b,
                price=_safe_float(update.get("avgFillPrice")),
                status="failed",
                error_message=error_str,
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            # Nothing actually happened on B -- don't update tracking.

    def _mirror_entry(self, db, state: SourceOrderFillState, entry_qty: int, update: dict, source_account, dest_account, trading_mode: str, lot_size: int, scale_multiplier: float, precomputed_sizing: tuple[int, float, float] | None = None):
        from app.services.position_tracking import get_or_seed_dest_position

        app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
        source_client = groww_client_manager.get_client_for_source(source_account)
        dest_client = groww_client_manager.get_client_for_destination(dest_account)

        if precomputed_sizing is not None:
            # Whole-basket sizing already calculated ONE combined result
            # for every leg of this batch (see
            # calculate_mirrored_quantity_for_batch's own docstring for
            # why) -- use it directly rather than recalculating this
            # leg's sizing independently, which is exactly what would
            # reintroduce the mismatched-legs problem this was built to
            # fix.
            mirrored_qty, ratio, raw_calculated_qty = precomputed_sizing
        elif ratio_service.has_manual_override():
            # Fast path: manual override skips live margin lookups
            # entirely (no extra Groww API calls) -- useful for paper
            # mode / testing without real account data driving sizing.
            ratio = ratio_service.get_ratio(source_account, dest_account)
            raw_calculated_qty = entry_qty * ratio * scale_multiplier
            mirrored_qty = _floor_to_lot(int(raw_calculated_qty), lot_size)
        else:
            # Real per-trade sizing: what % of A's capital did THIS
            # order use, deploy that same % of B's capital. See
            # position_sizing.py for the full rationale.
            #
            # entry_qty here is the order's FULL accumulated entry
            # quantity (accumulated across all its tranches by
            # _classify_and_mirror, which defers calling this until the
            # order is completely filled) -- so this is a single, direct
            # calculation, not a per-tranche one. See the
            # pending_entry_qty docstring in trade.py for why that
            # matters: recalculating live on every fast partial tranche
            # is fragile against Groww's own account state shifting
            # between rapid successive queries.
            from app.services.position_sizing import calculate_mirrored_quantity

            unscaled_mirrored_qty, ratio, unscaled_raw_qty = calculate_mirrored_quantity(
                source_client=source_client,
                dest_client=dest_client,
                trading_symbol=state.trading_symbol,
                transaction_type=state.transaction_type,
                product=state.product,
                # Was update.get("exchange", "NSE") -- Groww's feed event
                # payload never actually includes an "exchange" field
                # (confirmed: only transactionType/filledQty/remainingQty/
                # growwOrderId/contractId), so this silently fell back to
                # the hardcoded "NSE" default on every single call,
                # exactly like the other hardcoded-NSE bugs found via
                # today's SENSEX incident. Derives the real exchange from
                # the symbol itself instead.
                exchange=get_exchange_name(state.trading_symbol) or "NSE",
                segment=source_client.SEGMENT_FNO,
                delta_qty=entry_qty,
                lot_size=lot_size,
            )
            raw_calculated_qty = unscaled_raw_qty * scale_multiplier
            mirrored_qty = _floor_to_lot(int(unscaled_mirrored_qty * scale_multiplier), lot_size)

        logger.info(
            "ENTRY CALC symbol=%s txn=%s entry_qty=%s ratio_used=%.4f raw_calculated_qty=%.2f mirrored_qty=%s (override=%s)",
            state.trading_symbol, state.transaction_type, entry_qty, ratio, raw_calculated_qty, mirrored_qty,
            ratio_service.has_manual_override(),
        )

        from app.services.position_sizing import get_capital_snapshot

        a_capital_snap, b_capital_snap = get_capital_snapshot(source_client, dest_client, state.transaction_type)

        if mirrored_qty <= 0:
            logger.warning("ENTRY SKIP symbol=%s -- rounded down to less than one lot", state.trading_symbol)
            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=state.transaction_type,
                source_fill_qty=entry_qty,
                mirrored_qty=0,
                ratio_used=ratio,
                raw_calculated_qty=raw_calculated_qty,
                price=_safe_float(update.get("avgFillPrice")),
                status="skipped",
                error_message="Capital-scaled quantity rounded down to less than one lot",
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            return

        dest_pos = get_or_seed_dest_position(db, dest_account.id, state.trading_symbol, dest_client, paper_mode=(trading_mode == "paper"))
        # Entries move AWAY from zero, in the direction of this trade.
        position_delta = mirrored_qty if state.transaction_type == "BUY" else -mirrored_qty

        if trading_mode == "manual":
            # Same as the exit path's manual mode -- shows up pending on
            # the dashboard, tracking only updates once the user confirms
            # they've actually placed it in Groww's app themselves.
            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=state.transaction_type,
                source_fill_qty=entry_qty,
                mirrored_qty=mirrored_qty,
                ratio_used=ratio,
                raw_calculated_qty=raw_calculated_qty,
                price=_safe_float(update.get("avgFillPrice")),
                status="pending_confirmation",
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            logger.info("ENTRY RECORDED symbol=%s status=pending_confirmation mirrored_qty=%s", state.trading_symbol, mirrored_qty)
            return

        if trading_mode == "paper":
            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=state.transaction_type,
                source_fill_qty=entry_qty,
                mirrored_qty=mirrored_qty,
                ratio_used=ratio,
                raw_calculated_qty=raw_calculated_qty,
                price=_safe_float(update.get("avgFillPrice")),
                status="paper",
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            logger.info("ENTRY RECORDED symbol=%s status=paper mirrored_qty=%s", state.trading_symbol, mirrored_qty)
            # Keep paper-mode tracking self-consistent for further testing.
            dest_pos.net_quantity += position_delta
            return

        # Live mode: actually place the mirrored order on Account B.
        try:
            logger.info(
                "ENTRY PLACE ATTEMPT symbol=%s txn=%s qty=%s (order=%s)",
                state.trading_symbol, state.transaction_type, mirrored_qty, state.groww_order_id,
            )
            response = dest_client.place_order(
                trading_symbol=state.trading_symbol,
                quantity=mirrored_qty,
                validity=dest_client.VALIDITY_DAY,
                exchange=get_exchange_for_client(state.trading_symbol, dest_client),
                segment=dest_client.SEGMENT_FNO,
                product=state.product,
                order_type=dest_client.ORDER_TYPE_MARKET,
                transaction_type=state.transaction_type,
            )
            logger.info(
                "ENTRY PLACE SUCCESS symbol=%s dest_order_id=%s",
                state.trading_symbol, response.get("groww_order_id") if isinstance(response, dict) else None,
            )
            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=state.transaction_type,
                source_fill_qty=entry_qty,
                mirrored_qty=mirrored_qty,
                ratio_used=ratio,
                raw_calculated_qty=raw_calculated_qty,
                price=_safe_float(update.get("avgFillPrice")),
                status="copied",
                dest_groww_order_id=response.get("groww_order_id") if isinstance(response, dict) else None,
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            dest_pos.net_quantity += position_delta
        except Exception as e:
            error_str = str(e)
            logger.error("ENTRY PLACE FAILED symbol=%s qty=%s error=%s", state.trading_symbol, mirrored_qty, error_str)
            is_margin_error = "margin" in error_str.lower() or "insufficient" in error_str.lower() or "fund" in error_str.lower()

            from app.services.whatsapp import send_alert

            if is_margin_error and app_settings and app_settings.scale_down_pct:
                from app.db.models.risk_event import RiskEvent

                old_multiplier = app_settings.current_scale_multiplier
                app_settings.current_scale_multiplier = old_multiplier * (app_settings.scale_down_pct / 100.0)
                db.add(RiskEvent(
                    event_type="margin_scale_down",
                    description=(
                        f"Insufficient margin placing {state.trading_symbol} on B ({error_str}). "
                        f"Scale multiplier reduced {old_multiplier:.3f} -> {app_settings.current_scale_multiplier:.3f} "
                        f"for future trades (reset via /settings/reset-scale)."
                    ),
                    trading_symbol=state.trading_symbol,
                    quantity=mirrored_qty,
                ))
                send_alert(
                    alert_type="margin_scale_down",
                    alert_key="margin_scale_down",
                    params=[state.trading_symbol, f"{old_multiplier:.2f}", f"{app_settings.current_scale_multiplier:.2f}"],
                )
            else:
                send_alert(
                    alert_type="trade_failed",
                    alert_key=f"trade_failed:{state.trading_symbol}",
                    params=[state.trading_symbol, state.transaction_type, str(mirrored_qty), error_str],
                )

            db.add(TradeCopy(
                source_account_id=state.source_account_id,
                source_groww_order_id=state.groww_order_id,
                trading_symbol=state.trading_symbol,
                transaction_type=state.transaction_type,
                source_fill_qty=entry_qty,
                mirrored_qty=mirrored_qty,
                ratio_used=ratio,
                raw_calculated_qty=raw_calculated_qty,
                price=_safe_float(update.get("avgFillPrice")),
                status="failed",
                error_message=str(e),
                a_capital_snapshot=a_capital_snap,
                b_capital_snapshot=b_capital_snap,
            ))
            # Nothing actually happened on B -- don't update tracking.


def _safe_float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


# Process-wide singleton.
copy_engine = CopyEngine()
