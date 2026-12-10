from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(slots=True)
class VirtualAccountInput:
    user_id: str
    email: str
    first_name: str
    last_name: str
    phone_number: str | None = None
    preferred_bank: str | None = None


@dataclass(slots=True)
class VirtualAccountResult:
    provider: str
    provider_customer_code: str
    provider_account_id: str
    account_number: str
    account_name: str
    bank_name: str
    bank_slug: str | None
    currency: str
    raw_payload: dict[str, Any]


@dataclass(slots=True)
class BankInfo:
    name: str
    code: str
    slug: str | None
    country: str
    currency: str


@dataclass(slots=True)
class AccountResolutionResult:
    account_number: str
    account_name: str
    bank_code: str


@dataclass(slots=True)
class TransferRecipientResult:
    recipient_code: str
    raw_payload: dict[str, Any]


@dataclass(slots=True)
class TransferResult:
    transfer_code: str
    reference: str
    status: str  # "pending" | "success" | "failed"
    raw_payload: dict[str, Any]


class PaymentProvider(Protocol):
    """Port for payment rails (virtual accounts, bank lookup, payouts, webhooks)."""

    provider_name: str

    def provision_virtual_account(self, payload: VirtualAccountInput) -> VirtualAccountResult:
        """Create or fetch a dedicated virtual salary collection account."""
        ...

    def list_banks(self, country: str = "nigeria") -> list[BankInfo]:
        """List supported payout banks."""
        ...

    def resolve_bank_account(self, account_number: str, bank_code: str) -> AccountResolutionResult:
        """Resolve and verify a beneficiary bank account name."""
        ...

    def create_transfer_recipient(
        self,
        name: str,
        account_number: str,
        bank_code: str,
        currency: str = "NGN",
    ) -> TransferRecipientResult:
        """Register a transfer recipient with the payment provider."""
        ...

    def initiate_transfer(
        self,
        amount_kobo: int,
        recipient_code: str,
        reference: str,
        reason: str,
    ) -> TransferResult:
        """Initiate an outbound transfer in minor units (kobo)."""
        ...

    def verify_webhook_signature(self, raw_body: bytes, signature: str | None) -> bool:
        """Verify incoming payment webhook signature."""
        ...
