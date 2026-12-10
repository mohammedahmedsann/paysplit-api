import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_verified_email
from app.api.routes.salary_account import get_payment_provider
from app.integrations.payments.base import PaymentProvider
from app.integrations.payments.paystack import PaystackIntegrationError
from app.models.beneficiary import Beneficiary
from app.models.user import User
from app.schemas.beneficiary import BankResponse, BeneficiaryCreateRequest, BeneficiaryResponse
from app.services.audit import record_audit_log
from app.services.salary import mask_account_number

router = APIRouter(prefix="/beneficiaries", tags=["beneficiaries"])


def _to_beneficiary_response(b: Beneficiary) -> BeneficiaryResponse:
    return BeneficiaryResponse(
        id=b.id,
        label=b.label,
        account_name=b.account_name,
        account_number_masked=mask_account_number(b.account_number),
        bank_code=b.bank_code,
        bank_name=b.bank_name,
        currency=b.currency,
        is_active=b.is_active,
        created_at=b.created_at,
    )


@router.get("/banks", response_model=list[BankResponse])
def list_supported_banks(
    country: str = "nigeria",
    _: User = Depends(require_verified_email),
    payment_provider: PaymentProvider = Depends(get_payment_provider),
) -> list[BankResponse]:
    try:
        banks = payment_provider.list_banks(country=country)
    except PaystackIntegrationError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    return [
        BankResponse(
            name=b.name,
            code=b.code,
            slug=b.slug,
            country=b.country,
            currency=b.currency,
        )
        for b in banks
    ]


@router.get("", response_model=list[BeneficiaryResponse])
def list_beneficiaries(
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> list[BeneficiaryResponse]:
    items = list(
        db.scalars(
            select(Beneficiary)
            .where(Beneficiary.user_id == current_user.id, Beneficiary.is_active.is_(True))
            .order_by(Beneficiary.created_at.asc())
        )
    )
    return [_to_beneficiary_response(b) for b in items]


@router.post("", response_model=BeneficiaryResponse, status_code=status.HTTP_201_CREATED)
def create_beneficiary(
    request: Request,
    payload: BeneficiaryCreateRequest,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
    payment_provider: PaymentProvider = Depends(get_payment_provider),
) -> BeneficiaryResponse:
    try:
        resolved = payment_provider.resolve_bank_account(
            account_number=payload.account_number,
            bank_code=payload.bank_code,
        )
    except PaystackIntegrationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Could not verify beneficiary bank account: {exc}",
        ) from exc

    beneficiary = Beneficiary(
        user_id=current_user.id,
        label=payload.label.strip(),
        account_name=resolved.account_name or payload.label.strip(),
        account_number=payload.account_number,
        account_number_last4=payload.account_number[-4:],
        bank_code=payload.bank_code,
        bank_name=payload.bank_name,
        provider=payment_provider.provider_name,
        currency="NGN",
        is_active=True,
    )
    db.add(beneficiary)
    db.flush()

    record_audit_log(
        db,
        action="beneficiary.created",
        resource_type="beneficiary",
        resource_id=str(beneficiary.id),
        actor_user_id=current_user.id,
        request=request,
        metadata={
            "bank_code": payload.bank_code,
            "account_number_masked": mask_account_number(payload.account_number),
        },
    )
    db.commit()
    db.refresh(beneficiary)
    return _to_beneficiary_response(beneficiary)


@router.delete("/{beneficiary_id}", status_code=status.HTTP_200_OK)
def deactivate_beneficiary(
    beneficiary_id: uuid.UUID,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    beneficiary = db.scalar(
        select(Beneficiary).where(
            Beneficiary.id == beneficiary_id,
            Beneficiary.user_id == current_user.id,
        )
    )
    if beneficiary is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Beneficiary not found.")
    beneficiary.is_active = False
    db.commit()
    return {"status": "deactivated"}
