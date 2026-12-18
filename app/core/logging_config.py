"""
Central logging setup. Writes to BOTH the console (unchanged from
before -- you still see everything in your terminal as usual) AND a
persistent, rotating log file on disk.

WHY THIS MATTERS FOR LIVE TESTING: today's whole session involved a lot
of "paste me the output of X" back and forth. With this in place, every
major decision the app makes -- every fill received, every entry/exit
classification, every watchdog check (pass or halt) with its exact
numbers, every reconciliation pass's per-symbol comparison, every risk
check -- gets written to logs/optionsmirror.log with a timestamp. During
live testing, you can just open that file (or grep it) and paste the
relevant section directly, instead of us going back and forth rebuilding
what happened from memory.

Rotates at 10MB, keeps 5 backups (~50MB total cap) so it doesn't grow
forever across many trading days.
"""

import logging
import logging.handlers
import os
import socket
import threading
import time


def _check_connectivity():
    """
    Runs in a background thread the moment a NATS error is seen -- tests
    whether OUR OWN internet is actually reachable at that exact instant,
    both generally and specifically to groww.in. This is the direct
    signal Groww's own bare "Error: " log line can't give us: if general
    internet is fine but groww.in specifically isn't, that points away
    from a local network problem; if BOTH fail, that's a real, concrete
    sign of a local network blip rather than a Groww-side issue.

    Deliberately short timeouts and a background thread -- this must
    never block the NATS client's own event loop while we test.
    """
    logger = logging.getLogger("app.core.connectivity_check")

    def check_host(host: str, port: int, label: str):
        start = time.time()
        try:
            with socket.create_connection((host, port), timeout=3):
                elapsed_ms = (time.time() - start) * 1000
                logger.info("CONNECTIVITY CHECK %s (%s:%s) -- REACHABLE in %.0fms", label, host, port, elapsed_ms)
        except Exception as e:
            elapsed_ms = (time.time() - start) * 1000
            logger.warning("CONNECTIVITY CHECK %s (%s:%s) -- FAILED after %.0fms: %s", label, host, port, elapsed_ms, e)

    def run_checks():
        # General internet reachability -- Google's public DNS, a
        # reliable, unrelated host that has nothing to do with Groww.
        check_host("8.8.8.8", 53, "general internet")
        # Groww's own domain specifically.
        check_host("groww.in", 443, "groww.in")

    threading.Thread(target=run_checks, daemon=True).start()


class _NatsErrorWatcher(logging.Handler):
    """
    Watches specifically for Groww SDK's own NATS connection error/
    disconnect log records (growwapi.groww.nats_client) and feeds them
    into the copy engine's feed-health tracking -- found via a real
    incident: the underlying feed connection failed repeatedly for over
    two minutes during market hours, completely invisible until this
    session's logging happened to surface it in the console. Combining
    "no events received in a while" with "a real connection error was
    just logged" gives a much more reliable "the feed is actually down"
    signal than either alone (see feed_health_monitor.py).

    ALSO fires an immediate WhatsApp alert right when a NATS error is
    first seen -- separate from and faster than the Feed Health
    Monitor's own alert, which deliberately waits for several minutes of
    silence before firing. send_alert()'s own 30-minute throttle (same
    alert_key every time) keeps this from spamming during a prolonged
    outage where these errors can repeat every few seconds.

    ALSO triggers a background connectivity check (see
    _check_connectivity above) -- Groww's own error message here gives
    zero detail on whether this is a local network issue or a
    Groww-side one; this gives a real, direct answer instead of
    guessing.
    """

    def emit(self, record):
        if record.levelno >= logging.WARNING:
            from app.services.copy_engine import copy_engine

            copy_engine.record_nats_error()
            _check_connectivity()

            from app.services.whatsapp import send_alert

            send_alert(
                alert_type="trade_failed",
                alert_key="nats_connection_error",
                params=[
                    "FEED CONNECTION ERROR", "WARNING", "0",
                    "Groww's live feed connection just reported an error. This may mean real-time "
                    "trade mirroring is currently interrupted -- check the app.",
                ],
            )


LOG_DIR = "logs"
LOG_FILE = os.path.join(LOG_DIR, "optionsmirror.log")


def setup_logging():
    os.makedirs(LOG_DIR, exist_ok=True)

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)

    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Avoid duplicate handlers if setup_logging() somehow gets called
    # more than once (e.g. a reload in development).
    if root_logger.handlers:
        return

    file_handler = logging.handlers.RotatingFileHandler(
        LOG_FILE, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

    # Quiet down noisy third-party loggers so the file stays readable
    # and focused on OUR decisions, not library internals.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)

    # Attached specifically to Groww's own NATS client logger (not the
    # root logger) -- we only want to react to ITS warnings/errors, not
    # every warning anywhere in the app.
    logging.getLogger("growwapi.groww.nats_client").addHandler(_NatsErrorWatcher())
