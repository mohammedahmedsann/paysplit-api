import csv
from datetime import UTC, date, datetime, time
import io
from typing import Any
import uuid

from fpdf import FPDF
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.ledger import EntryType, JournalEntry, LedgerAccount, LedgerLine, LineDirection
from app.models.user import User
from app.services.salary import format_kobo


def _user_account_ids(db: Session, user_id: uuid.UUID) -> dict[uuid.UUID, LedgerAccount]:
    accounts = list(db.scalars(select(LedgerAccount).where(LedgerAccount.user_id == user_id)))
    return {a.id: a for a in accounts}


def list_user_transactions(
    db: Session,
    *,
    user_id: uuid.UUID,
    entry_type: EntryType | None = None,
    search: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """Return paginated user-scoped journal entries derived from double-entry ledger lines."""
    user_accounts = _user_account_ids(db, user_id)
    if not user_accounts:
        return [], 0

    user_entry_ids_subq = (
        select(LedgerLine.journal_entry_id)
        .where(LedgerLine.account_id.in_(list(user_accounts.keys())))
        .distinct()
    )

    stmt = select(JournalEntry).where(JournalEntry.id.in_(user_entry_ids_subq))
    count_stmt = select(func.count(JournalEntry.id)).where(JournalEntry.id.in_(user_entry_ids_subq))

    if entry_type is not None:
        stmt = stmt.where(JournalEntry.entry_type == entry_type)
        count_stmt = count_stmt.where(JournalEntry.entry_type == entry_type)
    if search:
        pattern = f"%{search.strip()}%"
        cond = JournalEntry.reference.ilike(pattern) | JournalEntry.description.ilike(pattern)
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if start_date is not None:
        start_dt = datetime.combine(start_date, time.min, tzinfo=UTC)
        stmt = stmt.where(JournalEntry.created_at >= start_dt)
        count_stmt = count_stmt.where(JournalEntry.created_at >= start_dt)
    if end_date is not None:
        end_dt = datetime.combine(end_date, time.max, tzinfo=UTC)
        stmt = stmt.where(JournalEntry.created_at <= end_dt)
        count_stmt = count_stmt.where(JournalEntry.created_at <= end_dt)

    total = int(db.scalar(count_stmt) or 0)
    entries = list(
        db.scalars(
            stmt.order_by(JournalEntry.created_at.desc()).offset(offset).limit(limit)
        )
    )

    results: list[dict[str, Any]] = []
    for entry in entries:
        lines = list(
            db.scalars(select(LedgerLine).where(LedgerLine.journal_entry_id == entry.id))
        )
        # Amount is the sum of credit lines (equal to sum of debit lines in a balanced entry)
        amount_kobo = sum(l.amount_minor for l in lines if l.direction == LineDirection.CREDIT)
        results.append(
            {
                "id": entry.id,
                "reference": entry.reference,
                "entry_type": entry.entry_type.value,
                "currency": entry.currency,
                "amount_kobo": amount_kobo,
                "amount_formatted": format_kobo(amount_kobo, entry.currency),
                "description": entry.description,
                "metadata": entry.metadata_json,
                "created_at": entry.created_at,
                "lines": [
                    {
                        "account_id": str(l.account_id),
                        "direction": l.direction.value,
                        "amount_minor": l.amount_minor,
                    }
                    for l in lines
                ],
            }
        )
    return results, total


def get_user_transaction_detail(
    db: Session,
    *,
    user_id: uuid.UUID,
    transaction_id: uuid.UUID,
) -> dict[str, Any] | None:
    user_accounts = _user_account_ids(db, user_id)
    if not user_accounts:
        return None

    entry = db.scalar(select(JournalEntry).where(JournalEntry.id == transaction_id))
    if entry is None:
        return None

    lines = list(db.scalars(select(LedgerLine).where(LedgerLine.journal_entry_id == entry.id)))
    if not any(l.account_id in user_accounts for l in lines):
        return None

    amount_kobo = sum(l.amount_minor for l in lines if l.direction == LineDirection.CREDIT)
    return {
        "id": entry.id,
        "reference": entry.reference,
        "entry_type": entry.entry_type.value,
        "currency": entry.currency,
        "amount_kobo": amount_kobo,
        "amount_formatted": format_kobo(amount_kobo, entry.currency),
        "description": entry.description,
        "metadata": entry.metadata_json,
        "created_at": entry.created_at,
        "lines": [
            {
                "account_id": str(l.account_id),
                "direction": l.direction.value,
                "amount_minor": l.amount_minor,
            }
            for l in lines
        ],
    }


def _safe_ascii(text: str) -> str:
    return text.encode("latin-1", "replace").decode("latin-1")


def generate_receipt_pdf(tx: dict[str, Any], user: User) -> bytes:
    """Render a single transaction receipt as a PDF via fpdf2."""
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(0, 12, "PaySplit Transaction Receipt", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", "", 11)
    pdf.cell(0, 8, _safe_ascii(f"Account Holder: {user.first_name} {user.last_name} ({user.email})"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    rows = [
        ("Reference", str(tx["reference"])),
        ("Type", str(tx["entry_type"]).replace("_", " ").title()),
        ("Amount", str(tx["amount_formatted"])),
        ("Currency", str(tx["currency"])),
        ("Date (UTC)", tx["created_at"].strftime("%Y-%m-%d %H:%M:%S UTC")),
        ("Description", str(tx["description"])),
    ]
    for label, val in rows:
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(45, 9, _safe_ascii(f"{label}:"), border=1)
        pdf.set_font("Helvetica", "", 11)
        pdf.cell(0, 9, _safe_ascii(val), border=1, new_x="LMARGIN", new_y="NEXT")

    return bytes(pdf.output())


def generate_statement_csv(transactions: list[dict[str, Any]]) -> str:
    """Render a list of transactions as CSV text."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Reference", "Date (UTC)", "Type", "Amount", "Currency", "Description"])
    for tx in transactions:
        writer.writerow(
            [
                tx["reference"],
                tx["created_at"].strftime("%Y-%m-%d %H:%M:%S"),
                tx["entry_type"],
                f"{tx['amount_kobo'] / 100:.2f}",
                tx["currency"],
                tx["description"],
            ]
        )
    return buf.getvalue()


def generate_statement_pdf(transactions: list[dict[str, Any]], user: User) -> bytes:
    """Render a multi-row account statement as a PDF via fpdf2."""
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "PaySplit Account Statement", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 7, _safe_ascii(f"Customer: {user.first_name} {user.last_name} ({user.email})"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    pdf.set_font("Helvetica", "B", 9)
    pdf.cell(42, 8, "Reference", border=1)
    pdf.cell(35, 8, "Date (UTC)", border=1)
    pdf.cell(42, 8, "Type", border=1)
    pdf.cell(32, 8, "Amount", border=1)
    pdf.cell(0, 8, "Description", border=1, new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", "", 8)
    for tx in transactions:
        pdf.cell(42, 7, _safe_ascii(str(tx["reference"])[:22]), border=1)
        pdf.cell(35, 7, tx["created_at"].strftime("%Y-%m-%d %H:%M"), border=1)
        pdf.cell(42, 7, _safe_ascii(str(tx["entry_type"])[:22]), border=1)
        pdf.cell(32, 7, _safe_ascii(str(tx["amount_formatted"])), border=1)
        pdf.cell(0, 7, _safe_ascii(str(tx["description"])[:28]), border=1, new_x="LMARGIN", new_y="NEXT")

    return bytes(pdf.output())
