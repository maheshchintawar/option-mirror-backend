import enum
import uuid
from datetime import datetime

from sqlalchemy import Column, String, DateTime, Enum, Boolean, ForeignKey
from sqlalchemy.orm import Mapped

from app.core.database import Base


class AccountRole(str, enum.Enum):
    SOURCE = "source"        # Account A1, A2, ... -- trades are copied FROM here
    DESTINATION = "destination"  # Account B -- trades are copied TO here


class GrowwAccount(Base):
    """
    One row per connected Groww account (A1, A2, ..., or B).
    Only one SOURCE account may have is_active=True at a time --
    that's the account currently feeding the copy engine.

    api_secret_encrypted is never returned by any API response;
    it's decrypted only at the moment a Groww API call is made.
    """
    __tablename__ = "groww_accounts"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    label = Column(String, nullable=False)  # e.g. "Account A1", "Account A2", "Account B"
    role: Mapped[AccountRole] = Column(Enum(AccountRole), nullable=False)

    owner_user_id = Column(String, ForeignKey("users.id"), nullable=False)

    api_key = Column(String, nullable=False)
    api_secret_encrypted = Column(String, nullable=False)

    is_active = Column(Boolean, default=False)  # only meaningful for SOURCE accounts
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
