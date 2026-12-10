import hashlib
import hmac
from typing import Any

import httpx

from app.core.config import settings
from app.integrations.payments.base import (
    AccountResolutionResult,
    BankInfo,
    TransferRecipientResult,
    TransferResult,
    VirtualAccountInput,
    VirtualAccountResult,
)


class PaystackIntegrationError(RuntimeError):
    """Raised when Paystack returns an error or cannot be reached."""


class PaystackPaymentAdapter:
    """Paystack sandbox/test-mode adapter implementing PaymentProvider."""

    provider_name = "paystack"

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._client = client

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._settings.paystack_secret_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self._settings.paystack_secret_key:
            raise PaystackIntegrationError("Paystack secret key is not configured.")

        base_url = self._settings.paystack_base_url.rstrip("/")
        url = f"{base_url}{path}"

        try:
            if self._client is not None:
                resp = self._client.request(method, url, headers=self._headers(), params=params, json=json_body, timeout=20.0)
            else:
                with httpx.Client(timeout=20.0) as client:
                    resp = client.request(method, url, headers=self._headers(), params=params, json=json_body)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict) or not data.get("status"):
                msg = data.get("message", "Unknown Paystack error") if isinstance(data, dict) else "Invalid JSON response"
                raise PaystackIntegrationError(f"Paystack API error: {msg}")
            return data
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:200] if exc.response is not None else str(exc)
            raise PaystackIntegrationError(f"Paystack HTTP {exc.response.status_code}: {detail}") from exc
        except httpx.RequestError as exc:
            raise PaystackIntegrationError(f"Paystack network error: {exc}") from exc

    def provision_virtual_account(self, payload: VirtualAccountInput) -> VirtualAccountResult:
        customer_resp = self._request(
            "POST",
            "/customer",
            json_body={
                "email": payload.email,
                "first_name": payload.first_name,
                "last_name": payload.last_name,
                "phone": payload.phone_number or "",
            },
        )
        customer_data = customer_resp.get("data", {})
        customer_code = str(customer_data.get("customer_code") or "")
        if not customer_code:
            raise PaystackIntegrationError("Paystack did not return a customer_code.")

        dva_body: dict[str, Any] = {"customer": customer_code}
        if payload.preferred_bank:
            dva_body["preferred_bank"] = payload.preferred_bank
        else:
            dva_body["preferred_bank"] = "test-bank"

        dva_resp = self._request("POST", "/dedicated_account", json_body=dva_body)
        dva_data = dva_resp.get("data", {})
        bank_info = dva_data.get("bank", {}) if isinstance(dva_data.get("bank"), dict) else {}

        return VirtualAccountResult(
            provider=self.provider_name,
            provider_customer_code=customer_code,
            provider_account_id=str(dva_data.get("id") or ""),
            account_number=str(dva_data.get("account_number") or ""),
            account_name=str(dva_data.get("account_name") or f"{payload.first_name} {payload.last_name}"),
            bank_name=str(bank_info.get("name") or "Paystack Test Bank"),
            bank_slug=bank_info.get("slug"),
            currency=str(dva_data.get("currency") or "NGN"),
            raw_payload={"customer": customer_data, "dedicated_account": dva_data},
        )

    def list_banks(self, country: str = "nigeria") -> list[BankInfo]:
        resp = self._request("GET", "/bank", params={"country": country})
        items = resp.get("data", [])
        return [
            BankInfo(
                name=str(item.get("name", "")),
                code=str(item.get("code", "")),
                slug=item.get("slug"),
                country=str(item.get("country", country)),
                currency=str(item.get("currency", "NGN")),
            )
            for item in items
            if item.get("code") and item.get("name")
        ]

    def resolve_bank_account(self, account_number: str, bank_code: str) -> AccountResolutionResult:
        resp = self._request(
            "GET",
            "/bank/resolve",
            params={"account_number": account_number, "bank_code": bank_code},
        )
        data = resp.get("data", {})
        return AccountResolutionResult(
            account_number=str(data.get("account_number") or account_number),
            account_name=str(data.get("account_name") or ""),
            bank_code=bank_code,
        )

    def create_transfer_recipient(
        self,
        name: str,
        account_number: str,
        bank_code: str,
        currency: str = "NGN",
    ) -> TransferRecipientResult:
        resp = self._request(
            "POST",
            "/transferrecipient",
            json_body={
                "type": "nuban",
                "name": name,
                "account_number": account_number,
                "bank_code": bank_code,
                "currency": currency,
            },
        )
        data = resp.get("data", {})
        return TransferRecipientResult(
            recipient_code=str(data.get("recipient_code") or ""),
            raw_payload=data,
        )

    def initiate_transfer(
        self,
        amount_kobo: int,
        recipient_code: str,
        reference: str,
        reason: str,
    ) -> TransferResult:
        resp = self._request(
            "POST",
            "/transfer",
            json_body={
                "source": "balance",
                "amount": amount_kobo,
                "recipient": recipient_code,
                "reference": reference,
                "reason": reason,
            },
        )
        data = resp.get("data", {})
        raw_status = str(data.get("status") or "pending").lower()
        normalized_status = "success" if raw_status == "success" else ("failed" if raw_status in {"failed", "reversed"} else "pending")
        return TransferResult(
            transfer_code=str(data.get("transfer_code") or ""),
            reference=str(data.get("reference") or reference),
            status=normalized_status,
            raw_payload=data,
        )

    def verify_webhook_signature(self, raw_body: bytes, signature: str | None) -> bool:
        secret = self._settings.paystack_webhook_secret or self._settings.paystack_secret_key
        if not secret or not signature:
            return False
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha512).hexdigest()
        return hmac.compare_digest(expected, signature.strip().lower())
