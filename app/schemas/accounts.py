from datetime import datetime

from pydantic import BaseModel, field_validator


class SourceAccountCreate(BaseModel):
    label: str
    api_key: str
    api_secret: str
    totp_secret: str
    static_ip: str | None = None
    owner_user_id: str | None = None

    @field_validator("api_key", "api_secret", "totp_secret")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("must not be blank")
        return v


class SourceAccountUpdate(BaseModel):
    label: str | None = None
    api_key: str | None = None
    api_secret: str | None = None
    totp_secret: str | None = None
    static_ip: str | None = None
    owner_user_id: str | None = None


class SourceAccountOut(BaseModel):
    """
    Never includes decrypted secrets. api_key_masked shows only the last 4
    characters so a user can confirm *something* is saved without exposing
    it. secret_set / totp_set are booleans only.
    """

    id: str
    label: str
    owner_user_id: str | None
    is_active: bool
    static_ip: str | None
    api_key_masked: str
    secret_set: bool
    totp_set: bool
    updated_at: datetime

    model_config = {"from_attributes": True}


class DestinationAccountCreate(BaseModel):
    api_key: str
    api_secret: str
    totp_secret: str
    static_ip: str | None = None

    @field_validator("api_key", "api_secret", "totp_secret")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("must not be blank")
        return v


class DestinationAccountUpdate(BaseModel):
    api_key: str | None = None
    api_secret: str | None = None
    totp_secret: str | None = None
    static_ip: str | None = None


class DestinationAccountOut(BaseModel):
    id: str
    label: str
    static_ip: str | None
    api_key_masked: str
    secret_set: bool
    totp_set: bool
    updated_at: datetime

    model_config = {"from_attributes": True}


def mask_key(api_key: str) -> str:
    if len(api_key) <= 4:
        return "*" * len(api_key)
    return "********" + api_key[-4:]
