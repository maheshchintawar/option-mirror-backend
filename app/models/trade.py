import enum
import uuid
from datetime import datetime

from sqlalchemy import Column, String, DateTime, Float, Integer, Enum
from sqlalchemy.orm import Mapped

from app.core.database import Base


class TradeEventType(str, enum.Enum):
    COPY = "copy"                # normal mirrored trade, triggered by A's order feed
    RECONCILE_CORRECTION = "reconcile_correction"  # placed by the reconciliation sweep, not a live copy
    SAFE_EXIT = "safe_exit"      # stop-loss / safe-exit square-off on B


class Trade(Base):
    __tablename__ = "trades"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))

    source_account_id = Column(String, nullable=True)   # which A account triggered this (null for reconcile corrections)
    trading_symbol = Column(String, nullable=False)
    transaction_type = Column(String, nullable=False)   # BUY / SELL
    quantity = Column(Integer, nullable=False)
    ratio_used = Column(Float, nullable=True)            # capital ratio applied at execution time

    event_type: Mapped[TradeEventType] = Column(Enum(TradeEventType), nullable=False, default=TradeEventType.COPY)

    order_id_on_b = Column(String, nullable=True)         # Groww order id, once placed
    status = Column(String, nullable=False, default="pending")  # pending / placed / failed / skipped
    failure_reason = Column(String, nullable=True)

    pnl = Column(Float, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow)
