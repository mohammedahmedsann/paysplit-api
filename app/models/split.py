from datetime import UTC, datetime
import enum
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


class DestinationType(str, enum.Enum):
    WALLET = "wallet"
    BENEFICIARY = "beneficiary"


class RuleType(str, enum.Enum):
    PERCENTAGE = "percentage"
    FIXED = "fixed"


class SplitRunTrigger(str, enum.Enum):
    AUTOMATIC_PAYIN = "automatic_payin"
    MANUAL_RUN_NOW = "manual_run_now"


class SplitRunStatus(str, enum.Enum):
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class SplitExecutionStatus(str, enum.Enum):
    COMPLETED = "completed"
    PENDING_PAYOUT = "pending_payout"
    SKIPPED_INSUFFICIENT_FUNDS = "skipped_insufficient_funds"
    FAILED = "failed"
    REVERSED = "reversed"


class PayoutStatus(str, enum.Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    SUCCESS = "success"
    FAILED = "failed"
    REVERSED = "reversed"


class SplitRule(Base):
    """User-defined salary allocation rule (at most 1 rule per wallet or beneficiary)."""

    __tablename__ = "split_rules"
    __table_args__ = (
        CheckConstraint("priority >= 1 AND priority <= 10", name="ck_split_rules_priority_range"),
        CheckConstraint(
            "(destination_type = 'wallet' AND wallet_id IS NOT NULL AND beneficiary_id IS NULL) OR "
            "(destination_type = 'beneficiary' AND beneficiary_id IS NOT NULL AND wallet_id IS NULL)",
            name="ck_split_rules_single_destination",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    destination_type: Mapped[DestinationType] = mapped_column(
        Enum(DestinationType, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("wallets.id", ondelete="CASCADE"),
        unique=True,
        nullable=True,
    )
    beneficiary_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("beneficiaries.id", ondelete="CASCADE"),
        unique=True,
        nullable=True,
    )
    rule_type: Mapped[RuleType] = mapped_column(
        Enum(RuleType, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    percentage_bps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fixed_amount_kobo: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        onupdate=_utcnow,
        nullable=False,
    )


class SplitRun(Base):
    """Single execution run of a user's active split rules."""

    __tablename__ = "split_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    salary_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("salary_accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trigger_type: Mapped[SplitRunTrigger] = mapped_column(
        Enum(SplitRunTrigger, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    source_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), unique=True, nullable=False)
    base_amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    allocated_amount_kobo: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    unallocated_remainder_kobo: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    status: Mapped[SplitRunStatus] = mapped_column(
        Enum(SplitRunStatus, values_callable=lambda e: [m.value for m in e]),
        default=SplitRunStatus.COMPLETED,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SplitExecutionItem(Base):
    """Per-rule outcome within a SplitRun."""

    __tablename__ = "split_execution_items"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    split_run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("split_runs.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    split_rule_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("split_rules.id", ondelete="RESTRICT"),
        nullable=False,
    )
    destination_type: Mapped[DestinationType] = mapped_column(
        Enum(DestinationType, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("wallets.id", ondelete="SET NULL"),
        nullable=True,
    )
    beneficiary_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("beneficiaries.id", ondelete="SET NULL"),
        nullable=True,
    )
    priority_snapshot: Mapped[int] = mapped_column(Integer, nullable=False)
    rule_type_snapshot: Mapped[RuleType] = mapped_column(
        Enum(RuleType, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    requested_amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    executed_amount_kobo: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    status: Mapped[SplitExecutionStatus] = mapped_column(
        Enum(SplitExecutionStatus, values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    failure_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("journal_entries.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class PayoutTransfer(Base):
    """Outbound bank transfer record for a beneficiary split execution item."""

    __tablename__ = "payout_transfers"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    split_execution_item_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("split_execution_items.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    beneficiary_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("beneficiaries.id", ondelete="RESTRICT"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(50), default="paystack", nullable=False)
    provider_recipient_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_transfer_code: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    reference: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="NGN", nullable=False)
    status: Mapped[PayoutStatus] = mapped_column(
        Enum(PayoutStatus, values_callable=lambda e: [m.value for m in e]),
        default=PayoutStatus.PENDING,
        nullable=False,
    )
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reserve_journal_entry_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("journal_entries.id", ondelete="RESTRICT"),
        nullable=False,
    )
    settlement_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("journal_entries.id", ondelete="SET NULL"),
        nullable=True,
    )
    reversal_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("journal_entries.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        onupdate=_utcnow,
        nullable=False,
    )
