from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_verified_email
from app.core.rate_limit import limiter
from app.integrations.kyc.base import VerificationProvider
from app.integrations.kyc.dojah import DojahIntegrationError
from app.integrations.kyc.router import UnsupportedKycCountryError, get_verification_provider
from app.models.user import KycStatus, User
from app.schemas.kyc import KycAttemptSummary, KycStatusResponse, KycSubmitRequest
from app.services.kyc import get_latest_kyc_verification, submit_kyc_verification

router = APIRouter(prefix="/kyc", tags=["kyc"])


def get_kyc_provider(current_user: User = Depends(require_verified_email)) -> VerificationProvider:
    try:
        return get_verification_provider(current_user.country)
    except UnsupportedKycCountryError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get("/status", response_model=KycStatusResponse)
def read_kyc_status(
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> KycStatusResponse:
    latest = get_latest_kyc_verification(db, current_user.id)
    summary = (
        KycAttemptSummary(
            id=latest.id,
            provider=latest.provider,
            verification_type=latest.verification_type,
            identifier_last4=latest.identifier_last4,
            status=latest.status,
            liveness_passed=latest.liveness_passed,
            liveness_score=latest.liveness_score,
            failure_reason=latest.failure_reason,
            verified_at=latest.verified_at,
            created_at=latest.created_at,
        )
        if latest is not None
        else None
    )
    return KycStatusResponse(
        kyc_status=current_user.kyc_status,
        country=current_user.country,
        latest_verification=summary,
    )


@router.post("/verify", response_model=KycStatusResponse)
@limiter.limit("10/minute")
def verify_kyc(
    request: Request,
    payload: KycSubmitRequest,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
    provider: VerificationProvider = Depends(get_kyc_provider),
) -> KycStatusResponse:
    if not current_user.country or not current_user.phone_number:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Complete profile onboarding (country and phone_number) before submitting KYC.",
        )

    if current_user.kyc_status == KycStatus.APPROVED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Identity verification is already approved.",
        )

    try:
        verification = submit_kyc_verification(
            db,
            user=current_user,
            payload=payload,
            provider=provider,
            request=request,
        )
    except DojahIntegrationError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"KYC provider error: {exc}",
        ) from exc

    return KycStatusResponse(
        kyc_status=current_user.kyc_status,
        country=current_user.country,
        latest_verification=KycAttemptSummary(
            id=verification.id,
            provider=verification.provider,
            verification_type=verification.verification_type,
            identifier_last4=verification.identifier_last4,
            status=verification.status,
            liveness_passed=verification.liveness_passed,
            liveness_score=verification.liveness_score,
            failure_reason=verification.failure_reason,
            verified_at=verification.verified_at,
            created_at=verification.created_at,
        ),
    )
