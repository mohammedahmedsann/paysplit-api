from datetime import UTC, datetime
import hashlib

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.kyc.base import KycVerificationInput, VerificationProvider
from app.models.kyc import KycVerification
from app.models.user import KycStatus, User
from app.schemas.kyc import KycSubmitRequest
from app.services.audit import record_audit_log
from app.services.email_templates import build_kyc_result_email
from app.worker.tasks.email import send_transactional_email


def _hash_identifier(identifier: str) -> str:
    return hashlib.sha256(identifier.encode("utf-8")).hexdigest()


def dispatch_kyc_status_email(user: User, status: KycStatus, failure_reason: str | None = None) -> None:
    if status == KycStatus.APPROVED:
        next_step = "Your identity is verified. You can now provision your dedicated salary account."
    elif status == KycStatus.ACTION_REQUIRED:
        next_step = failure_reason or "Please complete the required verification step and resubmit."
    elif status == KycStatus.REJECTED:
        next_step = failure_reason or "Verification was unsuccessful. Please review your details and try again."
    else:
        next_step = "Your verification is currently under review. We will notify you once complete."

    content = build_kyc_result_email(
        first_name=user.first_name,
        status=status.value.replace("_", " "),
        next_step=next_step,
    )
    send_transactional_email.delay(user.email, content.subject, content.html, content.text)


def submit_kyc_verification(
    db: Session,
    *,
    user: User,
    payload: KycSubmitRequest,
    provider: VerificationProvider,
    request: Request | None = None,
) -> KycVerification:
    """Run identity + liveness verification via the region-selected provider and persist result."""
    user.kyc_status = KycStatus.IN_PROGRESS
    db.flush()

    result = provider.verify_identity(
        KycVerificationInput(
            user_id=str(user.id),
            country=user.country or "NG",
            first_name=user.first_name,
            last_name=user.last_name,
            verification_type=payload.verification_type,
            identifier=payload.identifier,
            selfie_image_base64=payload.selfie_image_base64,
            phone_number=user.phone_number,
            date_of_birth=payload.date_of_birth,
        )
    )

    now = datetime.now(UTC)
    verification = KycVerification(
        user_id=user.id,
        country=user.country or "NG",
        provider=result.provider,
        verification_type=payload.verification_type,
        identifier_last4=payload.identifier[-4:],
        identifier_hash=_hash_identifier(payload.identifier),
        provider_reference=result.provider_reference,
        status=result.status,
        liveness_passed=result.liveness_passed,
        liveness_score=result.liveness_score,
        failure_reason=result.failure_reason,
        provider_payload=result.raw_payload,
        verified_at=now if result.status == KycStatus.APPROVED else None,
    )
    db.add(verification)
    user.kyc_status = result.status

    record_audit_log(
        db,
        action="kyc.verification.submitted",
        resource_type="kyc_verification",
        resource_id=str(verification.id),
        actor_user_id=user.id,
        request=request,
        metadata={
            "provider": result.provider,
            "verification_type": payload.verification_type,
            "status": result.status.value,
            "liveness_passed": result.liveness_passed,
        },
    )
    db.commit()
    db.refresh(verification)

    dispatch_kyc_status_email(user, result.status, result.failure_reason)
    return verification


def get_latest_kyc_verification(db: Session, user_id) -> KycVerification | None:
    return db.scalar(
        select(KycVerification)
        .where(KycVerification.user_id == user_id)
        .order_by(KycVerification.created_at.desc())
        .limit(1)
    )
