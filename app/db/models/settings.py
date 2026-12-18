"""
Single-row runtime settings table. Exists so Paper<->Live and the sync
on/off toggle can be flipped from the app itself at any time, without an
env var change + restart.
"""

from datetime import date, datetime, timezone

from sqlalchemy import Boolean, Date, DateTime, Float, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

SETTINGS_SINGLETON_ID = "singleton"


class AppSettings(Base):
    __tablename__ = "app_settings"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: SETTINGS_SINGLETON_ID)
    trading_mode: Mapped[str] = mapped_column(String, default="paper")  # "paper" | "live"
    sync_enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    # Daily loss limit (in rupees, positive number = max acceptable loss
    # magnitude, e.g. 5000 means "pause when today's P&L on B hits -5000").
    # None means no limit configured / risk monitor won't auto-act.
    daily_loss_limit: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The value daily_loss_limit gets automatically reset to every
    # weekday morning before market open -- so a limit set (or cleared)
    # for testing purposes doesn't silently carry over indefinitely.
    # Configurable via settings; defaults to Rs.10,000.
    default_daily_loss_limit: Mapped[float] = mapped_column(Float, default=10000.0)
    scale_down_pct: Mapped[float | None] = mapped_column(Float, nullable=True)  # e.g. 50.0 = halve future quantities
    # Cumulative multiplier applied to mirrored quantities after an
    # insufficient-margin failure on B -- starts at 1.0 (no reduction),
    # multiplied by (scale_down_pct/100) each time margin fails, until
    # manually reset back to 1.0.
    current_scale_multiplier: Mapped[float] = mapped_column(Float, default=1.0)

    # Set to today's date the moment a risk-limit breach pauses sync.
    # Distinguishes "sync is off because the risk monitor tripped it" from
    # "sync is off because the user turned it off for some other reason" --
    # only the former auto-clears (next calendar day); a manual pause never
    # gets silently overridden.
    risk_pause_triggered_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # Remembers whether the engine SHOULD be running, and in which mode,
    # so a backend restart (which resets the engine's actual in-memory
    # state to stopped every time) doesn't require manually starting it
    # again -- the app auto-resumes to this on startup instead.
    engine_should_run: Mapped[bool] = mapped_column(Boolean, default=False)
    engine_mode: Mapped[str] = mapped_column(String, default="feed")

    # Same idea, but for the risk monitor -- deliberately defaults to
    # True (unlike engine_should_run's False) because the risk monitor's
    # whole purpose is protecting B from a loss-limit breach, so it
    # should be on by default for a fresh setup and stay on across every
    # restart unless the user explicitly stops it themselves, not the
    # other way around.
    risk_monitor_should_run: Mapped[bool] = mapped_column(Boolean, default=True)

    # Whether verbose (DEBUG-level) logging is turned on -- persisted so
    # a restart doesn't silently reset it back to normal. Lets frequent,
    # normally-noisy lines (e.g. the risk monitor's own per-poll check)
    # be turned on temporarily for live debugging, then off again,
    # without needing an app restart either way.
    debug_logging_enabled: Mapped[bool] = mapped_column(Boolean, default=False)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc)
    )
