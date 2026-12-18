import secrets
import uuid
from datetime import datetime

from sqlalchemy import Column, String, DateTime, Boolean, Enum
from sqlalchemy.orm import Mapped

from app.core.database import Base
from app.models.user import UserRole


def generate_invite_code() -> str:
    # URL-safe, unguessable token
    return secrets.token_urlsafe(24)


class InviteCode(Base):
    """
    Signup is invite-only. User B (or an existing admin) generates a code
    tied to a specific email + role before the person ever signs up. The
    code can only be used once, and only by the email it was issued for.
    """
    __tablename__ = "invite_codes"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    code = Column(String, unique=True, nullable=False, default=generate_invite_code, index=True)

    invited_email = Column(String, nullable=False)
    role: Mapped[UserRole] = Column(Enum(UserRole), nullable=False)

    # For a SOURCE_OWNER invite, this optionally pins which account label
    # (e.g. "Account A2") the invite is for, so the signup flow can create
    # or link the right GrowwAccount row. Left null for USER_B invites.
    intended_account_label = Column(String, nullable=True)

    used = Column(Boolean, default=False)
    used_at = Column(DateTime, nullable=True)

    created_by_user_id = Column(String, nullable=True)  # who generated it
    created_at = Column(DateTime, default=datetime.utcnow)
