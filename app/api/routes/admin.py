from typing import Any
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_admin
from app.models.kyc import KycVerification
from app.models.ledger import EntryType, JournalEntry, LedgerLine, LineDirection
from app.models.salary import SalaryAccount
from app.models.split import PayoutTransfer, SplitRule, SplitRun
from app.models.user import KycStatus, User
from app.models.wallet import Wallet
from app.services.audit import record_audit_log
from app.services.ledger import get_account_balance
from app.services.notifications import create_notification
from app.services.salary import credit_salary_account, format_kobo

router = APIRouter(prefix="/admin", tags=["admin"])


class AdminPayInRequest(BaseModel):
    user_id: uuid.UUID
    amount_kobo: int = Field(..., gt=0)
    reference: str | None = Field(default=None, max_length=120)
    description: str = Field(default="Admin test salary pay-in", max_length=255)


@router.get("/overview")
def admin_overview(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    total_users = int(db.scalar(select(func.count(User.id))) or 0)
    verified_email_users = int(
        db.scalar(select(func.count(User.id)).where(User.email_verified_at.is_not(None))) or 0
    )
    kyc_approved_users = int(
        db.scalar(select(func.count(User.id)).where(User.kyc_status == KycStatus.APPROVED)) or 0
    )
    total_salary_paid_kobo = int(
        db.scalar(
            select(func.coalesce(func.sum(LedgerLine.amount_minor), 0))
            .join(JournalEntry, JournalEntry.id == LedgerLine.journal_entry_id)
            .where(
                JournalEntry.entry_type == EntryType.SALARY_DEPOSIT,
                LedgerLine.direction == LineDirection.CREDIT,
            )
        )
        or 0
    )
    total_split_runs = int(db.scalar(select(func.count(SplitRun.id))) or 0)
    total_payouts = int(db.scalar(select(func.count(PayoutTransfer.id))) or 0)

    return {
        "total_users": total_users,
        "verified_email_users": verified_email_users,
        "kyc_approved_users": kyc_approved_users,
        "total_salary_paid_kobo": total_salary_paid_kobo,
        "total_salary_paid_formatted": format_kobo(total_salary_paid_kobo),
        "total_split_runs": total_split_runs,
        "total_payouts": total_payouts,
    }


@router.get("/users")
def admin_list_users(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    total = int(db.scalar(select(func.count(User.id))) or 0)
    users = list(db.scalars(select(User).order_by(User.created_at.desc()).offset(offset).limit(limit)))
    return {
        "total": total,
        "items": [
            {
                "id": str(u.id),
                "first_name": u.first_name,
                "last_name": u.last_name,
                "email": u.email,
                "role": u.role.value,
                "is_email_verified": u.is_email_verified,
                "kyc_status": u.kyc_status.value,
                "country": u.country,
                "created_at": u.created_at.isoformat(),
            }
            for u in users
        ],
    }


@router.get("/users/{user_id}")
def admin_get_user_detail(
    user_id: uuid.UUID,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    user = db.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    salary_account = db.scalar(select(SalaryAccount).where(SalaryAccount.user_id == user.id))
    kyc_attempts = list(
        db.scalars(
            select(KycVerification)
            .where(KycVerification.user_id == user.id)
            .order_by(KycVerification.created_at.desc())
        )
    )
    wallets = list(db.scalars(select(Wallet).where(Wallet.user_id == user.id)))
    rules_count = int(db.scalar(select(func.count(SplitRule.id)).where(SplitRule.user_id == user.id)) or 0)

    return {
        "id": str(user.id),
        "first_name": user.first_name,
        "last_name": user.last_name,
        "email": user.email,
        "role": user.role.value,
        "kyc_status": user.kyc_status.value,
        "is_email_verified": user.is_email_verified,
        "salary_account": (
            {
                "id": str(salary_account.id),
                "account_number": salary_account.account_number,
                "bank_name": salary_account.bank_name,
                "balance_kobo": get_account_balance(db, salary_account.ledger_account_id),
            }
            if salary_account is not None
            else None
        ),
        "kyc_attempts": [
            {
                "id": str(k.id),
                "provider": k.provider,
                "verification_type": k.verification_type,
                "status": k.status.value,
                "liveness_passed": k.liveness_passed,
                "created_at": k.created_at.isoformat(),
            }
            for k in kyc_attempts
        ],
        "wallets_count": len(wallets),
        "split_rules_count": rules_count,
    }


@router.get("/transactions")
def admin_list_transactions(
    entry_type: EntryType | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(JournalEntry)
    count_stmt = select(func.count(JournalEntry.id))
    if entry_type is not None:
        stmt = stmt.where(JournalEntry.entry_type == entry_type)
        count_stmt = count_stmt.where(JournalEntry.entry_type == entry_type)

    total = int(db.scalar(count_stmt) or 0)
    entries = list(
        db.scalars(stmt.order_by(JournalEntry.created_at.desc()).offset(offset).limit(limit))
    )
    items = []
    for e in entries:
        lines = list(db.scalars(select(LedgerLine).where(LedgerLine.journal_entry_id == e.id)))
        amount_kobo = sum(l.amount_minor for l in lines if l.direction == LineDirection.CREDIT)
        items.append(
            {
                "id": str(e.id),
                "reference": e.reference,
                "entry_type": e.entry_type.value,
                "amount_kobo": amount_kobo,
                "amount_formatted": format_kobo(amount_kobo, e.currency),
                "currency": e.currency,
                "description": e.description,
                "metadata": e.metadata_json,
                "created_at": e.created_at.isoformat(),
            }
        )
    return {"total": total, "items": items}


@router.post("/pay-ins", status_code=status.HTTP_201_CREATED)
def admin_trigger_test_payin(
    request: Request,
    payload: AdminPayInRequest,
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    target_user = db.scalar(select(User).where(User.id == payload.user_id))
    if target_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target user not found.")
    if target_user.kyc_status != KycStatus.APPROVED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Admin test pay-ins are restricted to KYC-approved users.",
        )

    salary_account = db.scalar(select(SalaryAccount).where(SalaryAccount.user_id == target_user.id))
    if salary_account is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Target user has not provisioned a salary collection account.",
        )

    ref = payload.reference or f"ADM-SAL-{uuid.uuid4().hex[:12].upper()}"
    entry = credit_salary_account(
        db,
        salary_account=salary_account,
        amount_kobo=payload.amount_kobo,
        reference=ref,
        idempotency_key=f"admin:payin:{ref}",
        description=payload.description,
        metadata={"is_admin_test": True, "triggered_by_admin_id": str(admin_user.id)},
    )
    create_notification(
        db,
        user_id=target_user.id,
        category="salary",
        title="Salary Deposit Confirmed",
        body=f"Your salary account received {format_kobo(payload.amount_kobo)} (Ref: {ref}).",
        metadata={"reference": ref, "is_admin_test": True},
    )
    record_audit_log(
        db,
        action="admin.payin.simulated",
        resource_type="salary_account",
        resource_id=str(salary_account.id),
        actor_user_id=admin_user.id,
        request=request,
        metadata={
            "target_user_id": str(target_user.id),
            "amount_kobo": payload.amount_kobo,
            "reference": ref,
        },
    )
    db.commit()

    return {
        "journal_entry_id": str(entry.id),
        "reference": ref,
        "user_id": str(target_user.id),
        "amount_kobo": payload.amount_kobo,
        "amount_formatted": format_kobo(payload.amount_kobo),
        "is_admin_test": True,
    }


@router.get("/pay-ins")
def admin_list_payins(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    entries = list(
        db.scalars(
            select(JournalEntry)
            .where(JournalEntry.entry_type == EntryType.SALARY_DEPOSIT)
            .order_by(JournalEntry.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
    )
    items = []
    for e in entries:
        lines = list(db.scalars(select(LedgerLine).where(LedgerLine.journal_entry_id == e.id)))
        amount_kobo = sum(l.amount_minor for l in lines if l.direction == LineDirection.CREDIT)
        meta = e.metadata_json or {}
        items.append(
            {
                "id": str(e.id),
                "reference": e.reference,
                "amount_kobo": amount_kobo,
                "amount_formatted": format_kobo(amount_kobo, e.currency),
                "is_admin_test": bool(meta.get("is_admin_test", False)),
                "description": e.description,
                "created_at": e.created_at.isoformat(),
            }
        )
    return {"items": items}
