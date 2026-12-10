import pytest
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.models.ledger import EntryType, LedgerAccount, LedgerAccountType, LineDirection
from app.models.user import User
from app.services.ledger import (
    InsufficientFundsError,
    PostingInstruction,
    UnbalancedEntryError,
    get_account_balance,
    get_or_create_system_account,
    post_journal_entry,
)


def _create_user_and_accounts(db: Session) -> tuple[User, LedgerAccount, LedgerAccount]:
    user = User(
        first_name="Chidi",
        last_name="Nwosu",
        email="chidi@example.com",
        password_hash=hash_password("Password1"),
    )
    db.add(user)
    db.flush()

    salary_acct = LedgerAccount(
        user_id=user.id,
        account_type=LedgerAccountType.SALARY_COLLECTION,
        currency="NGN",
        name="Salary Collection",
    )
    savings_acct = LedgerAccount(
        user_id=user.id,
        account_type=LedgerAccountType.WALLET,
        currency="NGN",
        name="Emergency Wallet",
    )
    db.add_all([salary_acct, savings_acct])
    db.flush()
    return user, salary_acct, savings_acct


def test_double_entry_deposit_allocation_reversal_and_idempotency(db_session: Session) -> None:
    _, salary_acct, savings_acct = _create_user_and_accounts(db_session)
    sys_source = get_or_create_system_account(
        db_session, account_type=LedgerAccountType.SYSTEM_SOURCE, currency="NGN"
    )
    payout_clearing = get_or_create_system_account(
        db_session, account_type=LedgerAccountType.EXTERNAL_PAYOUT_CLEARING, currency="NGN"
    )

    # 600,000.00 NGN = 60,000,000 kobo
    e1 = post_journal_entry(
        db_session,
        reference="SAL-001",
        idempotency_key="idem-sal-001",
        entry_type=EntryType.SALARY_DEPOSIT,
        currency="NGN",
        description="Monthly salary deposit",
        postings=[
            PostingInstruction(sys_source.id, LineDirection.DEBIT, 60_000_000),
            PostingInstruction(salary_acct.id, LineDirection.CREDIT, 60_000_000),
        ],
    )
    # Replaying identical idempotency key does not duplicate movement
    e1_replay = post_journal_entry(
        db_session,
        reference="SAL-001-DUP",
        idempotency_key="idem-sal-001",
        entry_type=EntryType.SALARY_DEPOSIT,
        currency="NGN",
        description="Monthly salary deposit",
        postings=[
            PostingInstruction(sys_source.id, LineDirection.DEBIT, 60_000_000),
            PostingInstruction(salary_acct.id, LineDirection.CREDIT, 60_000_000),
        ],
    )
    assert e1.id == e1_replay.id
    assert get_account_balance(db_session, salary_acct.id) == 60_000_000

    # Allocate 200,000 NGN to savings wallet
    post_journal_entry(
        db_session,
        reference="ALLOC-001",
        idempotency_key="idem-alloc-001",
        entry_type=EntryType.WALLET_ALLOCATION,
        currency="NGN",
        description="Allocate to Emergency Wallet",
        postings=[
            PostingInstruction(salary_acct.id, LineDirection.DEBIT, 20_000_000),
            PostingInstruction(savings_acct.id, LineDirection.CREDIT, 20_000_000),
        ],
    )
    assert get_account_balance(db_session, salary_acct.id) == 40_000_000
    assert get_account_balance(db_session, savings_acct.id) == 20_000_000

    # Reserve 100,000 NGN for beneficiary payout, then reverse on failure
    post_journal_entry(
        db_session,
        reference="PAYOUT-001",
        idempotency_key="idem-payout-001",
        entry_type=EntryType.BENEFICIARY_PAYOUT_RESERVE,
        currency="NGN",
        description="Transfer to Mother",
        postings=[
            PostingInstruction(salary_acct.id, LineDirection.DEBIT, 10_000_000),
            PostingInstruction(payout_clearing.id, LineDirection.CREDIT, 10_000_000),
        ],
    )
    assert get_account_balance(db_session, salary_acct.id) == 30_000_000

    post_journal_entry(
        db_session,
        reference="REV-001",
        idempotency_key="idem-rev-001",
        entry_type=EntryType.BENEFICIARY_PAYOUT_REVERSAL,
        currency="NGN",
        description="Reversal for failed transfer to Mother",
        postings=[
            PostingInstruction(payout_clearing.id, LineDirection.DEBIT, 10_000_000),
            PostingInstruction(salary_acct.id, LineDirection.CREDIT, 10_000_000),
        ],
    )
    assert get_account_balance(db_session, salary_acct.id) == 40_000_000
    assert get_account_balance(db_session, payout_clearing.id) == 0


def test_ledger_rejects_unbalanced_and_overdraft_entries(db_session: Session) -> None:
    _, salary_acct, savings_acct = _create_user_and_accounts(db_session)

    with pytest.raises(UnbalancedEntryError):
        post_journal_entry(
            db_session,
            reference="BAD-001",
            idempotency_key="idem-bad-001",
            entry_type=EntryType.WALLET_ALLOCATION,
            currency="NGN",
            description="Unbalanced entry",
            postings=[
                PostingInstruction(salary_acct.id, LineDirection.DEBIT, 5_000),
                PostingInstruction(savings_acct.id, LineDirection.CREDIT, 4_000),
            ],
        )

    with pytest.raises(InsufficientFundsError):
        post_journal_entry(
            db_session,
            reference="OVER-001",
            idempotency_key="idem-over-001",
            entry_type=EntryType.WALLET_ALLOCATION,
            currency="NGN",
            description="Overdraft attempt",
            postings=[
                PostingInstruction(salary_acct.id, LineDirection.DEBIT, 5_000),
                PostingInstruction(savings_acct.id, LineDirection.CREDIT, 5_000),
            ],
        )
