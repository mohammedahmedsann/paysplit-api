from datetime import UTC, datetime
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.beneficiary import Beneficiary
from app.models.ledger import EntryType, LedgerAccountType, LineDirection
from app.models.salary import SalaryAccount
from app.models.split import (
    DestinationType,
    PayoutStatus,
    PayoutTransfer,
    RuleType,
    SplitExecutionItem,
    SplitExecutionStatus,
    SplitRule,
    SplitRun,
    SplitRunStatus,
    SplitRunTrigger,
)
from app.models.user import User
from app.models.wallet import Wallet
from app.services.audit import record_audit_log
from app.services.ledger import (
    PostingInstruction,
    get_account_balance,
    get_or_create_system_account,
    post_journal_entry,
)


def execute_split_run(
    db: Session,
    *,
    user: User,
    salary_account: SalaryAccount,
    trigger_type: SplitRunTrigger,
    base_amount_kobo: int,
    idempotency_key: str,
    source_reference: str | None = None,
    dispatch_payouts: bool = True,
) -> SplitRun:
    """Deterministically evaluate and execute active split rules in priority order."""
    existing = db.scalar(select(SplitRun).where(SplitRun.idempotency_key == idempotency_key))
    if existing is not None:
        return existing

    rules = list(
        db.scalars(
            select(SplitRule)
            .where(SplitRule.user_id == user.id, SplitRule.is_active.is_(True))
            .order_by(SplitRule.priority.asc(), SplitRule.created_at.asc())
        )
    )

    available_kobo = get_account_balance(db, salary_account.ledger_account_id)
    remaining_kobo = min(available_kobo, base_amount_kobo)

    split_run = SplitRun(
        user_id=user.id,
        salary_account_id=salary_account.id,
        trigger_type=trigger_type,
        source_reference=source_reference,
        idempotency_key=idempotency_key,
        base_amount_kobo=base_amount_kobo,
        allocated_amount_kobo=0,
        unallocated_remainder_kobo=remaining_kobo,
        status=SplitRunStatus.COMPLETED,
    )
    db.add(split_run)
    db.flush()

    allocated_kobo = 0
    had_skip_or_failure = False
    created_payout_ids: list[uuid.UUID] = []

    for rule in rules:
        if rule.rule_type == RuleType.PERCENTAGE:
            requested = (base_amount_kobo * (rule.percentage_bps or 0)) // 10_000
        else:
            requested = rule.fixed_amount_kobo or 0

        if requested <= 0 or remaining_kobo < requested:
            had_skip_or_failure = True
            db.add(
                SplitExecutionItem(
                    split_run_id=split_run.id,
                    split_rule_id=rule.id,
                    destination_type=rule.destination_type,
                    wallet_id=rule.wallet_id,
                    beneficiary_id=rule.beneficiary_id,
                    priority_snapshot=rule.priority,
                    rule_type_snapshot=rule.rule_type,
                    requested_amount_kobo=requested,
                    executed_amount_kobo=0,
                    status=SplitExecutionStatus.SKIPPED_INSUFFICIENT_FUNDS,
                    failure_reason="Skipped — Insufficient Funds",
                )
            )
            continue

        if rule.destination_type == DestinationType.WALLET:
            wallet = db.scalar(
                select(Wallet).where(
                    Wallet.id == rule.wallet_id,
                    Wallet.user_id == user.id,
                    Wallet.is_archived.is_(False),
                )
            )
            if wallet is None:
                had_skip_or_failure = True
                db.add(
                    SplitExecutionItem(
                        split_run_id=split_run.id,
                        split_rule_id=rule.id,
                        destination_type=rule.destination_type,
                        wallet_id=rule.wallet_id,
                        beneficiary_id=None,
                        priority_snapshot=rule.priority,
                        rule_type_snapshot=rule.rule_type,
                        requested_amount_kobo=requested,
                        executed_amount_kobo=0,
                        status=SplitExecutionStatus.FAILED,
                        failure_reason="Target wallet not found or archived.",
                    )
                )
                continue

            entry = post_journal_entry(
                db,
                reference=f"SPLIT-W-{split_run.id.hex[:8].upper()}-{rule.id.hex[:6].upper()}",
                idempotency_key=f"split:{split_run.id}:rule:{rule.id}",
                entry_type=EntryType.WALLET_ALLOCATION,
                currency=salary_account.currency,
                description=f"Salary split allocation to wallet '{wallet.name}'",
                postings=[
                    PostingInstruction(
                        account_id=salary_account.ledger_account_id,
                        direction=LineDirection.DEBIT,
                        amount_minor=requested,
                    ),
                    PostingInstruction(
                        account_id=wallet.ledger_account_id,
                        direction=LineDirection.CREDIT,
                        amount_minor=requested,
                    ),
                ],
                metadata={"split_run_id": str(split_run.id), "wallet_id": str(wallet.id)},
            )
            remaining_kobo -= requested
            allocated_kobo += requested
            db.add(
                SplitExecutionItem(
                    split_run_id=split_run.id,
                    split_rule_id=rule.id,
                    destination_type=DestinationType.WALLET,
                    wallet_id=wallet.id,
                    beneficiary_id=None,
                    priority_snapshot=rule.priority,
                    rule_type_snapshot=rule.rule_type,
                    requested_amount_kobo=requested,
                    executed_amount_kobo=requested,
                    status=SplitExecutionStatus.COMPLETED,
                    journal_entry_id=entry.id,
                )
            )
        else:
            beneficiary = db.scalar(
                select(Beneficiary).where(
                    Beneficiary.id == rule.beneficiary_id,
                    Beneficiary.user_id == user.id,
                    Beneficiary.is_active.is_(True),
                )
            )
            if beneficiary is None:
                had_skip_or_failure = True
                db.add(
                    SplitExecutionItem(
                        split_run_id=split_run.id,
                        split_rule_id=rule.id,
                        destination_type=rule.destination_type,
                        wallet_id=None,
                        beneficiary_id=rule.beneficiary_id,
                        priority_snapshot=rule.priority,
                        rule_type_snapshot=rule.rule_type,
                        requested_amount_kobo=requested,
                        executed_amount_kobo=0,
                        status=SplitExecutionStatus.FAILED,
                        failure_reason="Target beneficiary not found or inactive.",
                    )
                )
                continue

            clearing = get_or_create_system_account(
                db,
                account_type=LedgerAccountType.EXTERNAL_PAYOUT_CLEARING,
                currency=salary_account.currency,
                name="External Payout Clearing Account",
            )
            entry = post_journal_entry(
                db,
                reference=f"SPLIT-B-{split_run.id.hex[:8].upper()}-{rule.id.hex[:6].upper()}",
                idempotency_key=f"split:{split_run.id}:rule:{rule.id}",
                entry_type=EntryType.BENEFICIARY_PAYOUT_RESERVE,
                currency=salary_account.currency,
                description=f"Salary split payout reserve for '{beneficiary.label}'",
                postings=[
                    PostingInstruction(
                        account_id=salary_account.ledger_account_id,
                        direction=LineDirection.DEBIT,
                        amount_minor=requested,
                    ),
                    PostingInstruction(
                        account_id=clearing.id,
                        direction=LineDirection.CREDIT,
                        amount_minor=requested,
                    ),
                ],
                metadata={"split_run_id": str(split_run.id), "beneficiary_id": str(beneficiary.id)},
            )
            remaining_kobo -= requested
            allocated_kobo += requested
            item = SplitExecutionItem(
                split_run_id=split_run.id,
                split_rule_id=rule.id,
                destination_type=DestinationType.BENEFICIARY,
                wallet_id=None,
                beneficiary_id=beneficiary.id,
                priority_snapshot=rule.priority,
                rule_type_snapshot=rule.rule_type,
                requested_amount_kobo=requested,
                executed_amount_kobo=requested,
                status=SplitExecutionStatus.PENDING_PAYOUT,
                journal_entry_id=entry.id,
            )
            db.add(item)
            db.flush()

            payout = PayoutTransfer(
                user_id=user.id,
                split_execution_item_id=item.id,
                beneficiary_id=beneficiary.id,
                provider=beneficiary.provider,
                provider_recipient_code=beneficiary.provider_recipient_code,
                reference=f"PS-OUT-{uuid.uuid4().hex[:14].upper()}",
                amount_kobo=requested,
                currency=salary_account.currency,
                status=PayoutStatus.PENDING,
                reserve_journal_entry_id=entry.id,
            )
            db.add(payout)
            db.flush()
            created_payout_ids.append(payout.id)

    split_run.allocated_amount_kobo = allocated_kobo
    split_run.unallocated_remainder_kobo = remaining_kobo
    split_run.status = SplitRunStatus.PARTIAL if had_skip_or_failure else SplitRunStatus.COMPLETED
    split_run.completed_at = datetime.now(UTC)

    record_audit_log(
        db,
        action="split_run.executed",
        resource_type="split_run",
        resource_id=str(split_run.id),
        actor_user_id=user.id,
        metadata={
            "trigger_type": trigger_type.value,
            "base_amount_kobo": base_amount_kobo,
            "allocated_amount_kobo": allocated_kobo,
            "unallocated_remainder_kobo": remaining_kobo,
            "status": split_run.status.value,
        },
    )
    db.commit()
    db.refresh(split_run)

    if dispatch_payouts and created_payout_ids:
        from app.worker.tasks.payouts import execute_payout_transfer

        for payout_id in created_payout_ids:
            execute_payout_transfer.delay(str(payout_id))

    return split_run
