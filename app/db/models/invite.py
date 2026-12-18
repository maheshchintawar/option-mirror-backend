import secrets
import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Enum, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models.user import UserRole


def generate_invite_code() -> str:
    return secrets.token_urlsafe(12)


class Invite(Base):
    __tablename__ = "invites"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    code: Mapped[str] = mapped_column(String, unique=True, index=True, default=generate_invite_code)

    # Role this invite grants on signup, and (for source_owner invites)
    # which source account the resulting user gets scoped to.
    role: Mapped[UserRole] = mapped_column(Enum(UserRole), nullable=False)
    source_account_id: Mapped[str | None] = mapped_column(String, nullable=True)

    created_by: Mapped[str] = mapped_column(String, ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))

    used_by: Mapped[str | None] = mapped_column(String, ForeignKey("users.id"), nullable=True)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def is_used(self) -> bool:
        return self.used_by is not None
