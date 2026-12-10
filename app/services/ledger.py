from collections import defaultdict
from dataclasses import dataclass
from typing import Any
import uuid

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models.ledger import (
    EntryType,
    JournalEntry,
    LedgerAccount,
    LedgerAccountType,
    LedgerLine,
    LineDirection,
)


class LedgerError(Exception):
    """Base error for double-entry ledger invariant violations."""


class UnbalancedEntryError(LedgerError):
    """Raised when debits do not equal credits or posting count is invalid."""


class InsufficientFundsError(LedgerError):
    """Raised when a debit would cause a user-owned account balance to go negative."""


class CurrencyMismatchError(LedgerError):
    """Raised when accounts and entry currencies do not match."""


@dataclass(frozen=True)
class PostingInstruction:
    """Single debit or credit leg for a journal entry."""

    account_id: uuid.UUID
    direction: LineDirection
    amount_minor: int


def get_account_balance(db: Session, account_id: uuid.UUID) -> int:
    """Compute authoritative account balance (credits - debits) in minor units."""
    signed_expr = case(
        (LedgerLine.direction == LineDirection.CREDIT, LedgerLine.amount_minor),
        else_=-LedgerLine.amount_minor,
    )
    stmt = select(func.coalesce(func.sum(signed_expr), 0)).where(LedgerLine.account_id == account_id)
    return int(db.execute(stmt).scalar_one())


def get_or_create_system_account(
    db: Session,
    *,
    account_type: LedgerAccountType,
    currency: str = "NGN",
    name: str | None = None,
) -> LedgerAccount:
    """Fetch or create a platform-level system ledger account (user_id is NULL)."""
    if account_type not in (
        LedgerAccountType.SYSTEM_SOURCE,
        LedgerAccountType.EXTERNAL_PAYOUT_CLEARING,
    ):
        raise LedgerError(f"{account_type.value} is not a system-level account type.")

    stmt = select(LedgerAccount).where(
        LedgerAccount.user_id.is_(None),
        LedgerAccount.account_type == account_type,
        LedgerAccount.currency == currency,
    )
    account = db.execute(stmt).scalar_one_or_none()
    if account is not None:
        return account

    account = LedgerAccount(
        user_id=None,
        account_type=account_type,
        currency=currency,
        name=name or f"{account_type.value}:{currency}",
    )
    db.add(account)
    db.flush()
    return account


def post_journal_entry(
    db: Session,
    *,
    reference: str,
    idempotency_key: str,
    entry_type: EntryType,
    currency: str,
    description: str,
    postings: list[PostingInstruction],
    metadata: dict[str, Any] | None = None,
) -> JournalEntry:
    """Atomically validate and record a balanced double-entry journal transaction."""
    if len(postings) < 2:
        raise UnbalancedEntryError("A journal entry requires at least two posting lines.")

    existing = db.execute(
        select(JournalEntry).where(JournalEntry.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    total_debits = 0
    total_credits = 0
    net_delta_by_account: dict[uuid.UUID, int] = defaultdict(int)

    for leg in postings:
        if leg.amount_minor <= 0:
            raise UnbalancedEntryError("All ledger posting amounts must be strictly positive integers.")
        if leg.direction == LineDirection.DEBIT:
            total_debits += leg.amount_minor
            net_delta_by_account[leg.account_id] -= leg.amount_minor
        else:
            total_credits += leg.amount_minor
            net_delta_by_account[leg.account_id] += leg.amount_minor

    if total_debits != total_credits:
        raise UnbalancedEntryError(
            f"Unbalanced journal entry: debits={total_debits} != credits={total_credits}."
        )

    # Lock involved accounts in deterministic order to avoid deadlocks under concurrency.
    sorted_account_ids = sorted(net_delta_by_account.keys(), key=lambda uid: str(uid))
    locked_accounts = (
        db.execute(
            select(LedgerAccount)
            .where(LedgerAccount.id.in_(sorted_account_ids))
            .order_by(LedgerAccount.id)
            .with_for_update()
        )
        .scalars()
        .all()
    )
    accounts_by_id = {acct.id: acct for acct in locked_accounts}
    if len(accounts_by_id) != len(sorted_account_ids):
        missing = set(sorted_account_ids) - set(accounts_by_id.keys())
        raise LedgerError(f"Ledger account(s) not found: {sorted(str(m) for m in missing)}")

    for account_id, delta in net_delta_by_account.items():
        account = accounts_by_id[account_id]
        if account.currency != currency:
            raise CurrencyMismatchError(
                f"Account {account.id} currency {account.currency} != entry currency {currency}."
            )
        if delta < 0 and account.account_type in (
            LedgerAccountType.SALARY_COLLECTION,
            LedgerAccountType.WALLET,
        ):
            current_balance = get_account_balance(db, account.id)
            if current_balance + delta < 0:
                raise InsufficientFundsError(
                    f"Insufficient balance on account {account.id}: "
                    f"available={current_balance}, requested_debit={-delta}."
                )

    entry = JournalEntry(
        reference=reference,
        idempotency_key=idempotency_key,
        entry_type=entry_type,
        currency=currency,
        description=description,
        metadata_json=metadata,
    )
    db.add(entry)
    db.flush()

    for leg in postings:
        db.add(
            LedgerLine(
                journal_entry_id=entry.id,
                account_id=leg.account_id,
                direction=leg.direction,
                amount_minor=leg.amount_minor,
                currency=currency,
            )
        )

    db.flush()
    return entry
