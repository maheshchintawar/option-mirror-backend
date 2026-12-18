from app.core.force_ipv4 import force_ipv4
force_ipv4()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.logging_config import setup_logging
from app.core.security import hash_password
import logging

logger = logging.getLogger(__name__)
from app.db import models  # noqa: F401 - ensures models are registered on Base before create_all
from app.db.base import Base, SessionLocal, engine
from app.db.models.user import User, UserRole
from app.db.models.settings import SETTINGS_SINGLETON_ID, AppSettings
from app.services.copy_engine import copy_engine
from app.services.feed_health_monitor import feed_health_monitor
from app.services.risk_monitor import risk_monitor
from app.services.scheduler import shutdown_scheduler, start_scheduler

app = FastAPI(title=settings.APP_NAME)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.FRONTEND_ORIGIN],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router, prefix="/api/v1")


@app.on_event("startup")
def on_startup():
    setup_logging()
    logger.info("=" * 60)
    logger.info("APPLICATION STARTUP")
    logger.info("=" * 60)
    # No Alembic migrations yet at this stage of the build — create_all is
    # fine for local dev. Switch to Alembic migrations before hosting.
    Base.metadata.create_all(bind=engine)

    db = SessionLocal()
    try:
        admin_exists = db.query(User).filter(User.role == UserRole.ADMIN).first()
        if admin_exists is None:
            admin = User(
                email=settings.ADMIN_EMAIL,
                hashed_password=hash_password(settings.ADMIN_PASSWORD),
                role=UserRole.ADMIN,
            )
            db.add(admin)

        settings_row = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
        if settings_row is None:
            db.add(AppSettings(id=SETTINGS_SINGLETON_ID, trading_mode=settings.TRADING_MODE))
            db.commit()
            settings_row = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()

        db.commit()

        # Restore debug logging to whatever it was set to before this
        # restart -- same reasoning as engine_should_run/
        # risk_monitor_should_run: the user's own choice shouldn't
        # silently revert just because the process restarted.
        if settings_row is not None and settings_row.debug_logging_enabled:
            logging.getLogger().setLevel(logging.DEBUG)
            logger.info("DEBUG LOGGING restored to ENABLED from before restart")

        # Auto-resume the copy engine if it was running before this
        # restart -- the engine's actual running state is in-memory only
        # and resets to stopped on every process restart, but the user's
        # INTENT (should it be running) is persisted here, so a restart
        # (e.g. after a code update) doesn't silently leave the engine
        # stopped until manually noticed and restarted.
        if settings_row is not None and settings_row.engine_should_run:
            logger.info("AUTO-RESUME: engine was running before restart -- attempting to resume mode=%s", settings_row.engine_mode)
            try:
                copy_engine.start(mode=settings_row.engine_mode)
                logger.info("AUTO-RESUME SUCCESS")
            except Exception as e:
                # Don't let a failed auto-resume (e.g. stale credentials,
                # no active source account) crash app startup -- but DO
                # make it visible via last_error, otherwise this fails
                # completely silently with zero trace (confirmed via
                # testing: start()'s own exceptions don't set last_error
                # themselves, only the API endpoint's error handling does,
                # which never runs here).
                logger.error("AUTO-RESUME FAILED error=%s", e)
                copy_engine._last_error = f"Auto-resume on startup failed: {e}"
        else:
            logger.info("AUTO-RESUME: engine was not running before restart -- staying stopped")

        # Same auto-resume idea for the risk monitor -- but unlike the
        # engine, this defaults ON (risk_monitor_should_run defaults to
        # True) so a fresh setup, or any restart, protects B from a
        # loss-limit breach from the very first moment rather than
        # requiring someone to remember to manually start it. Found
        # necessary via a direct request: previously the risk monitor had
        # NO auto-start and NO auto-resume at all -- a restart while it
        # was running silently left it off with no persisted memory of
        # that fact, unlike the copy engine which already had this.
        #
        # NOTE: the engine's own start() (just above) ALSO starts the
        # risk monitor now, whenever the engine starts -- so if the
        # engine just auto-resumed, this is likely already running. This
        # block still matters separately for when risk_monitor_should_run
        # is True but the ENGINE itself was NOT running before restart
        # (risk monitor watching B independently of the engine) -- the
        # is_running guard just avoids a redundant "already running"
        # error in the case where both happen to apply at once.
        if settings_row is not None and settings_row.risk_monitor_should_run and not risk_monitor.is_running:
            logger.info("RISK MONITOR AUTO-RESUME: starting (should_run=True)")
            try:
                risk_monitor.start()
                logger.info("RISK MONITOR AUTO-RESUME SUCCESS")
            except Exception as e:
                logger.error("RISK MONITOR AUTO-RESUME FAILED error=%s", e)
                risk_monitor._last_error = f"Auto-resume on startup failed: {e}"
        else:
            logger.info("RISK MONITOR AUTO-RESUME: should_run=False -- staying stopped")
    finally:
        db.close()

    start_scheduler()
    feed_health_monitor.start()
    logger.info("Startup complete -- scheduler and feed health monitor started")


@app.on_event("shutdown")
def on_shutdown():
    feed_health_monitor.stop()
    shutdown_scheduler()


@app.get("/")
def root():
    return {"app": settings.APP_NAME, "env": settings.ENV, "mode": settings.TRADING_MODE}
