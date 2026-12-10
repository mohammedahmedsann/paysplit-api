from dataclasses import dataclass
from typing import Any, Protocol

from app.models.user import KycStatus


@dataclass(slots=True)
class KycVerificationInput:
    user_id: str
    country: str
    first_name: str
    last_name: str
    verification_type: str  # e.g. "NIN" or "BVN"
    identifier: str
    selfie_image_base64: str | None = None
    phone_number: str | None = None
    date_of_birth: str | None = None


@dataclass(slots=True)
class KycVerificationResult:
    provider: str
    provider_reference: str
    status: KycStatus
    liveness_passed: bool
    liveness_score: float | None
    failure_reason: str | None
    raw_payload: dict[str, Any]


@dataclass(slots=True)
class KycWebhookUpdate:
    event_id: str
    provider_reference: str
    status: KycStatus
    failure_reason: str | None


class VerificationProvider(Protocol):
    """Port for region-specific KYC + liveness verification providers."""

    provider_name: str

    def verify_identity(self, payload: KycVerificationInput) -> KycVerificationResult:
        """Execute identity + liveness check and return normalized KYC status."""
        ...

    def verify_webhook_signature(self, raw_body: bytes, signature: str | None) -> bool:
        """Verify incoming webhook authenticity."""
        ...

    def parse_webhook_event(self, payload: dict[str, Any]) -> KycWebhookUpdate:
        """Normalize provider webhook payload into a KYC status update."""
        ...
