import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SourcePosition(Base):
    """
    Our own running tally of A's net position per symbol, updated
    incrementally as we process each fill event -- NOT a live query.
    This is what lets us correctly tell an entry apart from an exit:
    querying Groww live for "A's current position" after a fill has a
    real race condition when fills arrive close together (by the time
    we ask, a LATER fill may have already happened too, corrupting the
    "before this fill" state we need). Our own incremental tracking
    doesn't have that problem.

    Seeded once from a live query the first time we see a symbol (since
    A may have had an existing position before we started watching),
    then updated purely from fill events after that.
    """

    __tablename__ = "source_positions"
    __table_args__ = (UniqueConstraint("source_account_id", "trading_symbol", name="uq_source_position_symbol"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    source_account_id: Mapped[str] = mapped_column(String, nullable=False)
    trading_symbol: Mapped[str] = mapped_column(String, nullable=False)
    net_quantity: Mapped[int] = mapped_column(Integer, default=0)  # signed: positive=net long, negative=net short
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc)
    )


class DestPosition(Base):
    """
    Our own running tally of B's net position per symbol -- what we
    BELIEVE we've placed on B, updated whenever we successfully place
    (live mode) or log (paper mode) an order. Used to size exits as "%
    of B's current tracked position", without a live query.

    This can drift from B's true live position (a manual trade on B, a
    failed order we didn't notice, etc.) -- reconciliation is the
    safety net for that: it compares against B's real live position and
    corrects both the real position AND this tracked value back in
    sync. Treat this as "best known", not infallible ground truth.
    """

    __tablename__ = "dest_positions"
    __table_args__ = (UniqueConstraint("dest_account_id", "trading_symbol", name="uq_dest_position_symbol"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    dest_account_id: Mapped[str] = mapped_column(String, nullable=False)
    trading_symbol: Mapped[str] = mapped_column(String, nullable=False)
    net_quantity: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc)
    )
