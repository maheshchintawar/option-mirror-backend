import enum
import uuid
from datetime import datetime

from sqlalchemy import Column, String, DateTime, Enum
from sqlalchemy.orm import Mapped

from app.core.database import Base


class UserRole(str, enum.Enum):
    # A source-account owner (A1's owner, A2's owner, ...). Each is a separate
    # user, view-only on the dashboard, scoped to only their own account's
    # trades, and can only update their own account's credentials.
    SOURCE_OWNER = "source_owner"
    # The primary/main user (Account B, the destination). Full feature access
    # except cannot see or touch any source account's secret.
    USER_B = "user_b"


class User(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    email = Column(String, unique=True, nullable=False, index=True)
    hashed_password = Column(String, nullable=False)
    role: Mapped[UserRole] = Column(Enum(UserRole), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
