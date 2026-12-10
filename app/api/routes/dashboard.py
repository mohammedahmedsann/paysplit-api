from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_verified_email
from app.models.beneficiary import Beneficiary
from app.models.ledger import EntryType, JournalEntry, LedgerAccount, LedgerLine, LineDirection
from app.models.notification import Notification
from app.models.salary import SalaryAccount
from app.models.split import SplitRule, SplitRun
from app.models.user import KycStatus, User
from app.models.wallet import Wallet
from app.services.ledger import get_account_balance
from app.services.reporting import list_user_transactions
from app.services.salary import compute_next_expected_salary_date, format_kobo

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("")
def get_dashboard(
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    salary_account = db.scalar(select(SalaryAccount).where(SalaryAccount.user_id == current_user.id))
    remaining_salary_kobo = (
        get_account_balance(db, salary_account.ledger_account_id)
        if salary_account is not None
        else 0
    )

    wallets = list(
        db.scalars(
            select(Wallet).where(Wallet.user_id == current_user.id, Wallet.is_archived.is_(False))
        )
    )
    total_wallet_kobo = sum(get_account_balance(db, w.ledger_account_id) for w in wallets)

    total_salary_received_kobo = 0
    if salary_account is not None:
        total_salary_received_kobo = int(
            db.scalar(
                select(func.coalesce(func.sum(LedgerLine.amount_minor), 0))
                .join(JournalEntry, JournalEntry.id == LedgerLine.journal_entry_id)
                .where(
                    LedgerLine.account_id == salary_account.ledger_account_id,
                    LedgerLine.direction == LineDirection.CREDIT,
                    JournalEntry.entry_type == EntryType.SALARY_DEPOSIT,
                )
            )
            or 0
        )

    total_allocated_kobo = int(
        db.scalar(
            select(func.coalesce(func.sum(SplitRun.allocated_amount_kobo), 0)).where(
                SplitRun.user_id == current_user.id
            )
        )
        or 0
    )

    beneficiaries_count = int(
        db.scalar(
            select(func.count(Beneficiary.id)).where(
                Beneficiary.user_id == current_user.id, Beneficiary.is_active.is_(True)
            )
        )
        or 0
    )
    active_rules_count = int(
        db.scalar(
            select(func.count(SplitRule.id)).where(
                SplitRule.user_id == current_user.id, SplitRule.is_active.is_(True)
            )
        )
        or 0
    )
    unread_notifications_count = int(
        db.scalar(
            select(func.count(Notification.id)).where(
                Notification.user_id == current_user.id, Notification.is_read.is_(False)
            )
        )
        or 0
    )

    setup_prompts: list[str] = []
    if not current_user.country or not current_user.phone_number:
        setup_prompts.append("complete_profile")
    if current_user.kyc_status != KycStatus.APPROVED:
        setup_prompts.append("complete_kyc")
    if salary_account is None:
        setup_prompts.append("provision_salary_account")
    if active_rules_count == 0:
        setup_prompts.append("activate_split_rules")

    recent_runs = list(
        db.scalars(
            select(SplitRun)
            .where(SplitRun.user_id == current_user.id)
            .order_by(SplitRun.created_at.desc())
            .limit(5)
        )
    )
    recent_transactions, _ = list_user_transactions(db, user_id=current_user.id, limit=10, offset=0)

    next_expected = (
        compute_next_expected_salary_date(current_user.expected_salary_day).isoformat()
        if current_user.expected_salary_day is not None
        else None
    )

    return {
        "kyc_status": current_user.kyc_status.value,
        "can_execute_financial_actions": current_user.can_execute_financial_actions,
        "salary_account": (
            {
                "id": str(salary_account.id),
                "account_number": salary_account.account_number,
                "account_name": salary_account.account_name,
                "bank_name": salary_account.bank_name,
                "currency": salary_account.currency,
            }
            if salary_account is not None
            else None
        ),
        "expected_salary_day": current_user.expected_salary_day,
        "next_expected_salary_date": next_expected,
        "balances": {
            "remaining_salary_kobo": remaining_salary_kobo,
            "remaining_salary_formatted": format_kobo(remaining_salary_kobo),
            "total_wallet_kobo": total_wallet_kobo,
            "total_wallet_formatted": format_kobo(total_wallet_kobo),
            "total_salary_received_kobo": total_salary_received_kobo,
            "total_salary_received_formatted": format_kobo(total_salary_received_kobo),
            "total_allocated_kobo": total_allocated_kobo,
            "total_allocated_formatted": format_kobo(total_allocated_kobo),
        },
        "counts": {
            "wallets": len(wallets),
            "beneficiaries": beneficiaries_count,
            "active_split_rules": active_rules_count,
            "unread_notifications": unread_notifications_count,
        },
        "setup_prompts": setup_prompts,
        "recent_split_runs": [
            {
                "id": str(r.id),
                "trigger_type": r.trigger_type.value,
                "base_amount_kobo": r.base_amount_kobo,
                "allocated_amount_kobo": r.allocated_amount_kobo,
                "unallocated_remainder_kobo": r.unallocated_remainder_kobo,
                "status": r.status.value,
                "created_at": r.created_at.isoformat(),
            }
            for r in recent_runs
        ],
        "recent_transactions": recent_transactions,
    }
