from datetime import datetime
import uuid

from pydantic import BaseModel, Field, field_validator


class BankResponse(BaseModel):
    name: str
    code: str
    slug: str | None
    country: str
    currency: str


class BeneficiaryCreateRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=100)
    account_number: str = Field(..., min_length=10, max_length=10)
    bank_code: str = Field(..., min_length=2, max_length=32)
    bank_name: str = Field(..., min_length=2, max_length=128)

    @field_validator("account_number")
    @classmethod
    def validate_account_number(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.isdigit() or len(cleaned) != 10:
            raise ValueError("Bank account number must be 10 digits.")
        return cleaned


class BeneficiaryResponse(BaseModel):
    id: uuid.UUID
    label: str
    account_name: str
    account_number_masked: str
    bank_code: str
    bank_name: str
    currency: str
    is_active: bool
    created_at: datetime
