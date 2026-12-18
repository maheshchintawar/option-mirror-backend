import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class RiskEvent(Base):
    """
    Logs risk-monitor and reconciliation actions distinctly from normal
    TradeCopy rows -- daily loss limit breaches (with the forced
    squareoff that follows), and reconciliation mismatches/corrections
    found between A and B. Matches the dashboard requirement to flag
    these separately from normal copy activity.
    """

    __tablename__ = "risk_events"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))

    # "loss_limit_breach" | "reconciliation_correction" | "reconciliation_mismatch_found"
    event_type: Mapped[str] = mapped_column(String, nullable=False)

    description: Mapped[str] = mapped_column(String, nullable=False)
    pnl_at_trigger: Mapped[float | None] = mapped_column(Float, nullable=True)

    trading_symbol: Mapped[str | None] = mapped_column(String, nullable=True)
    quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))
