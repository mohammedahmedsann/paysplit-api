from app.integrations.kyc.base import VerificationProvider
from app.integrations.kyc.dojah import DojahVerificationAdapter


class UnsupportedKycCountryError(ValueError):
    """Raised when no KYC provider is registered for the user's country."""


def get_verification_provider(country: str | None) -> VerificationProvider:
    """Select the region-appropriate VerificationProvider adapter."""
    normalized = (country or "").strip().upper()
    if normalized == "NG":
        return DojahVerificationAdapter()
    raise UnsupportedKycCountryError(f"No KYC verification provider configured for country '{normalized or 'UNKNOWN'}'.")
