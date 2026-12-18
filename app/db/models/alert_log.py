import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AlertLog(Base):
    """
    Tracks the last time each distinct alert "key" was actually sent, so
    repeated identical failures don't spam WhatsApp. alert_key is a
    dedup identifier the caller chooses -- e.g. "loss_limit_breach" (one
    alert type, account-wide) or f"trade_failed:{trading_symbol}" (so a
    failure on one symbol doesn't suppress alerts for a different one).
    """

    __tablename__ = "alert_log"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    alert_key: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=False)
    last_sent_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))
