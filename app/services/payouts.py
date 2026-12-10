from datetime import UTC, datetime
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.payments.base import PaymentProvider
from app.integrations.payments.paystack import PaystackIntegrationError
from app.models.beneficiary import Beneficiary
from app.models.ledger import EntryType, LedgerAccountType, LineDirection
from app.models.salary import SalaryAccount
from app.models.split import PayoutStatus, PayoutTransfer, SplitExecutionItem, SplitExecutionStatus
from app.models.user import User
from app.services.email_templates import (
    build_disbursement_receipt_email,
    build_failed_transfer_alert_email,
)
from app.services.ledger import (
    PostingInstruction,
    get_or_create_system_account,
    post_journal_entry,
)
from app.services.salary import format_kobo
from app.worker.tasks.email import send_transactional_email


class PayoutRetryableError(RuntimeError):
    """Raised when an outbound transfer fails transiently and should be retried."""


def _send_disbursement_receipt(db: Session, payout: PayoutTransfer, beneficiary: Beneficiary) -> None:
    user = db.scalar(select(User).where(User.id == payout.user_id))
    if user is None:
        return
    content = build_disbursement_receipt_email(
        first_name=user.first_name,
        destination_name=f"{beneficiary.label} ({beneficiary.account_name})",
        destination_type="Beneficiary Transfer",
        amount_formatted=format_kobo(payout.amount_kobo, payout.currency),
        reference=payout.reference,
        status="Completed",
        executed_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
    )
    send_transactional_email.delay(user.email, content.subject, content.html, content.text)


def _send_failed_alert(db: Session, payout: PayoutTransfer, beneficiary: Beneficiary, reason: str) -> None:
    user = db.scalar(select(User).where(User.id == payout.user_id))
    if user is None:
        return
    content = build_failed_transfer_alert_email(
        first_name=user.first_name,
        destination_name=f"{beneficiary.label} ({beneficiary.account_name})",
        amount_formatted=format_kobo(payout.amount_kobo, payout.currency),
        reference=payout.reference,
        reason=reason,
    )
    send_transactional_email.delay(user.email, content.subject, content.html, content.text)


def reverse_failed_payout(
    db: Session,
    *,
    payout: PayoutTransfer,
    reason: str,
    final_status: PayoutStatus = PayoutStatus.FAILED,
) -> PayoutTransfer:
    """Post a compensating ledger reversal returning reserved funds to the salary account."""
    if payout.reversal_journal_entry_id is not None:
        return payout

    salary_account = db.scalar(select(SalaryAccount).where(SalaryAccount.user_id == payout.user_id))
    clearing = get_or_create_system_account(
        db,
        account_type=LedgerAccountType.EXTERNAL_PAYOUT_CLEARING,
        currency=payout.currency,
        name="External Payout Clearing Account",
    )

    if salary_account is not None:
        reversal_entry = post_journal_entry(
            db,
            reference=f"REV-{payout.reference}",
            idempotency_key=f"payout:reversal:{payout.id}",
            entry_type=EntryType.BENEFICIARY_PAYOUT_REVERSAL,
            currency=payout.currency,
            description=f"Reversal for failed payout {payout.reference}: {reason}",
            postings=[
                PostingInstruction(
                    account_id=clearing.id,
                    direction=LineDirection.DEBIT,
                    amount_minor=payout.amount_kobo,
                ),
                PostingInstruction(
                    account_id=salary_account.ledger_account_id,
                    direction=LineDirection.CREDIT,
                    amount_minor=payout.amount_kobo,
                ),
            ],
            metadata={"payout_id": str(payout.id), "reason": reason},
        )
        payout.reversal_journal_entry_id = reversal_entry.id

    payout.status = final_status
    payout.failure_reason = reason[:255]

    item = db.scalar(select(SplitExecutionItem).where(SplitExecutionItem.id == payout.split_execution_item_id))
    if item is not None:
        item.status = SplitExecutionStatus.REVERSED
        item.failure_reason = reason[:255]

    beneficiary = db.scalar(select(Beneficiary).where(Beneficiary.id == payout.beneficiary_id))
    db.commit()
    db.refresh(payout)

    if beneficiary is not None:
        _send_failed_alert(db, payout, beneficiary, reason)
    return payout


def process_payout_transfer(
    db: Session,
    *,
    payout_id: uuid.UUID,
    payment_provider: PaymentProvider,
    max_retries: int = 3,
) -> PayoutTransfer:
    """Execute a pending PayoutTransfer via PaymentProvider with retry & reversal safety."""
    payout = db.scalar(select(PayoutTransfer).where(PayoutTransfer.id == payout_id))
    if payout is None:
        raise ValueError(f"PayoutTransfer {payout_id} not found.")

    if payout.status in {PayoutStatus.SUCCESS, PayoutStatus.REVERSED, PayoutStatus.FAILED}:
        return payout

    beneficiary = db.scalar(select(Beneficiary).where(Beneficiary.id == payout.beneficiary_id))
    if beneficiary is None:
        return reverse_failed_payout(db, payout=payout, reason="Beneficiary record not found.")

    try:
        if not beneficiary.provider_recipient_code:
            recipient = payment_provider.create_transfer_recipient(
                name=beneficiary.account_name,
                account_number=beneficiary.account_number,
                bank_code=beneficiary.bank_code,
                currency=beneficiary.currency,
            )
            beneficiary.provider_recipient_code = recipient.recipient_code
            payout.provider_recipient_code = recipient.recipient_code
            db.flush()

        result = payment_provider.initiate_transfer(
            amount_kobo=payout.amount_kobo,
            recipient_code=beneficiary.provider_recipient_code or "",
            reference=payout.reference,
            reason=f"PaySplit transfer to {beneficiary.label}",
        )
    except PaystackIntegrationError as exc:
        payout.retry_count += 1
        payout.failure_reason = str(exc)[:255]
        db.commit()
        if payout.retry_count <= max_retries:
            raise PayoutRetryableError(str(exc)) from exc
        return reverse_failed_payout(db, payout=payout, reason=str(exc))

    payout.provider_transfer_code = result.transfer_code
    item = db.scalar(select(SplitExecutionItem).where(SplitExecutionItem.id == payout.split_execution_item_id))

    if result.status == "success":
        payout.status = PayoutStatus.SUCCESS
        if item is not None:
            item.status = SplitExecutionStatus.COMPLETED
        db.commit()
        db.refresh(payout)
        _send_disbursement_receipt(db, payout, beneficiary)
        return payout

    if result.status == "failed":
        return reverse_failed_payout(db, payout=payout, reason="Provider transfer failed immediately.")

    payout.status = PayoutStatus.PROCESSING
    db.commit()
    db.refresh(payout)
    return payout


def finalize_payout_from_webhook(
    db: Session,
    *,
    reference: str,
    transfer_code: str | None,
    outcome: str,
    reason: str | None = None,
) -> PayoutTransfer | None:
    """Finalize an asynchronous outbound transfer from a provider webhook."""
    payout = db.scalar(select(PayoutTransfer).where(PayoutTransfer.reference == reference))
    if payout is None and transfer_code:
        payout = db.scalar(select(PayoutTransfer).where(PayoutTransfer.provider_transfer_code == transfer_code))
    if payout is None:
        return None

    if payout.status in {PayoutStatus.SUCCESS, PayoutStatus.REVERSED}:
        return payout

    beneficiary = db.scalar(select(Beneficiary).where(Beneficiary.id == payout.beneficiary_id))
    item = db.scalar(select(SplitExecutionItem).where(SplitExecutionItem.id == payout.split_execution_item_id))

    if outcome == "success":
        payout.status = PayoutStatus.SUCCESS
        if item is not None:
            item.status = SplitExecutionStatus.COMPLETED
        db.commit()
        db.refresh(payout)
        if beneficiary is not None:
            _send_disbursement_receipt(db, payout, beneficiary)
        return payout

    final_status = PayoutStatus.REVERSED if outcome == "reversed" else PayoutStatus.FAILED
    return reverse_failed_payout(
        db,
        payout=payout,
        reason=reason or f"Transfer {outcome} at payment provider.",
        final_status=final_status,
    )
