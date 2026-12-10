from datetime import UTC, datetime
import hashlib
import json
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.integrations.kyc.dojah import DojahVerificationAdapter
from app.integrations.payments.paystack import PaystackPaymentAdapter
from app.models.kyc import KycVerification
from app.models.salary import SalaryAccount, WebhookEvent
from app.models.user import KycStatus, User
from app.services.audit import record_audit_log
from app.services.kyc import dispatch_kyc_status_email
from app.services.payouts import finalize_payout_from_webhook
from app.services.salary import credit_salary_account

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def get_dojah_webhook_adapter() -> DojahVerificationAdapter:
    return DojahVerificationAdapter()


def get_paystack_webhook_adapter() -> PaystackPaymentAdapter:
    return PaystackPaymentAdapter()


def _resolve_salary_account_from_paystack(db: Session, data: dict[str, Any]) -> SalaryAccount | None:
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    authorization = data.get("authorization") if isinstance(data.get("authorization"), dict) else {}
    customer = data.get("customer") if isinstance(data.get("customer"), dict) else {}

    receiver_account = (
        metadata.get("receiver_account_number")
        or authorization.get("receiver_bank_account_number")
        or data.get("account_number")
    )
    if receiver_account:
        account = db.scalar(select(SalaryAccount).where(SalaryAccount.account_number == str(receiver_account)))
        if account is not None:
            return account

    customer_code = customer.get("customer_code")
    if customer_code:
        return db.scalar(select(SalaryAccount).where(SalaryAccount.provider_customer_code == str(customer_code)))
    return None


@router.post("/dojah")
async def receive_dojah_webhook(
    request: Request,
    x_dojah_signature: str | None = Header(default=None, alias="X-Dojah-Signature"),
    db: Session = Depends(get_db),
    adapter: DojahVerificationAdapter = Depends(get_dojah_webhook_adapter),
) -> dict[str, str]:
    raw_body = await request.body()
    if not adapter.verify_webhook_signature(raw_body, x_dojah_signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Dojah webhook signature.")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload.") from exc

    update = adapter.parse_webhook_event(payload)
    existing = db.scalar(
        select(WebhookEvent).where(
            WebhookEvent.provider == "dojah",
            WebhookEvent.event_id == update.event_id,
        )
    )
    if existing is not None and existing.processed:
        return {"status": "already_processed"}

    webhook_event = existing or WebhookEvent(
        provider="dojah",
        event_id=update.event_id,
        event_type=str(payload.get("event") or "kyc.update"),
        signature_valid=True,
        processed=False,
        payload=payload,
    )
    if existing is None:
        db.add(webhook_event)
        db.flush()

    verification = db.scalar(
        select(KycVerification).where(KycVerification.provider_reference == update.provider_reference)
    )
    if verification is not None:
        verification.status = update.status
        verification.failure_reason = update.failure_reason
        if update.status == KycStatus.APPROVED:
            verification.verified_at = datetime.now(UTC)
        user = db.scalar(select(User).where(User.id == verification.user_id))
        if user is not None:
            user.kyc_status = update.status
            record_audit_log(
                db,
                action="kyc.webhook.updated",
                resource_type="kyc_verification",
                resource_id=str(verification.id),
                actor_user_id=user.id,
                request=request,
                metadata={"provider": "dojah", "status": update.status.value},
            )
            dispatch_kyc_status_email(user, update.status, update.failure_reason)

    webhook_event.processed = True
    webhook_event.processed_at = datetime.now(UTC)
    db.commit()
    return {"status": "ok"}


@router.post("/paystack")
async def receive_paystack_webhook(
    request: Request,
    x_paystack_signature: str | None = Header(default=None, alias="x-paystack-signature"),
    db: Session = Depends(get_db),
    adapter: PaystackPaymentAdapter = Depends(get_paystack_webhook_adapter),
) -> dict[str, str]:
    raw_body = await request.body()
    if not adapter.verify_webhook_signature(raw_body, x_paystack_signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Paystack webhook signature.")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload.") from exc

    event_type = str(payload.get("event") or "unknown")
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    raw_event_id = data.get("id") or data.get("reference") or hashlib.sha256(raw_body).hexdigest()[:32]
    event_id = f"{event_type}:{raw_event_id}"

    existing = db.scalar(
        select(WebhookEvent).where(
            WebhookEvent.provider == "paystack",
            WebhookEvent.event_id == event_id,
        )
    )
    if existing is not None and existing.processed:
        return {"status": "already_processed"}

    webhook_event = existing or WebhookEvent(
        provider="paystack",
        event_id=event_id,
        event_type=event_type,
        signature_valid=True,
        processed=False,
        payload=payload,
    )
    if existing is None:
        db.add(webhook_event)
        db.flush()

    if event_type == "charge.success" and str(data.get("status", "")).lower() == "success":
        amount_kobo = int(data.get("amount") or 0)
        reference = str(data.get("reference") or event_id)
        salary_account = _resolve_salary_account_from_paystack(db, data)
        if salary_account is not None and amount_kobo > 0:
            credit_salary_account(
                db,
                salary_account=salary_account,
                amount_kobo=amount_kobo,
                reference=reference,
                idempotency_key=f"paystack:salary:{reference}",
                description="Confirmed salary deposit via Paystack virtual account",
                metadata={"webhook_event_id": event_id, "provider": "paystack"},
            )
            record_audit_log(
                db,
                action="salary_account.payin.confirmed",
                resource_type="salary_account",
                resource_id=str(salary_account.id),
                actor_user_id=salary_account.user_id,
                request=request,
                metadata={"amount_kobo": amount_kobo, "reference": reference},
            )
    elif event_type in {"transfer.success", "transfer.failed", "transfer.reversed"}:
        reference = str(data.get("reference") or "")
        transfer_code = data.get("transfer_code")
        outcome = event_type.split(".", 1)[1]
        reason = data.get("reason") or data.get("complete_message")
        finalize_payout_from_webhook(
            db,
            reference=reference,
            transfer_code=str(transfer_code) if transfer_code else None,
            outcome=outcome,
            reason=str(reason) if reason else None,
        )

    webhook_event.processed = True
    webhook_event.processed_at = datetime.now(UTC)
    db.commit()
    return {"status": "ok"}
