from datetime import date, datetime

from pydantic import BaseModel


class SettingsOut(BaseModel):
    trading_mode: str
    sync_enabled: bool
    daily_loss_limit: float | None
    default_daily_loss_limit: float
    scale_down_pct: float | None
    current_scale_multiplier: float
    risk_pause_triggered_date: date | None
    updated_at: datetime

    model_config = {"from_attributes": True}


class SettingsUpdate(BaseModel):
    trading_mode: str | None = None  # "paper" | "live"
    sync_enabled: bool | None = None
    daily_loss_limit: float | None = None  # rupees, positive magnitude (e.g. 5000 = pause at -5000 P&L)
    default_daily_loss_limit: float | None = None  # what daily_loss_limit auto-resets to every weekday morning before market open
    scale_down_pct: float | None = None  # e.g. 50.0 = halve future quantities on each margin failure


class ManualRatioOverride(BaseModel):
    ratio: float | None = None  # None clears the override, reverting to auto-calculated


class TradeCopyOut(BaseModel):
    id: str
    source_account_id: str
    source_groww_order_id: str
    trading_symbol: str
    transaction_type: str
    source_fill_qty: int
    mirrored_qty: int
    ratio_used: float
    raw_calculated_qty: float | None
    price: float | None
    status: str
    is_correction: bool
    dest_groww_order_id: str | None
    error_message: str | None
    a_capital_snapshot: float | None
    b_capital_snapshot: float | None
    created_at: datetime

    model_config = {"from_attributes": True}


class EngineStatusOut(BaseModel):
    is_running: bool
    last_error: str | None
    raw_events_received: int
    last_raw_meta: dict | None
    last_processed_debug: dict | None
    last_classification_debug: dict | None
    last_watchdog_debug: dict | None
    mode: str


class EngineStartRequest(BaseModel):
    mode: str = "feed"  # "feed" (live push, order updates) | "polling" (fallback, polls get_order_list every few seconds) | "position_feed_diagnostic" (tests Groww's separate position-update push feed; does not mirror trades yet, just checks whether it fires for manual orders)


class RiskMonitorStatusOut(BaseModel):
    is_running: bool
    last_error: str | None
    last_checked_pnl: float | None


class ReconciliationStatusOut(BaseModel):
    is_running: bool
    last_error: str | None
    last_run_corrections: list[str]


class RiskEventOut(BaseModel):
    id: str
    event_type: str
    description: str
    pnl_at_trigger: float | None
    trading_symbol: str | None
    quantity: int | None
    created_at: datetime

    model_config = {"from_attributes": True}


class SizingPreviewRequest(BaseModel):
    trading_symbol: str
    quantity: int
    transaction_type: str  # BUY | SELL
    product: str = "NRML"
    exchange: str = "NSE"


class SizingPreviewOut(BaseModel):
    mirrored_qty: int
    pct_of_a_capital_used: float
    raw_calculated_qty: float
    lot_size: int
    lots: int


class UserOut(BaseModel):
    id: str
    email: str
    role: str
    source_account_id: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class TrackedPositionOut(BaseModel):
    trading_symbol: str
    net_quantity: int
    updated_at: datetime


class StrikeOut(BaseModel):
    strike: str
    ce_trading_symbol: str | None
    ce_ltp: float | None
    pe_trading_symbol: str | None
    pe_ltp: float | None


class OptionChainOut(BaseModel):
    underlying_ltp: float
    strikes: list[StrikeOut]


class DashboardSummaryOut(BaseModel):
    today_total: int
    today_copied: int
    today_failed: int
    today_skipped: int
    today_corrections: int
    week_total: int
    month_total: int
    engine_running: bool
    engine_mode: str
    risk_monitor_running: bool
    reconciliation_running: bool
    trading_mode: str
    sync_enabled: bool
    active_source_account_label: str | None
    current_scale_multiplier: float


class MirroredPnlSymbolOut(BaseModel):
    trading_symbol: str
    realized_pnl: float
    still_open_qty: int
    trade_count: int


class MirroredPnlOut(BaseModel):
    total_realized_pnl: float
    by_symbol: list[MirroredPnlSymbolOut]
    fetch_failures: list[str]  # trades where B's real fill price couldn't be fetched -- excluded from the total, not silently guessed


class MarginSnapshotOut(BaseModel):
    sell_balance_available: float
    buy_balance_available: float
    net_fno_margin_used: float


class MarginCheckOut(BaseModel):
    source: MarginSnapshotOut
    destination: MarginSnapshotOut


class DebugModeOut(BaseModel):
    debug_logging_enabled: bool


class PositionOut(BaseModel):
    trading_symbol: str
    quantity: int
    realised_pnl: float
    unrealized_pnl: float
    pnl: float  # realised + unrealized combined -- the number that matters for risk monitoring
    product: str


class AccountPositionsOut(BaseModel):
    label: str | None
    positions: list[PositionOut]
    total_pnl: float  # for B, this is OPEN positions only -- see today_total_pnl for the full day's figure
    today_realized_pnl: float | None = None  # only populated for B -- realized P&L from anything already closed today
    today_total_pnl: float | None = None  # only populated for B -- total_pnl + today_realized_pnl, the number that actually matters for risk
    error: str | None = None  # set instead of raising, so one account's failure doesn't blank out the other


class DashboardPositionsOut(BaseModel):
    source: AccountPositionsOut
    destination: AccountPositionsOut
