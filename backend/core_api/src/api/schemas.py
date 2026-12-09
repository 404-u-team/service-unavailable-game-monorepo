from uuid import UUID

from pydantic import BaseModel, EmailStr, Field


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=32, pattern=r"^[a-zA-Z0-9_]+$")
    email: EmailStr
    password: str = Field(min_length=15, max_length=128)


class EmailRequest(BaseModel):
    email: EmailStr


class LoginRequest(EmailRequest):
    password: str = Field(max_length=128)


class VerifyEmailRequest(BaseModel):
    code: str = Field(pattern=r"^[0-9]{6}$")


class ResetPasswordRequest(EmailRequest):
    code: str = Field(pattern=r"^[a-f0-9]{64}$")
    password: str = Field(min_length=15, max_length=128)


class PasswordRequest(BaseModel):
    password: str = Field(min_length=15, max_length=128)
    current_password: str | None = Field(default=None, max_length=128)


class ProviderView(BaseModel):
    key: str
    name: str


class UserResponse(BaseModel):
    id: UUID
    username: str
    email: EmailStr
    email_verified: bool
    password_enabled: bool
    providers: list[ProviderView]
