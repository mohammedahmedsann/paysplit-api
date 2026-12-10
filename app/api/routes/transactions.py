from datetime import date
from typing import Any, Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_verified_email
from app.models.ledger import EntryType
from app.models.user import User
from app.services.reporting import (
    generate_receipt_pdf,
    generate_statement_csv,
    generate_statement_pdf,
    get_user_transaction_detail,
    list_user_transactions,
)

router = APIRouter(tags=["transactions"])


@router.get("/transactions")
def list_transactions(
    entry_type: EntryType | None = None,
    search: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    items, total = list_user_transactions(
        db,
        user_id=current_user.id,
        entry_type=entry_type,
        search=search,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        offset=offset,
    )
    return {"total": total, "limit": limit, "offset": offset, "items": items}


@router.get("/transactions/{transaction_id}")
def get_transaction(
    transaction_id: uuid.UUID,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    tx = get_user_transaction_detail(db, user_id=current_user.id, transaction_id=transaction_id)
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found.")
    return tx


@router.get("/transactions/{transaction_id}/receipt")
def download_transaction_receipt(
    transaction_id: uuid.UUID,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> Response:
    tx = get_user_transaction_detail(db, user_id=current_user.id, transaction_id=transaction_id)
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found.")
    pdf_bytes = generate_receipt_pdf(tx, current_user)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="paysplit-receipt-{tx["reference"]}.pdf"'
        },
    )


@router.get("/statements")
def download_statement(
    format: Literal["csv", "pdf"] = "csv",
    entry_type: EntryType | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> Response:
    items, _ = list_user_transactions(
        db,
        user_id=current_user.id,
        entry_type=entry_type,
        start_date=start_date,
        end_date=end_date,
        limit=500,
        offset=0,
    )
    if format == "pdf":
        pdf_bytes = generate_statement_pdf(items, current_user)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="paysplit-statement.pdf"'},
        )

    csv_text = generate_statement_csv(items)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="paysplit-statement.csv"'},
    )
