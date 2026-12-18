from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import require_user_b, get_current_user
from app.core.security import hash_password, verify_password, create_access_token
from app.models.user import User, UserRole
from app.models.invite import InviteCode
from app.api.schemas import (
    InviteCreateRequest,
    InviteResponse,
    SignupRequest,
    LoginRequest,
    TokenResponse,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/invite", response_model=InviteResponse)
def create_invite(
    request: InviteCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_user_b),
):
    """Only User B can generate invites. Each invite is single-use and
    tied to one email + role (and optionally a specific source account)."""
    existing_user = db.query(User).filter(User.email == request.invited_email).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="A user with this email already exists")

    invite = InviteCode(
        invited_email=request.invited_email,
        role=request.role,
        intended_account_label=request.intended_account_label,
        created_by_user_id=current_user.id,
    )
    db.add(invite)
    db.commit()
    db.refresh(invite)

    return InviteResponse(code=invite.code, invited_email=invite.invited_email, role=invite.role)


@router.post("/signup", response_model=TokenResponse)
def signup(request: SignupRequest, db: Session = Depends(get_db)):
    """Creates the user's account using a valid, unused invite code that
    matches their email. Then logs them in immediately (returns a token)."""
    invite = (
        db.query(InviteCode)
        .filter(InviteCode.code == request.invite_code, InviteCode.invited_email == request.email)
        .first()
    )
    if invite is None:
        raise HTTPException(status_code=400, detail="Invalid invite code for this email")
    if invite.used:
        raise HTTPException(status_code=400, detail="This invite code has already been used")

    existing_user = db.query(User).filter(User.email == request.email).first()
    if existing_user:
        raise HTTPException(status_code=400, detail="A user with this email already exists")

    user = User(
        email=request.email,
        hashed_password=hash_password(request.password),
        role=invite.role,
    )
    db.add(user)

    invite.used = True
    invite.used_at = datetime.utcnow()

    db.commit()
    db.refresh(user)

    token = create_access_token(user_id=user.id, role=user.role.value)
    return TokenResponse(access_token=token, role=user.role)


@router.post("/login", response_model=TokenResponse)
def login(request: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == request.email).first()
    if user is None or not verify_password(request.password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")

    token = create_access_token(user_id=user.id, role=user.role.value)
    return TokenResponse(access_token=token, role=user.role)


@router.get("/me")
def get_me(current_user: User = Depends(get_current_user)):
    """Quick way to confirm a token works and see which role it belongs to."""
    return {"id": current_user.id, "email": current_user.email, "role": current_user.role}
