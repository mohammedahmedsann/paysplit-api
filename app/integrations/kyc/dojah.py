import hashlib
import hmac
from typing import Any
import uuid

import httpx

from app.core.config import settings
from app.integrations.kyc.base import (
    KycVerificationInput,
    KycVerificationResult,
    KycWebhookUpdate,
)
from app.models.user import KycStatus


class DojahIntegrationError(RuntimeError):
    """Raised when Dojah returns an unexpected error or cannot be reached."""


def _normalize_name(value: str | None) -> str:
    return (value or "").strip().lower()


class DojahVerificationAdapter:
    """Dojah sandbox adapter for Nigerian NIN/BVN + selfie liveness verification."""

    provider_name = "dojah"

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._client = client

    def _headers(self) -> dict[str, str]:
        return {
            "AppId": self._settings.dojah_app_id,
            "Authorization": self._settings.dojah_secret_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self._settings.dojah_app_id or not self._settings.dojah_secret_key:
            raise DojahIntegrationError("Dojah credentials are not configured.")

        base_url = self._settings.dojah_base_url.rstrip("/")
        url = f"{base_url}{path}"

        try:
            if self._client is not None:
                resp = self._client.request(method, url, headers=self._headers(), params=params, json=json_body, timeout=20.0)
            else:
                with httpx.Client(timeout=20.0) as client:
                    resp = client.request(method, url, headers=self._headers(), params=params, json=json_body)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                raise DojahIntegrationError("Unexpected response format from Dojah.")
            return data
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:200] if exc.response is not None else str(exc)
            raise DojahIntegrationError(f"Dojah request failed ({exc.response.status_code}): {detail}") from exc
        except httpx.RequestError as exc:
            raise DojahIntegrationError(f"Dojah network error: {exc}") from exc

    def _check_liveness(self, selfie_image_base64: str) -> tuple[bool, float | None, dict[str, Any]]:
        data = self._request(
            "POST",
            "/api/v1/ml/liveness/",
            json_body={"image": selfie_image_base64},
        )
        entity = data.get("entity", data)
        liveness_block = entity.get("liveness", entity) if isinstance(entity, dict) else {}
        probability = liveness_block.get("liveness_probability") or liveness_block.get("confidence") or liveness_block.get("score")
        score = float(probability) if probability is not None else None
        is_live_flag = liveness_block.get("liveness_check")
        if is_live_flag is None:
            is_live_flag = liveness_block.get("is_live")
        if is_live_flag is None and score is not None:
            is_live_flag = score >= 0.5
        return bool(is_live_flag), score, data

    def verify_identity(self, payload: KycVerificationInput) -> KycVerificationResult:
        vtype = payload.verification_type.upper()
        if vtype == "NIN":
            lookup_data = self._request("GET", "/api/v1/kyc/nin", params={"nin": payload.identifier})
        elif vtype == "BVN":
            lookup_data = self._request("GET", "/api/v1/kyc/bvn/full", params={"bvn": payload.identifier})
        else:
            raise ValueError(f"Unsupported Nigerian verification_type: {payload.verification_type}")

        entity = lookup_data.get("entity", {})
        if not isinstance(entity, dict) or not entity:
            return KycVerificationResult(
                provider=self.provider_name,
                provider_reference=str(uuid.uuid4()),
                status=KycStatus.REJECTED,
                liveness_passed=False,
                liveness_score=None,
                failure_reason="Identity record not found at verification provider.",
                raw_payload={"lookup": lookup_data},
            )

        provider_first = _normalize_name(entity.get("first_name") or entity.get("firstname"))
        provider_last = _normalize_name(entity.get("last_name") or entity.get("surname") or entity.get("lastname"))
        name_matches = (
            provider_first == _normalize_name(payload.first_name)
            and provider_last == _normalize_name(payload.last_name)
        )

        liveness_passed = False
        liveness_score: float | None = None
        liveness_data: dict[str, Any] = {}
        if payload.selfie_image_base64:
            liveness_passed, liveness_score, liveness_data = self._check_liveness(payload.selfie_image_base64)
        else:
            return KycVerificationResult(
                provider=self.provider_name,
                provider_reference=str(entity.get("reference_id") or uuid.uuid4()),
                status=KycStatus.ACTION_REQUIRED,
                liveness_passed=False,
                liveness_score=None,
                failure_reason="Selfie liveness check is required to complete verification.",
                raw_payload={"lookup": lookup_data},
            )

        provider_ref = str(entity.get("reference_id") or lookup_data.get("reference_id") or uuid.uuid4())
        if not name_matches:
            return KycVerificationResult(
                provider=self.provider_name,
                provider_reference=provider_ref,
                status=KycStatus.REJECTED,
                liveness_passed=liveness_passed,
                liveness_score=liveness_score,
                failure_reason="Profile name does not match government identity record.",
                raw_payload={"lookup": lookup_data, "liveness": liveness_data},
            )

        if not liveness_passed:
            return KycVerificationResult(
                provider=self.provider_name,
                provider_reference=provider_ref,
                status=KycStatus.ACTION_REQUIRED,
                liveness_passed=False,
                liveness_score=liveness_score,
                failure_reason="Liveness check failed. Please retake a clear live selfie.",
                raw_payload={"lookup": lookup_data, "liveness": liveness_data},
            )

        return KycVerificationResult(
            provider=self.provider_name,
            provider_reference=provider_ref,
            status=KycStatus.APPROVED,
            liveness_passed=True,
            liveness_score=liveness_score,
            failure_reason=None,
            raw_payload={"lookup": lookup_data, "liveness": liveness_data},
        )

    def verify_webhook_signature(self, raw_body: bytes, signature: str | None) -> bool:
        secret = self._settings.dojah_webhook_secret or self._settings.dojah_secret_key
        if not secret or not signature:
            return False
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature.strip().lower())

    def parse_webhook_event(self, payload: dict[str, Any]) -> KycWebhookUpdate:
        event_id = str(payload.get("event_id") or payload.get("reference_id") or hashlib.sha256(str(payload).encode()).hexdigest()[:32])
        provider_ref = str(payload.get("reference_id") or payload.get("verification_id") or "")
        raw_status = str(payload.get("verification_status") or payload.get("status") or "").strip().lower()

        status_map = {
            "approved": KycStatus.APPROVED,
            "completed": KycStatus.APPROVED,
            "verified": KycStatus.APPROVED,
            "pending": KycStatus.PENDING_REVIEW,
            "pending_review": KycStatus.PENDING_REVIEW,
            "action_required": KycStatus.ACTION_REQUIRED,
            "rejected": KycStatus.REJECTED,
            "failed": KycStatus.REJECTED,
        }
        status = status_map.get(raw_status, KycStatus.PENDING_REVIEW)
        failure_reason = payload.get("reason") or payload.get("failure_reason")
        return KycWebhookUpdate(
            event_id=event_id,
            provider_reference=provider_ref,
            status=status,
            failure_reason=str(failure_reason) if failure_reason else None,
        )
