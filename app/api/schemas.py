from pydantic import BaseModel, EmailStr

from app.models.user import UserRole


class InviteCreateRequest(BaseModel):
    invited_email: EmailStr
    role: UserRole
    intended_account_label: str | None = None  # e.g. "Account A2" -- only for SOURCE_OWNER invites


class InviteResponse(BaseModel):
    code: str
    invited_email: str
    role: UserRole


class SignupRequest(BaseModel):
    email: EmailStr
    invite_code: str
    password: str


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: UserRole
