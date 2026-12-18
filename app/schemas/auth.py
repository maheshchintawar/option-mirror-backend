from pydantic import BaseModel, EmailStr

from app.db.models.user import UserRole


class SignupRequest(BaseModel):
    invite_code: str
    email: EmailStr
    password: str


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: UserRole


class UserOut(BaseModel):
    id: str
    email: EmailStr
    role: UserRole
    source_account_id: str | None = None

    model_config = {"from_attributes": True}


class CreateInviteRequest(BaseModel):
    role: UserRole
    source_account_id: str | None = None


class InviteOut(BaseModel):
    code: str
    role: UserRole
    source_account_id: str | None = None
    is_used: bool

    model_config = {"from_attributes": True}
