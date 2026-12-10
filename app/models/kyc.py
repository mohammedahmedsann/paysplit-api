from datetime import UTC, datetime
import uuid

from sqlalchemy import Boolean, DateTime, Enum, Float, ForeignKey, JSON, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.user import KycStatus


def _utcnow() -> datetime:
    return datetime.now(UTC)


class KycVerification(Base):
    """Stores a user's KYC verification attempt and normalized provider result."""

    __tablename__ = "kyc_verifications"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    verification_type: Mapped[str] = mapped_column(String(32), nullable=False)
    identifier_last4: Mapped[str] = mapped_column(String(4), nullable=False)
    identifier_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    provider_reference: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    status: Mapped[KycStatus] = mapped_column(
        Enum(KycStatus, values_callable=lambda e: [m.value for m in e]),
        default=KycStatus.IN_PROGRESS,
        nullable=False,
    )
    liveness_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    liveness_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider_payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        onupdate=_utcnow,
        nullable=False,
    )
