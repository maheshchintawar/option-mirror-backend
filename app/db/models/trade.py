import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SourceOrderFillState(Base):
    """
    Tracks how much of each source-account order we've already mirrored,
    so partial fills are copied incrementally (delta = new filled_qty -
    last_known_filled_qty) and so a process restart doesn't re-copy or
    double-copy a fill that already happened. transaction_type and
    trading_symbol are cached here after one lookup per order, since the
    live feed event itself doesn't include transaction_type.
    """

    __tablename__ = "source_order_fill_state"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    source_account_id: Mapped[str] = mapped_column(String, ForeignKey("source_accounts.id"), nullable=False)
    groww_order_id: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=False)

    trading_symbol: Mapped[str] = mapped_column(String, nullable=False)
    transaction_type: Mapped[str] = mapped_column(String, nullable=False)  # BUY | SELL
    product: Mapped[str] = mapped_column(String, nullable=False)  # e.g. NRML

    last_filled_qty: Mapped[int] = mapped_column(Integer, default=0)
    order_status: Mapped[str] = mapped_column(String, default="OPEN")

    # "Accumulate and wait" design: capital-based sizing needs LIVE
    # margin queries, and when an order fills in multiple fast tranches
    # (e.g. 520+520 arriving under a second apart), Groww's own account
    # state can shift BETWEEN those queries for reasons unrelated to
    # this specific order -- so recalculating on every tranche and
    # trying to reconcile the deltas afterward is fundamentally fragile
    # (confirmed: it produced a real over-mirror in production). The
    # fix: accumulate each tranche's entry/exit quantity here WITHOUT
    # calculating anything, and only do ONE live calculation, once,
    # when the order is fully filled (remainingQty == 0, or
    # last_filled_qty >= total_order_qty). One query per order, not one
    # per tranche -- eliminates the race entirely.
    pending_entry_qty: Mapped[int] = mapped_column(Integer, default=0)
    pending_exit_qty: Mapped[int] = mapped_column(Integer, default=0)
    # A's position immediately before the FIRST tranche of this order
    # that had any exit component -- captured once, reused for the
    # final batched exit calculation regardless of how many tranches
    # contributed to it.
    exit_position_before: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_order_qty: Mapped[int] = mapped_column(Integer, default=0)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc)
    )


class TradeCopy(Base):
    """
    One row per mirrored fill increment (not per order -- a partially
    filled source order produces multiple rows as each fill arrives).
    status distinguishes a normal event-driven copy from a later
    reconciliation correction (is_correction), matching the dashboard
    requirement to flag corrections separately from normal copies.
    """

    __tablename__ = "trade_copies"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    source_account_id: Mapped[str] = mapped_column(String, ForeignKey("source_accounts.id"), nullable=False)
    source_groww_order_id: Mapped[str] = mapped_column(String, nullable=False)

    trading_symbol: Mapped[str] = mapped_column(String, nullable=False)
    transaction_type: Mapped[str] = mapped_column(String, nullable=False)

    source_fill_qty: Mapped[int] = mapped_column(Integer, nullable=False)  # delta qty seen on A
    mirrored_qty: Mapped[int] = mapped_column(Integer, nullable=False)  # qty actually copied to B (post-ratio, lot-rounded)
    ratio_used: Mapped[float] = mapped_column(Float, nullable=False)
    # Unrounded quantity the capital math produced before flooring to a
    # whole number of lots -- so a skipped trade (mirrored_qty=0) still
    # shows what it would have been, e.g. "0.3 lots" vs "0.9 lots".
    raw_calculated_qty: Mapped[float | None] = mapped_column(Float, nullable=True)

    price: Mapped[float | None] = mapped_column(Float, nullable=True)

    # copied (mirrored successfully) | paper (logged only, not placed) |
    # skipped (e.g. rounded to zero lots) | failed (order placement error)
    status: Mapped[str] = mapped_column(String, nullable=False)
    is_correction: Mapped[bool] = mapped_column(Boolean, default=False)

    dest_groww_order_id: Mapped[str | None] = mapped_column(String, nullable=True)
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)

    # A's and B's total available capital (free balance for the relevant
    # side) at the exact moment this trade/correction was sized --
    # requested specifically to make debugging a mismatched or halted
    # multi-leg basket possible after the fact: without this, a later
    # investigation has no way to know what B's real capital situation
    # actually was at that moment, only what the sizing formula
    # concluded from it.
    a_capital_snapshot: Mapped[float | None] = mapped_column(Float, nullable=True)
    b_capital_snapshot: Mapped[float | None] = mapped_column(Float, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))
