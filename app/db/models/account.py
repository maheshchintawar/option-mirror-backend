import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SourceAccount(Base):
    """
    A single Groww source account (A1, A2, A3, ...). Only one can be
    is_active at a time -- the copy engine only mirrors trades from the
    active one. owner_user_id links to the User (role=source_owner, or
    admin for the primary account) who is allowed to update these
    credentials and who gets view-only dashboard access scoped to this
    account's trades.
    """

    __tablename__ = "source_accounts"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    label: Mapped[str] = mapped_column(String, nullable=False)  # e.g. "A1"
    owner_user_id: Mapped[str | None] = mapped_column(String, ForeignKey("users.id"), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)

    encrypted_api_key: Mapped[str] = mapped_column(String, nullable=False)
    encrypted_api_secret: Mapped[str] = mapped_column(String, nullable=False)
    encrypted_totp_secret: Mapped[str] = mapped_column(String, nullable=False)
    static_ip: Mapped[str | None] = mapped_column(String, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc)
    )


class DestinationAccount(Base):
    """
    Account B -- the single destination account trades get mirrored into.
    Only one row is expected to ever exist. Managed by main_user (User B)
    or admin.
    """

    __tablename__ = "destination_accounts"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    label: Mapped[str] = mapped_column(String, default="B")

    encrypted_api_key: Mapped[str] = mapped_column(String, nullable=False)
    encrypted_api_secret: Mapped[str] = mapped_column(String, nullable=False)
    encrypted_totp_secret: Mapped[str] = mapped_column(String, nullable=False)
    static_ip: Mapped[str | None] = mapped_column(String, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc)
    )
