"""
Shared request dependencies: get_current_user, require_role(...), etc.
Roles per spec:
  - "main_user"     : User B, full feature access except Account A secret
  - "source_owner"  : User A / A2 / A3..., view-only dashboard scoped to
                       their own source account's trades
  - "admin"         : dashboard + can add Account A's API key/secret/TOTP

Uses a plain HTTPBearer scheme rather than OAuth2PasswordBearer: our
/auth/login endpoint takes JSON (email/password), not the OAuth2
password-flow's form-encoded username/password, so Swagger's built-in
"Authorize" popup just needs a single pasted token string here, not a
username/password form.
"""

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.security import decode_access_token
from app.db.base import get_db

bearer_scheme = HTTPBearer()


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
):
    try:
        payload = decode_access_token(credentials.credentials)
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")
    # TODO: look up user in DB by payload["sub"] once needed beyond sub/role
    return payload


def require_role(*allowed_roles: str):
    def checker(user=Depends(get_current_user)):
        if user.get("role") not in allowed_roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")
        return user

    return checker
