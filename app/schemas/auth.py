"""Request and response models for the authentication endpoints."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.utils.security import EMAIL_MAX_LENGTH, is_valid_email, normalize_email

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128


class RegisterRequest(BaseModel):
    """Public registration. Unknown fields (such as ``role``) are rejected."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(
        min_length=1,
        max_length=EMAIL_MAX_LENGTH,
        description="Email address. Trimmed and lowercased before it is stored.",
        examples=["alice@example.com"],
    )
    password: str = Field(
        min_length=PASSWORD_MIN_LENGTH,
        max_length=PASSWORD_MAX_LENGTH,
        repr=False,
        description="12-128 characters. Stored only as an Argon2id hash. Never trimmed or modified.",
        examples=["a-long-passphrase-123"],
    )

    @field_validator("email")
    @classmethod
    def _normalize_and_check_email(cls, value: str) -> str:
        email = normalize_email(value)
        if not is_valid_email(email):
            raise ValueError("Enter a valid email address.")
        return email


class LoginRequest(BaseModel):
    """Login. The size limits stop huge inputs from reaching the password hasher."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=1, max_length=EMAIL_MAX_LENGTH, examples=["alice@example.com"])
    password: str = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH, repr=False)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: str) -> str:
        return normalize_email(value)


class UserResponse(BaseModel):
    """Public view of a user. The password hash is never part of it."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    role: str = Field(examples=["customer"])
    is_active: bool
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = Field(default="bearer", examples=["bearer"])
    expires_in: int = Field(description="Seconds until the token expires.", examples=[1800])
