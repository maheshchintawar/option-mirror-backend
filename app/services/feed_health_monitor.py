"""
Watches for the feed genuinely going silent during market hours,
combined with Groww's own NATS connection having recently reported an
error -- found necessary via a real incident where the underlying feed
connection failed repeatedly for over two minutes during market hours,
completely invisible until logging happened to surface it by chance.

Deliberately requires BOTH signals together (long silence AND a recent
connection error), not silence alone -- silence alone can't distinguish
"the feed is down" from "nothing has traded in a while", which would be
a real, constant source of false alarms on an ordinary quiet period.
"""

import logging
import threading
import time as time_module
from datetime import datetime, time as dt_time, timedelta, timezone

from app.services.copy_engine import copy_engine

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 30
SILENCE_THRESHOLD_SECONDS = 180  # 3 minutes of zero events
NATS_ERROR_RELEVANCE_SECONDS = 300  # a NATS error counts as "still relevant" for this long
ALERT_THROTTLE_SECONDS = 3600  # don't re-alert more than once an hour while the issue persists

MARKET_OPEN = dt_time(9, 15)
MARKET_CLOSE = dt_time(15, 30)
IST = timezone(timedelta(hours=5, minutes=30))


def _is_market_hours(now: datetime) -> bool:
    # Same caveat as scheduler.py's own reminders: Mon-Fri by clock time
    # only, doesn't know about NSE holidays.
    if now.weekday() >= 5:
        return False
    return MARKET_OPEN <= now.time() <= MARKET_CLOSE


class FeedHealthMonitor:
    def __init__(self):
        self._thread: threading.Thread | None = None
        self._running = False
        self._last_alert_at: float | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        logger.info("FEED HEALTH MONITOR started")

    def stop(self):
        self._running = False
        logger.info("FEED HEALTH MONITOR stopped")

    def _loop(self):
        while self._running:
            try:
                self._check()
            except Exception as e:
                logger.error("FEED HEALTH MONITOR check failed: %s", e)
            time_module.sleep(POLL_INTERVAL_SECONDS)

    def _check(self):
        now_ist = datetime.now(IST)

        if not copy_engine.is_running:
            return  # nothing to monitor if the engine itself isn't running
        if not _is_market_hours(now_ist):
            return

        now = time_module.time()
        last_event_at = copy_engine.last_event_received_at
        last_nats_error_at = copy_engine.last_nats_error_at

        if last_event_at is None:
            # Engine just started, hasn't received anything yet at all --
            # not necessarily a problem, give it a normal chance first.
            return

        silence_seconds = now - last_event_at
        if silence_seconds < SILENCE_THRESHOLD_SECONDS:
            return

        if last_nats_error_at is None or (now - last_nats_error_at) > NATS_ERROR_RELEVANCE_SECONDS:
            # Long silence, but no recent connection error on record --
            # more likely genuinely quiet trading than a real outage.
            # Deliberately doesn't alert on silence alone.
            return

        if self._last_alert_at is not None and (now - self._last_alert_at) < ALERT_THROTTLE_SECONDS:
            return

        logger.warning(
            "FEED HEALTH ALERT -- %.0fs since last event, NATS error %.0fs ago, during market hours",
            silence_seconds, now - last_nats_error_at,
        )

        from app.services.whatsapp import send_alert

        send_alert(
            alert_type="trade_failed",
            alert_key=f"feed_health:{now_ist.date().isoformat()}:{int(now // ALERT_THROTTLE_SECONDS)}",
            params=[
                "FEED HEALTH", "WARNING", "0",
                f"No events received for {int(silence_seconds/60)} min, and the feed connection reported an error "
                f"{int((now - last_nats_error_at)/60)} min ago. The feed may be down -- check the app.",
            ],
        )
        self._last_alert_at = now


feed_health_monitor = FeedHealthMonitor()
