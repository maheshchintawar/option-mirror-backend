from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import decode_access_token
from app.models.user import User, UserRole

_bearer_scheme = HTTPBearer()


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    payload = decode_access_token(credentials.credentials)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")

    user = db.query(User).filter(User.id == payload.get("sub")).first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")

    return user


def require_user_b(current_user: User = Depends(get_current_user)) -> User:
    """Use this on routes only User B (the primary user) may call."""
    if current_user.role != UserRole.USER_B:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User B access required")
    return current_user


def require_source_owner(current_user: User = Depends(get_current_user)) -> User:
    """Use this on routes only a source-account owner may call
    (e.g. updating their own account's credentials)."""
    if current_user.role != UserRole.SOURCE_OWNER:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Source account owner access required")
    return current_user
