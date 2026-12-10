from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_kyc_approved
from app.integrations.payments.base import PaymentProvider
from app.integrations.payments.paystack import PaystackIntegrationError, PaystackPaymentAdapter
from app.models.salary import SalaryAccount
from app.models.user import User
from app.schemas.salary import (
    ExpectedSalaryDayRequest,
    ExpectedSalaryDayResponse,
    SalaryAccountResponse,
)
from app.services.audit import record_audit_log
from app.services.salary import (
    compute_next_expected_salary_date,
    format_kobo,
    get_salary_account_balance,
    provision_user_salary_account,
)

router = APIRouter(prefix="/salary-account", tags=["salary-account"])


def get_payment_provider() -> PaymentProvider:
    return PaystackPaymentAdapter()


def _build_salary_account_response(
    db: Session,
    *,
    user: User,
    salary_account: SalaryAccount,
) -> SalaryAccountResponse:
    balance_kobo = get_salary_account_balance(db, salary_account)
    next_date = (
        compute_next_expected_salary_date(user.expected_salary_day)
        if user.expected_salary_day is not None
        else None
    )
    return SalaryAccountResponse(
        id=salary_account.id,
        provider=salary_account.provider,
        account_number=salary_account.account_number,
        account_name=salary_account.account_name,
        bank_name=salary_account.bank_name,
        bank_slug=salary_account.bank_slug,
        currency=salary_account.currency,
        is_active=salary_account.is_active,
        balance_kobo=balance_kobo,
        balance_formatted=format_kobo(balance_kobo, salary_account.currency),
        expected_salary_day=user.expected_salary_day,
        next_expected_salary_date=next_date,
        created_at=salary_account.created_at,
    )


@router.get("", response_model=SalaryAccountResponse)
def read_salary_account(
    current_user: User = Depends(require_kyc_approved),
    db: Session = Depends(get_db),
) -> SalaryAccountResponse:
    salary_account = db.scalar(select(SalaryAccount).where(SalaryAccount.user_id == current_user.id))
    if salary_account is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Salary collection account has not been provisioned yet.",
        )
    return _build_salary_account_response(db, user=current_user, salary_account=salary_account)


@router.post("/provision", response_model=SalaryAccountResponse, status_code=status.HTTP_201_CREATED)
def provision_salary_account(
    request: Request,
    current_user: User = Depends(require_kyc_approved),
    db: Session = Depends(get_db),
    payment_provider: PaymentProvider = Depends(get_payment_provider),
) -> SalaryAccountResponse:
    try:
        salary_account = provision_user_salary_account(
            db,
            user=current_user,
            payment_provider=payment_provider,
            request=request,
        )
    except PaystackIntegrationError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Payment provider error: {exc}",
        ) from exc

    return _build_salary_account_response(db, user=current_user, salary_account=salary_account)


@router.put("/expected-salary-day", response_model=ExpectedSalaryDayResponse)
def update_expected_salary_day(
    request: Request,
    payload: ExpectedSalaryDayRequest,
    current_user: User = Depends(require_kyc_approved),
    db: Session = Depends(get_db),
) -> ExpectedSalaryDayResponse:
    current_user.expected_salary_day = payload.expected_salary_day
    next_date = compute_next_expected_salary_date(payload.expected_salary_day)
    record_audit_log(
        db,
        action="salary_account.expected_day.updated",
        resource_type="user",
        resource_id=str(current_user.id),
        actor_user_id=current_user.id,
        request=request,
        metadata={
            "expected_salary_day": payload.expected_salary_day,
            "next_expected_salary_date": next_date.isoformat(),
        },
    )
    db.commit()
    return ExpectedSalaryDayResponse(
        expected_salary_day=payload.expected_salary_day,
        next_expected_salary_date=next_date,
    )
