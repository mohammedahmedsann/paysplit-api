from datetime import datetime
import uuid

from pydantic import BaseModel, Field


class WalletCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    target_amount_kobo: int | None = Field(default=None, gt=0)
    currency: str = Field(default="NGN", min_length=3, max_length=3)


class WalletUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    target_amount_kobo: int | None = Field(default=None, gt=0)
    is_archived: bool | None = None


class WalletTransferToSalaryRequest(BaseModel):
    amount_kobo: int = Field(..., gt=0)


class WalletResponse(BaseModel):
    id: uuid.UUID
    name: str
    currency: str
    balance_kobo: int
    balance_formatted: str
    target_amount_kobo: int | None
    target_formatted: str | None
    progress_percent: float | None
    is_archived: bool
    created_at: datetime
