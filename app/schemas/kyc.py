from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, Field, field_validator

from app.models.user import KycStatus


class KycSubmitRequest(BaseModel):
    verification_type: Literal["NIN", "BVN"]
    identifier: str = Field(..., min_length=11, max_length=11)
    selfie_image_base64: str = Field(..., min_length=16, max_length=5_000_000)
    date_of_birth: str | None = Field(default=None, max_length=20)

    @field_validator("identifier")
    @classmethod
    def validate_identifier_digits(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.isdigit() or len(cleaned) != 11:
            raise ValueError("NIN or BVN must be exactly 11 digits.")
        return cleaned


class KycAttemptSummary(BaseModel):
    id: uuid.UUID
    provider: str
    verification_type: str
    identifier_last4: str
    status: KycStatus
    liveness_passed: bool
    liveness_score: float | None
    failure_reason: str | None
    verified_at: datetime | None
    created_at: datetime


class KycStatusResponse(BaseModel):
    kyc_status: KycStatus
    country: str | None
    latest_verification: KycAttemptSummary | None
