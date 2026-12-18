from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_role
from app.core.security import encrypt_secret
from app.db.base import get_db
from app.db.models.account import DestinationAccount, SourceAccount
from app.db.models.user import UserRole
from app.services.groww_client import groww_client_manager
from app.schemas.accounts import (
    DestinationAccountCreate,
    DestinationAccountOut,
    DestinationAccountUpdate,
    SourceAccountCreate,
    SourceAccountOut,
    SourceAccountUpdate,
    mask_key,
)

router = APIRouter()


def _to_source_out(acct: SourceAccount) -> SourceAccountOut:
    from app.core.security import decrypt_secret

    return SourceAccountOut(
        id=acct.id,
        label=acct.label,
        owner_user_id=acct.owner_user_id,
        is_active=acct.is_active,
        static_ip=acct.static_ip,
        api_key_masked=mask_key(decrypt_secret(acct.encrypted_api_key)),
        secret_set=bool(acct.encrypted_api_secret),
        totp_set=bool(acct.encrypted_totp_secret),
        updated_at=acct.updated_at,
    )


def _to_dest_out(acct: DestinationAccount) -> DestinationAccountOut:
    from app.core.security import decrypt_secret

    return DestinationAccountOut(
        id=acct.id,
        label=acct.label,
        static_ip=acct.static_ip,
        api_key_masked=mask_key(decrypt_secret(acct.encrypted_api_key)),
        secret_set=bool(acct.encrypted_api_secret),
        totp_set=bool(acct.encrypted_totp_secret),
        updated_at=acct.updated_at,
    )


# ---------- Source accounts (A1, A2, A3, ...) ----------


@router.post(
    "/source",
    response_model=SourceAccountOut,
    dependencies=[Depends(require_role(UserRole.ADMIN.value))],
)
def create_source_account(payload: SourceAccountCreate, db: Session = Depends(get_db)):
    acct = SourceAccount(
        label=payload.label,
        owner_user_id=payload.owner_user_id,
        encrypted_api_key=encrypt_secret(payload.api_key),
        encrypted_api_secret=encrypt_secret(payload.api_secret),
        encrypted_totp_secret=encrypt_secret(payload.totp_secret),
        static_ip=payload.static_ip,
    )
    db.add(acct)
    db.commit()
    db.refresh(acct)
    return _to_source_out(acct)


@router.put(
    "/source/{account_id}",
    response_model=SourceAccountOut,
    dependencies=[Depends(require_role(UserRole.ADMIN.value))],
)
def update_source_account(account_id: str, payload: SourceAccountUpdate, db: Session = Depends(get_db)):
    acct = db.query(SourceAccount).filter(SourceAccount.id == account_id).first()
    if acct is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source account not found")

    # exclude_unset (not "is not None") so a field explicitly sent as null
    # actually clears it -- e.g. {"owner_user_id": null} should nullify the
    # column, not be silently ignored the way "field simply not sent" is.
    fields = payload.model_dump(exclude_unset=True)

    if "label" in fields:
        acct.label = fields["label"]
    if "owner_user_id" in fields:
        acct.owner_user_id = fields["owner_user_id"]
    if "static_ip" in fields:
        acct.static_ip = fields["static_ip"]
    credentials_changed = any(fields.get(k) for k in ("api_key", "api_secret", "totp_secret"))
    if fields.get("api_key"):
        acct.encrypted_api_key = encrypt_secret(fields["api_key"])
    if fields.get("api_secret"):
        acct.encrypted_api_secret = encrypt_secret(fields["api_secret"])
    if fields.get("totp_secret"):
        acct.encrypted_totp_secret = encrypt_secret(fields["totp_secret"])

    db.commit()
    db.refresh(acct)

    if credentials_changed:
        # Without this, a mid-day credential rotation would silently
        # keep using the OLD cached session until the next natural
        # 6 AM IST expiry -- found via a real incident today.
        groww_client_manager.invalidate(f"source:{acct.id}")

    return _to_source_out(acct)


@router.get(
    "/source",
    response_model=list[SourceAccountOut],
    dependencies=[Depends(require_role(UserRole.ADMIN.value, UserRole.MAIN_USER.value))],
)
def list_source_accounts(db: Session = Depends(get_db)):
    accounts = db.query(SourceAccount).all()
    return [_to_source_out(a) for a in accounts]


@router.get("/source/me", response_model=SourceAccountOut)
def get_my_source_account(db: Session = Depends(get_db), token_payload=Depends(get_current_user)):
    """
    For source_owner users: returns only their own account, view-only.
    Enforces the "scoped to own account" requirement at the query level,
    not just by hiding a list -- a source_owner literally cannot fetch
    any other account's data through this endpoint.
    """
    from app.db.models.user import User

    user = db.query(User).filter(User.id == token_payload["sub"]).first()
    if user is None or user.source_account_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No source account linked to this user")

    acct = db.query(SourceAccount).filter(SourceAccount.id == user.source_account_id).first()
    if acct is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source account not found")
    return _to_source_out(acct)


@router.post(
    "/source/{account_id}/activate",
    response_model=SourceAccountOut,
    dependencies=[Depends(require_role(UserRole.ADMIN.value))],
)
def activate_source_account(account_id: str, db: Session = Depends(get_db)):
    """
    Only one source account can be active at a time. Does NOT handle the
    "warn about open positions" / resync logic from the spec -- that
    belongs in the copy-engine step once positions actually exist.
    """
    target = db.query(SourceAccount).filter(SourceAccount.id == account_id).first()
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source account not found")

    db.query(SourceAccount).update({SourceAccount.is_active: False})
    target.is_active = True
    db.commit()
    db.refresh(target)
    return _to_source_out(target)


# ---------- Destination account (B) ----------


@router.post(
    "/destination",
    response_model=DestinationAccountOut,
    dependencies=[Depends(require_role(UserRole.ADMIN.value, UserRole.MAIN_USER.value))],
)
def upsert_destination_account(payload: DestinationAccountCreate, db: Session = Depends(get_db)):
    """
    Upsert since there should only ever be one Account B. Creates it if
    missing, otherwise this endpoint won't be hit again in practice --
    use PUT /destination for updates instead.
    """
    existing = db.query(DestinationAccount).first()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Destination account already exists, use PUT /destination to update it",
        )

    acct = DestinationAccount(
        encrypted_api_key=encrypt_secret(payload.api_key),
        encrypted_api_secret=encrypt_secret(payload.api_secret),
        encrypted_totp_secret=encrypt_secret(payload.totp_secret),
        static_ip=payload.static_ip,
    )
    db.add(acct)
    db.commit()
    db.refresh(acct)
    return _to_dest_out(acct)


@router.put(
    "/destination",
    response_model=DestinationAccountOut,
    dependencies=[Depends(require_role(UserRole.ADMIN.value, UserRole.MAIN_USER.value))],
)
def update_destination_account(payload: DestinationAccountUpdate, db: Session = Depends(get_db)):
    acct = db.query(DestinationAccount).first()
    if acct is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Destination account not set up yet")

    fields = payload.model_dump(exclude_unset=True)

    if "static_ip" in fields:
        acct.static_ip = fields["static_ip"]
    credentials_changed = any(fields.get(k) for k in ("api_key", "api_secret", "totp_secret"))
    if fields.get("api_key"):
        acct.encrypted_api_key = encrypt_secret(fields["api_key"])
    if fields.get("api_secret"):
        acct.encrypted_api_secret = encrypt_secret(fields["api_secret"])
    if fields.get("totp_secret"):
        acct.encrypted_totp_secret = encrypt_secret(fields["totp_secret"])

    db.commit()
    db.refresh(acct)

    if credentials_changed:
        groww_client_manager.invalidate(f"destination:{acct.id}")

    return _to_dest_out(acct)


@router.get(
    "/destination",
    response_model=DestinationAccountOut,
    dependencies=[Depends(require_role(UserRole.ADMIN.value, UserRole.MAIN_USER.value))],
)
def get_destination_account(db: Session = Depends(get_db)):
    acct = db.query(DestinationAccount).first()
    if acct is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Destination account not set up yet")
    return _to_dest_out(acct)
