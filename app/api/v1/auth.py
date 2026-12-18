from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_role
from app.core.security import create_access_token, hash_password, verify_password
from app.db.base import get_db
from app.db.models.invite import Invite
from app.db.models.user import User, UserRole
from app.schemas.auth import (
    CreateInviteRequest,
    InviteOut,
    LoginRequest,
    SignupRequest,
    TokenResponse,
    UserOut,
)
from datetime import datetime, timezone

router = APIRouter()


@router.post("/signup", response_model=TokenResponse)
def signup(payload: SignupRequest, db: Session = Depends(get_db)):
    invite = db.query(Invite).filter(Invite.code == payload.invite_code).first()
    if invite is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid invite code")
    if invite.is_used:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invite code already used")

    existing = db.query(User).filter(User.email == payload.email).first()
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Email already registered")

    user = User(
        email=payload.email,
        hashed_password=hash_password(payload.password),
        role=invite.role,
        source_account_id=invite.source_account_id,
    )
    db.add(user)
    db.flush()  # populate user.id before referencing it below

    invite.used_by = user.id
    invite.used_at = datetime.now(timezone.utc)

    if invite.role == UserRole.SOURCE_OWNER and invite.source_account_id:
        from app.db.models.account import SourceAccount

        source_account = db.query(SourceAccount).filter(SourceAccount.id == invite.source_account_id).first()
        if source_account is not None:
            source_account.owner_user_id = user.id

    db.commit()
    db.refresh(user)

    token = create_access_token(subject=user.id, role=user.role.value)
    return TokenResponse(access_token=token, role=user.role)


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == payload.email).first()
    if user is None or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")

    token = create_access_token(subject=user.id, role=user.role.value)
    return TokenResponse(access_token=token, role=user.role)


@router.get("/me", response_model=UserOut)
def read_current_user(db: Session = Depends(get_db), token_payload=Depends(get_current_user)):
    user = db.query(User).filter(User.id == token_payload["sub"]).first()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


@router.post("/invites", response_model=InviteOut, dependencies=[Depends(require_role(UserRole.ADMIN.value))])
def create_invite(
    payload: CreateInviteRequest,
    db: Session = Depends(get_db),
    token_payload=Depends(get_current_user),
):
    invite = Invite(
        role=payload.role,
        source_account_id=payload.source_account_id,
        created_by=token_payload["sub"],
    )
    db.add(invite)
    db.commit()
    db.refresh(invite)
    return invite


@router.get("/invites", response_model=list[InviteOut], dependencies=[Depends(require_role(UserRole.ADMIN.value))])
def list_invites(db: Session = Depends(get_db)):
    return db.query(Invite).order_by(Invite.created_at.desc()).all()
