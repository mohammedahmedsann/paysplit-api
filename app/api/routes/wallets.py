import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_kyc_approved, require_verified_email
from app.models.ledger import EntryType, LedgerAccount, LedgerAccountType, LineDirection
from app.models.salary import SalaryAccount
from app.models.user import User
from app.models.wallet import Wallet
from app.schemas.wallet import (
    WalletCreateRequest,
    WalletResponse,
    WalletTransferToSalaryRequest,
    WalletUpdateRequest,
)
from app.services.audit import record_audit_log
from app.services.ledger import (
    InsufficientFundsError,
    PostingInstruction,
    get_account_balance,
    post_journal_entry,
)
from app.services.salary import format_kobo

router = APIRouter(prefix="/wallets", tags=["wallets"])


def _to_wallet_response(db: Session, wallet: Wallet) -> WalletResponse:
    balance_kobo = get_account_balance(db, wallet.ledger_account_id)
    progress: float | None = None
    if wallet.target_amount_kobo and wallet.target_amount_kobo > 0:
        progress = round(min(100.0, (balance_kobo / wallet.target_amount_kobo) * 100), 2)
    return WalletResponse(
        id=wallet.id,
        name=wallet.name,
        currency=wallet.currency,
        balance_kobo=balance_kobo,
        balance_formatted=format_kobo(balance_kobo, wallet.currency),
        target_amount_kobo=wallet.target_amount_kobo,
        target_formatted=format_kobo(wallet.target_amount_kobo, wallet.currency)
        if wallet.target_amount_kobo is not None
        else None,
        progress_percent=progress,
        is_archived=wallet.is_archived,
        created_at=wallet.created_at,
    )


@router.get("", response_model=list[WalletResponse])
def list_wallets(
    include_archived: bool = False,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> list[WalletResponse]:
    stmt = select(Wallet).where(Wallet.user_id == current_user.id)
    if not include_archived:
        stmt = stmt.where(Wallet.is_archived.is_(False))
    wallets = list(db.scalars(stmt.order_by(Wallet.created_at.asc())))
    return [_to_wallet_response(db, w) for w in wallets]


@router.post("", response_model=WalletResponse, status_code=status.HTTP_201_CREATED)
def create_wallet(
    request: Request,
    payload: WalletCreateRequest,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> WalletResponse:
    ledger_account = LedgerAccount(
        user_id=current_user.id,
        account_type=LedgerAccountType.WALLET,
        currency=payload.currency.upper(),
        name=f"Wallet: {payload.name}",
    )
    db.add(ledger_account)
    db.flush()

    wallet = Wallet(
        user_id=current_user.id,
        ledger_account_id=ledger_account.id,
        name=payload.name.strip(),
        target_amount_kobo=payload.target_amount_kobo,
        currency=payload.currency.upper(),
    )
    db.add(wallet)
    db.flush()

    record_audit_log(
        db,
        action="wallet.created",
        resource_type="wallet",
        resource_id=str(wallet.id),
        actor_user_id=current_user.id,
        request=request,
        metadata={"name": wallet.name, "currency": wallet.currency},
    )
    db.commit()
    db.refresh(wallet)
    return _to_wallet_response(db, wallet)


@router.get("/{wallet_id}", response_model=WalletResponse)
def get_wallet(
    wallet_id: uuid.UUID,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> WalletResponse:
    wallet = db.scalar(select(Wallet).where(Wallet.id == wallet_id, Wallet.user_id == current_user.id))
    if wallet is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet not found.")
    return _to_wallet_response(db, wallet)


@router.patch("/{wallet_id}", response_model=WalletResponse)
def update_wallet(
    wallet_id: uuid.UUID,
    payload: WalletUpdateRequest,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> WalletResponse:
    wallet = db.scalar(select(Wallet).where(Wallet.id == wallet_id, Wallet.user_id == current_user.id))
    if wallet is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet not found.")
    if payload.name is not None:
        wallet.name = payload.name.strip()
    if payload.target_amount_kobo is not None:
        wallet.target_amount_kobo = payload.target_amount_kobo
    if payload.is_archived is not None:
        wallet.is_archived = payload.is_archived
    db.commit()
    db.refresh(wallet)
    return _to_wallet_response(db, wallet)


@router.post("/{wallet_id}/transfer-to-salary", response_model=WalletResponse)
def transfer_wallet_to_salary(
    wallet_id: uuid.UUID,
    request: Request,
    payload: WalletTransferToSalaryRequest,
    current_user: User = Depends(require_kyc_approved),
    db: Session = Depends(get_db),
) -> WalletResponse:
    wallet = db.scalar(
        select(Wallet).where(Wallet.id == wallet_id, Wallet.user_id == current_user.id, Wallet.is_archived.is_(False))
    )
    if wallet is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet not found.")

    salary_account = db.scalar(select(SalaryAccount).where(SalaryAccount.user_id == current_user.id))
    if salary_account is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provision your salary account before transferring funds back.",
        )

    try:
        post_journal_entry(
            db,
            reference=f"W2S-{uuid.uuid4().hex[:12].upper()}",
            idempotency_key=f"w2s:{wallet.id}:{uuid.uuid4().hex}",
            entry_type=EntryType.WALLET_TO_SALARY,
            currency=wallet.currency,
            description=f"Transfer from wallet '{wallet.name}' to salary account",
            postings=[
                PostingInstruction(
                    account_id=wallet.ledger_account_id,
                    direction=LineDirection.DEBIT,
                    amount_minor=payload.amount_kobo,
                ),
                PostingInstruction(
                    account_id=salary_account.ledger_account_id,
                    direction=LineDirection.CREDIT,
                    amount_minor=payload.amount_kobo,
                ),
            ],
        )
    except InsufficientFundsError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    record_audit_log(
        db,
        action="wallet.transfer_to_salary",
        resource_type="wallet",
        resource_id=str(wallet.id),
        actor_user_id=current_user.id,
        request=request,
        metadata={"amount_kobo": payload.amount_kobo},
    )
    db.commit()
    db.refresh(wallet)
    return _to_wallet_response(db, wallet)
