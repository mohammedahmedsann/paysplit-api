import calendar
from datetime import UTC, date, datetime
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.payments.base import PaymentProvider, VirtualAccountInput
from app.models.ledger import EntryType, JournalEntry, LedgerAccount, LedgerAccountType, LineDirection
from app.models.salary import SalaryAccount
from app.models.split import SplitRunTrigger
from app.models.user import User
from app.services.audit import record_audit_log
from app.services.email_templates import build_salary_received_email
from app.services.ledger import (
    PostingInstruction,
    get_account_balance,
    get_or_create_system_account,
    post_journal_entry,
)
from app.worker.tasks.email import send_transactional_email


def format_kobo(amount_kobo: int, currency: str = "NGN") -> str:
    major = amount_kobo / 100
    return f"{currency} {major:,.2f}"


def mask_account_number(account_number: str) -> str:
    if len(account_number) <= 4:
        return account_number
    return f"{'*' * (len(account_number) - 4)}{account_number[-4:]}"


def compute_next_expected_salary_date(expected_day: int, today: date | None = None) -> date:
    """Compute the next expected salary date, clamping days 29-31 to month-end."""
    ref = today or datetime.now(UTC).date()
    days_in_month = calendar.monthrange(ref.year, ref.month)[1]
    clamped_day = min(expected_day, days_in_month)
    candidate = date(ref.year, ref.month, clamped_day)
    if candidate < ref:
        next_year = ref.year + (1 if ref.month == 12 else 0)
        next_month = 1 if ref.month == 12 else ref.month + 1
        next_days = calendar.monthrange(next_year, next_month)[1]
        candidate = date(next_year, next_month, min(expected_day, next_days))
    return candidate


def provision_user_salary_account(
    db: Session,
    *,
    user: User,
    payment_provider: PaymentProvider,
    request: Request | None = None,
) -> SalaryAccount:
    """Idempotently provision a dedicated virtual salary collection account and its ledger account."""
    existing = db.scalar(select(SalaryAccount).where(SalaryAccount.user_id == user.id))
    if existing is not None:
        return existing

    ledger_account = LedgerAccount(
        user_id=user.id,
        account_type=LedgerAccountType.SALARY_COLLECTION,
        currency="NGN",
        name=f"Salary Collection ({user.first_name} {user.last_name})",
    )
    db.add(ledger_account)
    db.flush()

    va = payment_provider.provision_virtual_account(
        VirtualAccountInput(
            user_id=str(user.id),
            email=user.email,
            first_name=user.first_name,
            last_name=user.last_name,
            phone_number=user.phone_number,
        )
    )

    salary_account = SalaryAccount(
        user_id=user.id,
        ledger_account_id=ledger_account.id,
        provider=va.provider,
        provider_customer_code=va.provider_customer_code,
        provider_account_id=va.provider_account_id,
        account_number=va.account_number,
        account_name=va.account_name,
        bank_name=va.bank_name,
        bank_slug=va.bank_slug,
        currency=va.currency,
        is_active=True,
        provider_payload=va.raw_payload,
    )
    db.add(salary_account)
    db.flush()

    record_audit_log(
        db,
        action="salary_account.provisioned",
        resource_type="salary_account",
        resource_id=str(salary_account.id),
        actor_user_id=user.id,
        request=request,
        metadata={
            "provider": va.provider,
            "bank_name": va.bank_name,
            "account_number_masked": mask_account_number(va.account_number),
        },
    )
    db.commit()
    db.refresh(salary_account)
    return salary_account


def get_salary_account_balance(db: Session, salary_account: SalaryAccount) -> int:
    return get_account_balance(db, salary_account.ledger_account_id)


def credit_salary_account(
    db: Session,
    *,
    salary_account: SalaryAccount,
    amount_kobo: int,
    reference: str,
    idempotency_key: str,
    description: str = "Confirmed incoming salary deposit",
    metadata: dict[str, Any] | None = None,
    auto_split: bool = True,
    dispatch_payouts: bool = True,
) -> JournalEntry:
    """Record a confirmed salary pay-in in the double-entry ledger and notify the user."""
    system_source = get_or_create_system_account(
        db,
        account_type=LedgerAccountType.SYSTEM_SOURCE,
        currency=salary_account.currency,
        name="External Salary Clearing Source",
    )

    entry = post_journal_entry(
        db,
        reference=reference,
        idempotency_key=idempotency_key,
        entry_type=EntryType.SALARY_DEPOSIT,
        currency=salary_account.currency,
        description=description,
        postings=[
            PostingInstruction(
                account_id=system_source.id,
                direction=LineDirection.DEBIT,
                amount_minor=amount_kobo,
            ),
            PostingInstruction(
                account_id=salary_account.ledger_account_id,
                direction=LineDirection.CREDIT,
                amount_minor=amount_kobo,
            ),
        ],
        metadata=metadata,
    )

    user = db.scalar(select(User).where(User.id == salary_account.user_id))
    if user is not None:
        content = build_salary_received_email(
            first_name=user.first_name,
            amount_formatted=format_kobo(amount_kobo, salary_account.currency),
            account_number_masked=mask_account_number(salary_account.account_number),
            reference=reference,
            received_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        )
        send_transactional_email.delay(user.email, content.subject, content.html, content.text)

        if auto_split:
            from app.services.split_engine import execute_split_run

            execute_split_run(
                db,
                user=user,
                salary_account=salary_account,
                trigger_type=SplitRunTrigger.AUTOMATIC_PAYIN,
                base_amount_kobo=amount_kobo,
                idempotency_key=f"split:payin:{entry.id}",
                source_reference=reference,
                dispatch_payouts=dispatch_payouts,
            )

    return entry
