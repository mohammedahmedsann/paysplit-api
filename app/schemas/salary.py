from datetime import date, datetime
import uuid

from pydantic import BaseModel, Field


class ExpectedSalaryDayRequest(BaseModel):
    expected_salary_day: int = Field(..., ge=1, le=31)


class ExpectedSalaryDayResponse(BaseModel):
    expected_salary_day: int
    next_expected_salary_date: date
    note: str = "Expected salary date is an estimate only and does not trigger automatic splits."


class SalaryAccountResponse(BaseModel):
    id: uuid.UUID
    provider: str
    account_number: str
    account_name: str
    bank_name: str
    bank_slug: str | None
    currency: str
    is_active: bool
    balance_kobo: int
    balance_formatted: str
    expected_salary_day: int | None
    next_expected_salary_date: date | None
    created_at: datetime
