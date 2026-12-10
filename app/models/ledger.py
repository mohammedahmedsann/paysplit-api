from datetime import UTC, datetime
import enum
from typing import Any
import uuid

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


class LedgerAccountType(str, enum.Enum):
    SYSTEM_SOURCE = "system_source"
    SALARY_COLLECTION = "salary_collection"
    WALLET = "wallet"
    EXTERNAL_PAYOUT_CLEARING = "external_payout_clearing"


class EntryType(str, enum.Enum):
    SALARY_DEPOSIT = "salary_deposit"
    WALLET_ALLOCATION = "wallet_allocation"
    WALLET_TO_SALARY = "wallet_to_salary"
    BENEFICIARY_PAYOUT_RESERVE = "beneficiary_payout_reserve"
    BENEFICIARY_PAYOUT_SETTLED = "beneficiary_payout_settled"
    BENEFICIARY_PAYOUT_REVERSAL = "beneficiary_payout_reversal"
    FEE = "fee"


class LineDirection(str, enum.Enum):
    DEBIT = "debit"
    CREDIT = "credit"


class LedgerAccount(Base):
    """Account node in the double-entry ledger (balances derived from lines)."""

    __tablename__ = "ledger_accounts"
    __table_args__ = (
        Index("ix_ledger_accounts_user_type", "user_id", "account_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    account_type: Mapped[LedgerAccountType] = mapped_column(
        Enum(LedgerAccountType, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    currency: Mapped[str] = mapped_column(String(3), default="NGN", nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    lines: Mapped[list["LedgerLine"]] = relationship(back_populates="account")


class JournalEntry(Base):
    """Immutable balanced transaction header in the double-entry ledger."""

    __tablename__ = "journal_entries"
    __table_args__ = (
        UniqueConstraint("reference", name="uq_journal_entries_reference"),
        UniqueConstraint("idempotency_key", name="uq_journal_entries_idempotency_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    reference: Mapped[str] = mapped_column(String(100), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    entry_type: Mapped[EntryType] = mapped_column(
        Enum(EntryType, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
        index=True,
    )
    currency: Mapped[str] = mapped_column(String(3), default="NGN", nullable=False)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False, index=True)

    lines: Mapped[list["LedgerLine"]] = relationship(back_populates="journal_entry", cascade="all, delete-orphan")


class LedgerLine(Base):
    """Individual debit or credit posting belonging to a JournalEntry."""

    __tablename__ = "ledger_lines"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_ledger_lines_positive_amount"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    journal_entry_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("ledger_accounts.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    direction: Mapped[LineDirection] = mapped_column(
        Enum(LineDirection, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="NGN", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    journal_entry: Mapped[JournalEntry] = relationship(back_populates="lines")
    account: Mapped[LedgerAccount] = relationship(back_populates="lines")
