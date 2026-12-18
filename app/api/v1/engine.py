import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_role
from app.db.base import get_db
from app.db.models.account import DestinationAccount, SourceAccount
from app.db.models.risk_event import RiskEvent
from app.db.models.settings import SETTINGS_SINGLETON_ID, AppSettings
from app.db.models.trade import SourceOrderFillState, TradeCopy
from app.db.models.user import UserRole
from app.schemas.engine import (
    AccountPositionsOut,
    DashboardPositionsOut,
    DashboardSummaryOut,
    MirroredPnlOut,
    MarginCheckOut,
    MarginSnapshotOut,
    DebugModeOut,
    EngineStartRequest,
    EngineStatusOut,
    ManualRatioOverride,
    OptionChainOut,
    RiskEventOut,
    RiskMonitorStatusOut,
    ReconciliationStatusOut,
    SettingsOut,
    SettingsUpdate,
    SizingPreviewOut,
    SizingPreviewRequest,
    StrikeOut,
    TradeCopyOut,
    TrackedPositionOut,
    UserOut,
)
from app.services.positions import get_live_positions
from app.services.copy_engine import copy_engine
from app.services.groww_client import groww_client_manager
from app.services.lot_sizes import UNDERLYING_EXCHANGE as _UNDERLYING_EXCHANGE
from app.services.ratio import ratio_service
from app.services.reconciliation import reconciliation_service, run_reconciliation_pass
from app.services.risk_monitor import risk_monitor

router = APIRouter()
logger = logging.getLogger(__name__)

_ADMIN_OR_MAIN = [UserRole.ADMIN.value, UserRole.MAIN_USER.value]


@router.get("/settings", response_model=SettingsOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def get_settings(db: Session = Depends(get_db)):
    app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
    if app_settings is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Settings not initialized")
    return app_settings


@router.put("/settings", response_model=SettingsOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def update_settings(payload: SettingsUpdate, db: Session = Depends(get_db)):
    app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
    if app_settings is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Settings not initialized")

    fields = payload.model_dump(exclude_unset=True)
    if "trading_mode" in fields:
        if fields["trading_mode"] not in ("paper", "live", "manual"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="trading_mode must be 'paper', 'live', or 'manual'")
        app_settings.trading_mode = fields["trading_mode"]

    if "sync_enabled" in fields:
        old_value = app_settings.sync_enabled
        app_settings.sync_enabled = fields["sync_enabled"]
        if old_value != app_settings.sync_enabled:
            # Logged ONCE here, right when the setting actually changes --
            # not on every trade event, which would just be noise for the
            # (normal, constant) "sync is on" case. This is the
            # counterpart to "SYNC PAUSED" already logged per-trade in
            # copy_engine.py -- that one had no corresponding "resumed"
            # signal anywhere, making it hard to tell from the log alone
            # when sync was turned back on.
            logger.info("SYNC %s (via /settings)", "RESUMED" if app_settings.sync_enabled else "PAUSED")
        # NOTE: previously this auto-ran a reconciliation catch-up pass
        # here (comparing ALL of A's open F&O positions against B and
        # auto-correcting any mismatch with a real order). That's been
        # deliberately removed: reconciliation has no concept of "this
        # position belongs to the strategy being mirrored" vs "this is
        # something else on the same account" -- it would try to
        # replicate unrelated positions onto B. Per an explicit decision,
        # this app now only ever mirrors positions it has personally
        # entered and tracked through its own event-driven copying
        # (NIFTY/SENSEX only, per lot_sizes.py) -- no blind reconciliation.
        # A risk-triggered pause marker is left alone here too, since
        # clearing it was tied to the same removed catch-up logic.

    if "daily_loss_limit" in fields:
        app_settings.daily_loss_limit = fields["daily_loss_limit"]
    if "default_daily_loss_limit" in fields:
        app_settings.default_daily_loss_limit = fields["default_daily_loss_limit"]
    if "scale_down_pct" in fields:
        app_settings.scale_down_pct = fields["scale_down_pct"]

    db.commit()
    db.refresh(app_settings)
    return app_settings


@router.put("/settings/reset-scale", response_model=SettingsOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def reset_scale_multiplier(db: Session = Depends(get_db)):
    app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
    if app_settings is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Settings not initialized")
    app_settings.current_scale_multiplier = 1.0
    db.commit()
    db.refresh(app_settings)
    return app_settings


@router.put("/settings/ratio-override", dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def set_manual_ratio_override(payload: ManualRatioOverride):
    ratio_service.set_manual_override(payload.ratio)
    return {"manual_ratio_override": payload.ratio}


@router.post("/engine/start", response_model=EngineStatusOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def start_engine(payload: EngineStartRequest, db: Session = Depends(get_db)):
    try:
        copy_engine.start(mode=payload.mode)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Failed to start engine: {e}")

    app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
    if app_settings is not None:
        app_settings.engine_should_run = True
        app_settings.engine_mode = payload.mode
        db.commit()

    return EngineStatusOut(is_running=copy_engine.is_running, last_error=copy_engine.last_error, raw_events_received=copy_engine.raw_events_received, last_raw_meta=copy_engine.last_raw_meta, last_processed_debug=copy_engine.last_processed_debug, last_classification_debug=copy_engine.last_classification_debug, last_watchdog_debug=copy_engine.last_watchdog_debug, mode=copy_engine.mode)


@router.post("/engine/stop", response_model=EngineStatusOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def stop_engine(db: Session = Depends(get_db)):
    copy_engine.stop()

    app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
    if app_settings is not None:
        app_settings.engine_should_run = False
        db.commit()

    return EngineStatusOut(is_running=copy_engine.is_running, last_error=copy_engine.last_error, raw_events_received=copy_engine.raw_events_received, last_raw_meta=copy_engine.last_raw_meta, last_processed_debug=copy_engine.last_processed_debug, last_classification_debug=copy_engine.last_classification_debug, last_watchdog_debug=copy_engine.last_watchdog_debug, mode=copy_engine.mode)


@router.get("/engine/status", response_model=EngineStatusOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def engine_status():
    return EngineStatusOut(is_running=copy_engine.is_running, last_error=copy_engine.last_error, raw_events_received=copy_engine.raw_events_received, last_raw_meta=copy_engine.last_raw_meta, last_processed_debug=copy_engine.last_processed_debug, last_classification_debug=copy_engine.last_classification_debug, last_watchdog_debug=copy_engine.last_watchdog_debug, mode=copy_engine.mode)


@router.get("/trades", response_model=list[TradeCopyOut], dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def list_trades(
    limit: int = 50,
    from_date: str | None = None,  # ISO date, e.g. "2026-09-01"
    to_date: str | None = None,
    status_filter: str | None = None,  # e.g. "pending_confirmation" -- when set, ignores from_date/to_date entirely
    db: Session = Depends(get_db),
):
    from datetime import datetime, time, timedelta

    query = db.query(TradeCopy)
    if status_filter:
        query = query.filter(TradeCopy.status == status_filter)
    else:
        if from_date:
            query = query.filter(TradeCopy.created_at >= datetime.combine(datetime.fromisoformat(from_date).date(), time.min))
        if to_date:
            # inclusive of the whole to_date day
            end = datetime.combine(datetime.fromisoformat(to_date).date(), time.min) + timedelta(days=1)
            query = query.filter(TradeCopy.created_at < end)
    return query.order_by(TradeCopy.created_at.desc()).limit(limit).all()


@router.get("/trades/me", response_model=list[TradeCopyOut], dependencies=[Depends(require_role(UserRole.SOURCE_OWNER.value))])
def list_my_trades(limit: int = 50, db: Session = Depends(get_db), token_payload=Depends(get_current_user)):
    """Source-owner scoped view: only trades from their own linked source account."""
    from app.db.models.user import User

    user = db.query(User).filter(User.id == token_payload["sub"]).first()
    if user is None or user.source_account_id is None:
        return []
    return (
        db.query(TradeCopy)
        .filter(TradeCopy.source_account_id == user.source_account_id)
        .order_by(TradeCopy.created_at.desc())
        .limit(limit)
        .all()
    )


# ---------- Risk monitor ----------

@router.post("/risk/start", response_model=RiskMonitorStatusOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def start_risk_monitor(db: Session = Depends(get_db)):
    try:
        risk_monitor.start()
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Failed to start risk monitor: {e}")
    app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
    if app_settings is not None:
        app_settings.risk_monitor_should_run = True
        db.commit()
    return RiskMonitorStatusOut(is_running=risk_monitor.is_running, last_error=risk_monitor.last_error, last_checked_pnl=risk_monitor.last_checked_pnl)


@router.post("/risk/stop", response_model=RiskMonitorStatusOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def stop_risk_monitor(db: Session = Depends(get_db)):
    risk_monitor.stop()
    app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
    if app_settings is not None:
        app_settings.risk_monitor_should_run = False
        db.commit()
    return RiskMonitorStatusOut(is_running=risk_monitor.is_running, last_error=risk_monitor.last_error, last_checked_pnl=risk_monitor.last_checked_pnl)


@router.get("/risk/status", response_model=RiskMonitorStatusOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def risk_monitor_status():
    return RiskMonitorStatusOut(is_running=risk_monitor.is_running, last_error=risk_monitor.last_error, last_checked_pnl=risk_monitor.last_checked_pnl)


# ---------- Debug logging ----------

@router.post("/debug/mode", response_model=DebugModeOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def set_debug_mode(enabled: bool, db: Session = Depends(get_db)):
    """
    Toggles verbose (DEBUG-level) logging at RUNTIME -- no restart
    needed either way, since the logger's own level can just be changed
    directly. Works whether the engine is running or stopped; doesn't
    touch or interrupt it. Persisted so a restart doesn't silently
    revert it back to normal logging.
    """
    import logging as _logging

    _logging.getLogger().setLevel(_logging.DEBUG if enabled else _logging.INFO)

    app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
    if app_settings is not None:
        app_settings.debug_logging_enabled = enabled
        db.commit()

    logger.info("DEBUG LOGGING %s (via /debug/mode)", "ENABLED" if enabled else "DISABLED")
    return DebugModeOut(debug_logging_enabled=enabled)


@router.get("/debug/mode", response_model=DebugModeOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def get_debug_mode(db: Session = Depends(get_db)):
    app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
    return DebugModeOut(debug_logging_enabled=bool(app_settings.debug_logging_enabled) if app_settings else False)


@router.get("/risk/events", response_model=list[RiskEventOut], dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def list_risk_events(limit: int = 50, db: Session = Depends(get_db)):
    return db.query(RiskEvent).order_by(RiskEvent.created_at.desc()).limit(limit).all()


# ---------- Reconciliation ----------

@router.post("/reconciliation/start", response_model=ReconciliationStatusOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def start_reconciliation():
    try:
        reconciliation_service.start()
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Failed to start reconciliation service: {e}")
    return ReconciliationStatusOut(is_running=reconciliation_service.is_running, last_error=reconciliation_service.last_error, last_run_corrections=reconciliation_service.last_run_corrections)


@router.post("/reconciliation/stop", response_model=ReconciliationStatusOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def stop_reconciliation():
    reconciliation_service.stop()
    return ReconciliationStatusOut(is_running=reconciliation_service.is_running, last_error=reconciliation_service.last_error, last_run_corrections=reconciliation_service.last_run_corrections)


@router.get("/reconciliation/status", response_model=ReconciliationStatusOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def reconciliation_status():
    return ReconciliationStatusOut(is_running=reconciliation_service.is_running, last_error=reconciliation_service.last_error, last_run_corrections=reconciliation_service.last_run_corrections)


@router.post("/reconciliation/run-now", dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def run_reconciliation_now(db: Session = Depends(get_db)):
    corrections = run_reconciliation_pass(db)
    return {"corrections_made": corrections}


@router.get("/dashboard/positions", response_model=DashboardPositionsOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def dashboard_positions(db: Session = Depends(get_db)):

    source_account = db.query(SourceAccount).filter(SourceAccount.is_active == True).first()  # noqa: E712
    dest_account = db.query(DestinationAccount).first()

    def fetch_for(account, is_source: bool):
        if account is None:
            return AccountPositionsOut(label=None, positions=[], total_pnl=0, error="Not set up yet")
        try:
            client = groww_client_manager.get_client_for_source(account) if is_source else groww_client_manager.get_client_for_destination(account)
            raw_positions = get_live_positions(client)
            open_pnl = sum(p["pnl"] for p in raw_positions)

            today_realized = None
            today_total = None
            if not is_source:
                # Only computed for B -- A is manual/human-only, we have
                # no comparable need or ability to do this for A.
                from app.services.positions import get_today_total_pnl

                try:
                    today_total = get_today_total_pnl(client)
                    today_realized = today_total - open_pnl
                except Exception:
                    pass  # leave both as None rather than showing a wrong number

            return AccountPositionsOut(
                label=getattr(account, "label", None),
                positions=raw_positions,
                total_pnl=open_pnl,
                today_realized_pnl=today_realized,
                today_total_pnl=today_total,
            )
        except Exception as e:
            return AccountPositionsOut(label=getattr(account, "label", None), positions=[], total_pnl=0, error=str(e))

    return DashboardPositionsOut(
        source=fetch_for(source_account, is_source=True),
        destination=fetch_for(dest_account, is_source=False),
    )


@router.get("/dashboard/summary", response_model=DashboardSummaryOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def dashboard_summary(db: Session = Depends(get_db)):
    from datetime import datetime, timedelta, timezone


    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = now - timedelta(days=7)
    month_start = now - timedelta(days=30)

    today_trades = db.query(TradeCopy).filter(TradeCopy.created_at >= today_start).all()
    week_count = db.query(TradeCopy).filter(TradeCopy.created_at >= week_start).count()
    month_count = db.query(TradeCopy).filter(TradeCopy.created_at >= month_start).count()

    app_settings = db.query(AppSettings).filter(AppSettings.id == SETTINGS_SINGLETON_ID).first()
    active_source = db.query(SourceAccount).filter(SourceAccount.is_active == True).first()  # noqa: E712

    return DashboardSummaryOut(
        today_total=len(today_trades),
        today_copied=sum(1 for t in today_trades if t.status == "copied" or t.status == "paper"),
        today_failed=sum(1 for t in today_trades if t.status == "failed"),
        today_skipped=sum(1 for t in today_trades if t.status == "skipped"),
        today_corrections=sum(1 for t in today_trades if t.is_correction),
        week_total=week_count,
        month_total=month_count,
        engine_running=copy_engine.is_running,
        engine_mode=copy_engine.mode,
        risk_monitor_running=risk_monitor.is_running,
        reconciliation_running=reconciliation_service.is_running,
        trading_mode=app_settings.trading_mode if app_settings else "paper",
        sync_enabled=app_settings.sync_enabled if app_settings else False,
        active_source_account_label=active_source.label if active_source else None,
        current_scale_multiplier=app_settings.current_scale_multiplier if app_settings else 1.0,
    )


@router.post("/trades/mirrored-pnl", response_model=MirroredPnlOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def calculate_mirrored_pnl_endpoint(db: Session = Depends(get_db)):
    """
    On-demand only -- not meant to be polled. Computes REALIZED P&L
    specifically from trades this app auto-placed on B (status="copied",
    which includes reconciliation's own corrections; explicitly excludes
    Manual mode trades the user placed themselves). Fetches B's actual
    fill price per trade for precision, so this can take a real amount
    of time on a day with many mirrored trades.
    """
    dest_account = db.query(DestinationAccount).first()
    if dest_account is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No destination account configured")

    dest_client = groww_client_manager.get_client_for_destination(dest_account)

    from app.services.mirrored_pnl import calculate_mirrored_pnl

    result = calculate_mirrored_pnl(db, dest_client)
    return MirroredPnlOut(**result)


@router.get("/dashboard/margin-check", response_model=MarginCheckOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def margin_check_endpoint(db: Session = Depends(get_db)):
    """
    On-demand snapshot of A's and B's current available margin -- for
    directly checking "does B actually have enough capital right now"
    without needing to wait for a trade or reconciliation attempt to
    surface it via a log line or an error message.
    """
    source_account = db.query(SourceAccount).filter(SourceAccount.is_active == True).first()  # noqa: E712
    dest_account = db.query(DestinationAccount).first()
    if source_account is None or dest_account is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Source or destination account not set up")

    source_client = groww_client_manager.get_client_for_source(source_account)
    dest_client = groww_client_manager.get_client_for_destination(dest_account)

    source_margin = source_client.get_available_margin_details()["fno_margin_details"]
    dest_margin = dest_client.get_available_margin_details()["fno_margin_details"]

    return MarginCheckOut(
        source=MarginSnapshotOut(
            sell_balance_available=float(source_margin["option_sell_balance_available"]),
            buy_balance_available=float(source_margin["option_buy_balance_available"]),
            net_fno_margin_used=float(source_margin["net_fno_margin_used"]),
        ),
        destination=MarginSnapshotOut(
            sell_balance_available=float(dest_margin["option_sell_balance_available"]),
            buy_balance_available=float(dest_margin["option_buy_balance_available"]),
            net_fno_margin_used=float(dest_margin["net_fno_margin_used"]),
        ),
    )


# ---------- Alerts (manual triggers for testing) ----------

@router.post("/settings/test-reset-daily-loss-limit", dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def trigger_reset_daily_loss_limit():
    from app.services.scheduler import reset_daily_loss_limit
    reset_daily_loss_limit()
    return {"triggered": True}


@router.post("/alerts/test-daily-reminder", dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def trigger_daily_reminder():
    from app.services.scheduler import send_daily_reminder
    send_daily_reminder()
    return {"triggered": True}


@router.post("/alerts/test-weekly-summary", dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def trigger_weekly_summary():
    from app.services.scheduler import send_weekly_summary
    send_weekly_summary()
    return {"triggered": True}


@router.post("/alerts/test-monthly-summary", dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def trigger_monthly_summary():
    from app.services.scheduler import send_monthly_summary
    send_monthly_summary()
    return {"triggered": True}


# ---------- Sizing preview ----------

@router.post("/sizing/preview", response_model=SizingPreviewOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def preview_sizing(payload: SizingPreviewRequest, db: Session = Depends(get_db)):
    from app.services.lot_sizes import get_lot_size
    from app.services.position_sizing import InsufficientCapitalError, calculate_mirrored_quantity

    source_account = db.query(SourceAccount).filter(SourceAccount.is_active == True).first()  # noqa: E712
    dest_account = db.query(DestinationAccount).first()
    if source_account is None or dest_account is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Both a source and destination account must be set up first")

    lot_size = get_lot_size(payload.trading_symbol)
    if lot_size is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown lot size -- only NIFTY/SENSEX are supported")

    source_client = groww_client_manager.get_client_for_source(source_account)
    dest_client = groww_client_manager.get_client_for_destination(dest_account)

    try:
        mirrored_qty, pct_used, raw_calculated_qty = calculate_mirrored_quantity(
            source_client=source_client,
            dest_client=dest_client,
            trading_symbol=payload.trading_symbol,
            transaction_type=payload.transaction_type,
            product=payload.product,
            exchange=payload.exchange,
            segment=source_client.SEGMENT_FNO,
            delta_qty=payload.quantity,
            lot_size=lot_size,
            already_executed=False,  # this is a hypothetical, not-yet-placed trade
        )
    except InsufficientCapitalError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Couldn't calculate sizing: {e}")

    return SizingPreviewOut(
        mirrored_qty=mirrored_qty,
        pct_of_a_capital_used=pct_used,
        raw_calculated_qty=raw_calculated_qty,
        lot_size=lot_size,
        lots=mirrored_qty // lot_size if lot_size else 0,
    )


# ---------- Users ----------

@router.get("/auth/users", response_model=list[UserOut], dependencies=[Depends(require_role(UserRole.ADMIN.value))])
def list_users(db: Session = Depends(get_db)):
    from app.db.models.user import User

    return db.query(User).order_by(User.created_at.desc()).all()


# ---------- Source account deactivate ----------

@router.post("/accounts/source/{account_id}/deactivate", dependencies=[Depends(require_role(UserRole.ADMIN.value))])
def deactivate_source_account(account_id: str, db: Session = Depends(get_db)):
    account = db.query(SourceAccount).filter(SourceAccount.id == account_id).first()
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source account not found")
    account.is_active = False
    db.commit()
    return {"deactivated": True}


# ---------- Instrument data (for the sizing preview's strike picker) ----------


def _get_active_source_client(db: Session):
    source_account = db.query(SourceAccount).filter(SourceAccount.is_active == True).first()  # noqa: E712
    if source_account is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No active source account")
    return groww_client_manager.get_client_for_source(source_account)


@router.get("/instruments/expiries", dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def get_expiries(underlying: str, db: Session = Depends(get_db)):
    from datetime import date

    if underlying not in _UNDERLYING_EXCHANGE:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="underlying must be NIFTY or SENSEX")

    client = _get_active_source_client(db)
    exchange = client.EXCHANGE_NSE if _UNDERLYING_EXCHANGE[underlying] == "NSE" else client.EXCHANGE_BSE

    try:
        response = client.get_expiries(exchange=exchange, underlying_symbol=underlying)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Couldn't fetch expiries: {e}")

    all_expiries = response.get("expiries", []) if isinstance(response, dict) else response
    today_str = date.today().isoformat()
    upcoming = sorted(e for e in (all_expiries or []) if e >= today_str)
    return {"expiries": upcoming}


@router.get("/instruments/option-chain", response_model=OptionChainOut, dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def get_option_chain(underlying: str, expiry_date: str, db: Session = Depends(get_db)):
    if underlying not in _UNDERLYING_EXCHANGE:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="underlying must be NIFTY or SENSEX")

    client = _get_active_source_client(db)
    exchange = client.EXCHANGE_NSE if _UNDERLYING_EXCHANGE[underlying] == "NSE" else client.EXCHANGE_BSE

    try:
        response = client.get_option_chain(exchange=exchange, underlying=underlying, expiry_date=expiry_date)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Couldn't fetch option chain: {e}")

    strikes_raw = response.get("strikes", {}) if isinstance(response, dict) else {}
    strikes = []
    for strike_price, legs in sorted(strikes_raw.items(), key=lambda kv: float(kv[0])):
        ce = legs.get("CE") or {}
        pe = legs.get("PE") or {}
        strikes.append(StrikeOut(
            strike=strike_price,
            ce_trading_symbol=ce.get("trading_symbol"),
            ce_ltp=ce.get("ltp"),
            pe_trading_symbol=pe.get("trading_symbol"),
            pe_ltp=pe.get("ltp"),
        ))

    return OptionChainOut(underlying_ltp=response.get("underlying_ltp", 0), strikes=strikes)


# ---------- Tracked positions (debug/testing visibility) ----------

@router.get("/positions/tracked", dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def get_tracked_positions(db: Session = Depends(get_db)):
    """
    Shows what the engine's OWN running position tracking believes A's
    and B's positions are -- not a live Groww query. Useful for testing
    the entry/exit classification logic (works fine in paper mode,
    doesn't need static IP or live order placement at all).
    """
    from app.db.models.position_tracking import DestPosition, SourcePosition

    source_positions = db.query(SourcePosition).filter(SourcePosition.net_quantity != 0).all()
    dest_positions = db.query(DestPosition).filter(DestPosition.net_quantity != 0).all()

    return {
        "source": [TrackedPositionOut(trading_symbol=p.trading_symbol, net_quantity=p.net_quantity, updated_at=p.updated_at) for p in source_positions],
        "destination": [TrackedPositionOut(trading_symbol=p.trading_symbol, net_quantity=p.net_quantity, updated_at=p.updated_at) for p in dest_positions],
    }


@router.get("/debug/order-fill-state/{groww_order_id}", dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def get_order_fill_state(groww_order_id: str, db: Session = Depends(get_db)):
    """Raw internal state for one order -- for diagnosing cumulative-tracking issues directly."""
    state = db.query(SourceOrderFillState).filter(SourceOrderFillState.groww_order_id == groww_order_id).first()
    if state is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No fill state found for this order id")
    return {
        "groww_order_id": state.groww_order_id,
        "trading_symbol": state.trading_symbol,
        "transaction_type": state.transaction_type,
        "last_filled_qty": state.last_filled_qty,
        "order_status": state.order_status,
        "pending_entry_qty": state.pending_entry_qty,
        "pending_exit_qty": state.pending_exit_qty,
        "exit_position_before": state.exit_position_before,
        "total_order_qty": state.total_order_qty,
        "updated_at": state.updated_at,
    }


# ---------- Manual confirmation mode ----------

@router.post("/trades/{trade_id}/confirm", dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def confirm_manual_trade(trade_id: str, db: Session = Depends(get_db)):
    """
    Confirms a pending_confirmation trade (trading_mode="manual") after
    the user has actually placed it themselves in Groww's app. Only now
    does DestPosition tracking update -- so the NEXT trade's sizing
    correctly waits for real confirmation instead of assuming this one
    already happened.
    """
    from app.db.models.position_tracking import DestPosition

    trade = db.query(TradeCopy).filter(TradeCopy.id == trade_id).first()
    if trade is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Trade not found")
    if trade.status != "pending_confirmation":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Trade is not pending confirmation (status: {trade.status})")

    dest_account = db.query(DestinationAccount).first()
    dest_pos = db.query(DestPosition).filter(
        DestPosition.dest_account_id == dest_account.id, DestPosition.trading_symbol == trade.trading_symbol
    ).first()
    if dest_pos is None:
        dest_pos = DestPosition(dest_account_id=dest_account.id, trading_symbol=trade.trading_symbol, net_quantity=0)
        db.add(dest_pos)

    # transaction_type on the trade row is already the correct direction
    # for B's side (works the same for both entry and exit rows).
    position_delta = trade.mirrored_qty if trade.transaction_type == "BUY" else -trade.mirrored_qty
    dest_pos.net_quantity += position_delta

    trade.status = "manually_confirmed"
    db.commit()
    return {"confirmed": True, "trading_symbol": trade.trading_symbol, "new_dest_position": dest_pos.net_quantity}


@router.post("/trades/{trade_id}/cancel-pending", dependencies=[Depends(require_role(*_ADMIN_OR_MAIN))])
def cancel_pending_trade(trade_id: str, db: Session = Depends(get_db)):
    """Marks a pending_confirmation trade as intentionally not placed -- e.g. you decided not to take it. Does not touch tracking."""
    trade = db.query(TradeCopy).filter(TradeCopy.id == trade_id).first()
    if trade is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Trade not found")
    if trade.status != "pending_confirmation":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Trade is not pending confirmation (status: {trade.status})")
    trade.status = "cancelled"
    db.commit()
    return {"cancelled": True}
