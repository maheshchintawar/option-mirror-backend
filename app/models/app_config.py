from app.core.database import Base
from sqlalchemy import Column, String, Boolean, Float, DateTime
from datetime import datetime


class AppConfig(Base):
    """
    Single-row table holding global, user-adjustable settings.
    Deliberately not hardcoded so User B can change these from the dashboard.
    """
    __tablename__ = "app_config"

    id = Column(String, primary_key=True, default="singleton")

    mode = Column(String, nullable=False, default="paper")  # "paper" or "live"
    sync_enabled = Column(Boolean, default=True)

    manual_ratio_override = Column(Float, nullable=True)  # null = use auto capital-based ratio

    daily_loss_limit = Column(Float, nullable=True)
    margin_scale_down_pct = Column(Float, default=0.0)   # applied to quantity if B has insufficient margin

    active_source_account_id = Column(String, nullable=True)  # which A account is currently live

    stop_loss_pause_active = Column(Boolean, default=False)   # true after B's SL triggers, until User B resyncs
    stop_loss_paused_at = Column(DateTime, nullable=True)

    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
