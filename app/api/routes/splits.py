import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_kyc_approved, require_verified_email
from app.models.beneficiary import Beneficiary
from app.models.salary import SalaryAccount
from app.models.split import (
    DestinationType,
    RuleType,
    SplitExecutionItem,
    SplitRule,
    SplitRun,
    SplitRunTrigger,
)
from app.models.user import KycStatus, User
from app.models.wallet import Wallet
from app.schemas.split import (
    SplitExecutionItemResponse,
    SplitRuleCreateRequest,
    SplitRuleResponse,
    SplitRuleUpdateRequest,
    SplitRunResponse,
)
from app.services.audit import record_audit_log
from app.services.ledger import get_account_balance
from app.services.split_engine import execute_split_run

router = APIRouter(prefix="/splits", tags=["splits"])


def _to_rule_response(rule: SplitRule) -> SplitRuleResponse:
    return SplitRuleResponse(
        id=rule.id,
        destination_type=rule.destination_type,
        wallet_id=rule.wallet_id,
        beneficiary_id=rule.beneficiary_id,
        rule_type=rule.rule_type,
        percentage_bps=rule.percentage_bps,
        fixed_amount_kobo=rule.fixed_amount_kobo,
        priority=rule.priority,
        is_active=rule.is_active,
        created_at=rule.created_at,
    )


def _to_run_response(db: Session, run: SplitRun) -> SplitRunResponse:
    items = list(
        db.scalars(
            select(SplitExecutionItem)
            .where(SplitExecutionItem.split_run_id == run.id)
            .order_by(SplitExecutionItem.priority_snapshot.asc(), SplitExecutionItem.created_at.asc())
        )
    )
    return SplitRunResponse(
        id=run.id,
        trigger_type=run.trigger_type,
        source_reference=run.source_reference,
        base_amount_kobo=run.base_amount_kobo,
        allocated_amount_kobo=run.allocated_amount_kobo,
        unallocated_remainder_kobo=run.unallocated_remainder_kobo,
        status=run.status,
        created_at=run.created_at,
        completed_at=run.completed_at,
        items=[
            SplitExecutionItemResponse(
                id=i.id,
                split_rule_id=i.split_rule_id,
                destination_type=i.destination_type,
                wallet_id=i.wallet_id,
                beneficiary_id=i.beneficiary_id,
                priority_snapshot=i.priority_snapshot,
                rule_type_snapshot=i.rule_type_snapshot,
                requested_amount_kobo=i.requested_amount_kobo,
                executed_amount_kobo=i.executed_amount_kobo,
                status=i.status,
                failure_reason=i.failure_reason,
            )
            for i in items
        ],
    )


@router.get("/rules", response_model=list[SplitRuleResponse])
def list_split_rules(
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> list[SplitRuleResponse]:
    rules = list(
        db.scalars(
            select(SplitRule)
            .where(SplitRule.user_id == current_user.id)
            .order_by(SplitRule.priority.asc(), SplitRule.created_at.asc())
        )
    )
    return [_to_rule_response(r) for r in rules]


@router.post("/rules", response_model=SplitRuleResponse, status_code=status.HTTP_201_CREATED)
def create_split_rule(
    request: Request,
    payload: SplitRuleCreateRequest,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> SplitRuleResponse:
    if payload.is_active and current_user.kyc_status != KycStatus.APPROVED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="KYC approval is required to activate split rules. Save as draft (is_active=false) until KYC is approved.",
        )

    if payload.destination_type == DestinationType.WALLET:
        wallet = db.scalar(
            select(Wallet).where(
                Wallet.id == payload.wallet_id,
                Wallet.user_id == current_user.id,
                Wallet.is_archived.is_(False),
            )
        )
        if wallet is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target wallet not found.")
        existing_rule = db.scalar(select(SplitRule).where(SplitRule.wallet_id == wallet.id))
        if existing_rule is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Only one split rule is allowed per wallet.",
            )
    else:
        beneficiary = db.scalar(
            select(Beneficiary).where(
                Beneficiary.id == payload.beneficiary_id,
                Beneficiary.user_id == current_user.id,
                Beneficiary.is_active.is_(True),
            )
        )
        if beneficiary is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target beneficiary not found.")
        existing_rule = db.scalar(select(SplitRule).where(SplitRule.beneficiary_id == beneficiary.id))
        if existing_rule is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Only one split rule is allowed per beneficiary.",
            )

    rule = SplitRule(
        user_id=current_user.id,
        destination_type=payload.destination_type,
        wallet_id=payload.wallet_id,
        beneficiary_id=payload.beneficiary_id,
        rule_type=payload.rule_type,
        percentage_bps=payload.percentage_bps,
        fixed_amount_kobo=payload.fixed_amount_kobo,
        priority=payload.priority,
        is_active=payload.is_active,
    )
    db.add(rule)
    db.flush()

    record_audit_log(
        db,
        action="split_rule.created",
        resource_type="split_rule",
        resource_id=str(rule.id),
        actor_user_id=current_user.id,
        request=request,
        metadata={"priority": rule.priority, "is_active": rule.is_active},
    )
    db.commit()
    db.refresh(rule)
    return _to_rule_response(rule)


@router.patch("/rules/{rule_id}", response_model=SplitRuleResponse)
def update_split_rule(
    rule_id: uuid.UUID,
    payload: SplitRuleUpdateRequest,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> SplitRuleResponse:
    rule = db.scalar(select(SplitRule).where(SplitRule.id == rule_id, SplitRule.user_id == current_user.id))
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Split rule not found.")

    if payload.is_active is True and current_user.kyc_status != KycStatus.APPROVED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="KYC approval is required before activating split rules.",
        )

    if payload.rule_type is not None:
        rule.rule_type = payload.rule_type
    if payload.percentage_bps is not None:
        rule.percentage_bps = payload.percentage_bps
        rule.fixed_amount_kobo = None
    if payload.fixed_amount_kobo is not None:
        rule.fixed_amount_kobo = payload.fixed_amount_kobo
        rule.percentage_bps = None
    if payload.priority is not None:
        rule.priority = payload.priority
    if payload.is_active is not None:
        rule.is_active = payload.is_active

    if rule.rule_type == RuleType.PERCENTAGE and rule.percentage_bps is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="percentage_bps is required.")
    if rule.rule_type == RuleType.FIXED and rule.fixed_amount_kobo is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="fixed_amount_kobo is required.")

    db.commit()
    db.refresh(rule)
    return _to_rule_response(rule)


@router.delete("/rules/{rule_id}", status_code=status.HTTP_200_OK)
def delete_split_rule(
    rule_id: uuid.UUID,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    rule = db.scalar(select(SplitRule).where(SplitRule.id == rule_id, SplitRule.user_id == current_user.id))
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Split rule not found.")
    db.delete(rule)
    db.commit()
    return {"status": "deleted"}


@router.post("/run-now", response_model=SplitRunResponse)
def run_splits_now(
    current_user: User = Depends(require_kyc_approved),
    db: Session = Depends(get_db),
) -> SplitRunResponse:
    salary_account = db.scalar(select(SalaryAccount).where(SalaryAccount.user_id == current_user.id))
    if salary_account is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provision your salary account before running splits.",
        )

    available_kobo = get_account_balance(db, salary_account.ledger_account_id)
    if available_kobo <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No unallocated funds available in your salary collection account.",
        )

    split_run = execute_split_run(
        db,
        user=current_user,
        salary_account=salary_account,
        trigger_type=SplitRunTrigger.MANUAL_RUN_NOW,
        base_amount_kobo=available_kobo,
        idempotency_key=f"split:manual:{uuid.uuid4().hex}",
        source_reference=f"MANUAL-{uuid.uuid4().hex[:10].upper()}",
        dispatch_payouts=True,
    )
    return _to_run_response(db, split_run)


@router.get("/runs", response_model=list[SplitRunResponse])
def list_split_runs(
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> list[SplitRunResponse]:
    runs = list(
        db.scalars(
            select(SplitRun)
            .where(SplitRun.user_id == current_user.id)
            .order_by(SplitRun.created_at.desc())
            .limit(50)
        )
    )
    return [_to_run_response(db, run) for run in runs]
