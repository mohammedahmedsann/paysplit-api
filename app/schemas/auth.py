from datetime import datetime
import re
import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.models.user import KycStatus, UserRole

_PASSWORD_LOWER_RE = re.compile(r"[a-z]")
_PASSWORD_UPPER_RE = re.compile(r"[A-Z]")
_PASSWORD_DIGIT_RE = re.compile(r"\d")
_NG_LOCAL_PHONE_RE = re.compile(r"^0[789][01]\d{8}$")
_E164_PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def _validate_password_strength(password: str) -> str:
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if not _PASSWORD_LOWER_RE.search(password):
        raise ValueError("Password must include at least one lowercase letter.")
    if not _PASSWORD_UPPER_RE.search(password):
        raise ValueError("Password must include at least one uppercase letter.")
    if not _PASSWORD_DIGIT_RE.search(password):
        raise ValueError("Password must include at least one digit.")
    return password


class MessageResponse(BaseModel):
    message: str


class RegisterRequest(BaseModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)

    @field_validator("first_name", "last_name")
    @classmethod
    def strip_names(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()

    @field_validator("password")
    @classmethod
    def check_password_strength(cls, v: str) -> str:
        return _validate_password_strength(v)

    @model_validator(mode="after")
    def check_passwords_match(self) -> "RegisterRequest":
        if self.password != self.confirm_password:
            raise ValueError("Password and confirm_password do not match.")
        return self


class VerifyEmailRequest(BaseModel):
    email: EmailStr
    code: str = Field(min_length=6, max_length=6)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()


class ResendVerificationRequest(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()


class RefreshTokenRequest(BaseModel):
    refresh_token: str = Field(min_length=10)


class LogoutRequest(BaseModel):
    refresh_token: str | None = None
    logout_all: bool = False


class ForgotPasswordRequest(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    code: str = Field(min_length=6, max_length=6)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()

    @field_validator("new_password")
    @classmethod
    def check_password_strength(cls, v: str) -> str:
        return _validate_password_strength(v)

    @model_validator(mode="after")
    def check_passwords_match(self) -> "ResetPasswordRequest":
        if self.new_password != self.confirm_password:
            raise ValueError("new_password and confirm_password do not match.")
        return self


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class UpdateProfileRequest(BaseModel):
    country: str = Field(min_length=2, max_length=2, description="ISO 3166-1 alpha-2 country code (e.g. NG)")
    phone_number: str = Field(min_length=7, max_length=32)

    @field_validator("country")
    @classmethod
    def normalize_country(cls, v: str) -> str:
        cleaned = v.strip().upper()
        if not cleaned.isalpha() or len(cleaned) != 2:
            raise ValueError("Country must be a valid 2-letter ISO code (e.g. NG).")
        return cleaned

    @model_validator(mode="after")
    def validate_phone_for_country(self) -> "UpdateProfileRequest":
        raw = re.sub(r"[\s\-()]", "", self.phone_number.strip())
        if self.country == "NG":
            if _NG_LOCAL_PHONE_RE.match(raw):
                raw = f"+234{raw[1:]}"
            elif not re.match(r"^\+234[789][01]\d{8}$", raw):
                raise ValueError(
                    "Invalid Nigerian phone number. Use local format (e.g. 08012345678) or +234..."
                )
        else:
            if not _E164_PHONE_RE.match(raw):
                raise ValueError("Phone number must be in international E.164 format (e.g. +14155552671).")
        self.phone_number = raw
        return self


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    first_name: str
    last_name: str
    email: EmailStr
    role: UserRole
    is_active: bool
    is_email_verified: bool
    country: str | None
    phone_number: str | None
    kyc_status: KycStatus
    expected_salary_day: int | None
    can_execute_financial_actions: bool
    onboarding_stage: str
    created_at: datetime
