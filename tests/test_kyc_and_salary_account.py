from datetime import date
import hashlib
import hmac
import json

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.kyc import get_kyc_provider
from app.api.routes.salary_account import get_payment_provider
from app.core.config import settings
from app.integrations.kyc.dojah import DojahVerificationAdapter
from app.integrations.payments.paystack import PaystackPaymentAdapter
from app.main import app as fastapi_app
from app.models.user import KycStatus, OneTimeToken, TokenPurpose, User
from app.services.salary import compute_next_expected_salary_date


def _register_verify_and_onboard(
    client: TestClient,
    db_session: Session,
    *,
    email: str,
    first_name: str = "Ada",
    last_name: str = "Okafor",
) -> str:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": first_name,
            "last_name": last_name,
            "email": email,
            "password": "StrongPassword!2026",
            "confirm_password": "StrongPassword!2026",
        },
    )
    assert reg.status_code == 201

    user = db_session.scalar(select(User).where(User.email == email))
    assert user is not None

    # Create a known verification token or extract via login/onboarding after verifying directly
    user.email_verified_at = user.created_at
    db_session.commit()

    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword!2026"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]

    onboard = client.patch(
        "/api/v1/users/me/profile",
        headers={"Authorization": f"Bearer {token}"},
        json={"country": "NG", "phone_number": "+2348012345678"},
    )
    assert onboard.status_code == 200
    return token


def test_kyc_gate_and_dojah_verification_flow(
    client: TestClient,
    db_session: Session,
    sent_emails: list[dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "dojah_app_id", "test_app_id")
    monkeypatch.setattr(settings, "dojah_secret_key", "test_secret_key")

    access_token = _register_verify_and_onboard(
        client, db_session, email="kyc-user@example.com"
    )
    headers = {"Authorization": f"Bearer {access_token}"}

    # KYC gate blocks salary account provisioning before approval
    blocked = client.post("/api/v1/salary-account/provision", headers=headers)
    assert blocked.status_code == 403

    def dojah_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/kyc/nin":
            return httpx.Response(
                200,
                json={
                    "entity": {
                        "first_name": "Ada",
                        "last_name": "Okafor",
                        "reference_id": "dojah-ref-001",
                    }
                },
            )
        if request.url.path == "/api/v1/ml/liveness/":
            return httpx.Response(
                200,
                json={
                    "entity": {
                        "liveness": {
                            "liveness_check": True,
                            "liveness_probability": 0.97,
                        }
                    }
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    mock_client = httpx.Client(transport=httpx.MockTransport(dojah_handler))
    fastapi_app.dependency_overrides[get_kyc_provider] = lambda: DojahVerificationAdapter(client=mock_client)

    try:
        resp = client.post(
            "/api/v1/kyc/verify",
            headers=headers,
            json={
                "verification_type": "NIN",
                "identifier": "12345678901",
                "selfie_image_base64": "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["kyc_status"] == "approved"
        assert body["latest_verification"]["provider"] == "dojah"
        assert body["latest_verification"]["identifier_last4"] == "8901"
        assert body["latest_verification"]["liveness_passed"] is True

        status_resp = client.get("/api/v1/kyc/status", headers=headers)
        assert status_resp.status_code == 200
        assert status_resp.json()["kyc_status"] == "approved"
        assert any("Approved" in mail["json"]["subject"] for mail in sent_emails)
    finally:
        fastapi_app.dependency_overrides.pop(get_kyc_provider, None)
        mock_client.close()


def test_kyc_name_mismatch_rejected_and_dojah_webhook_idempotent(
    client: TestClient,
    db_session: Session,
    sent_emails: list[dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "dojah_app_id", "test_app_id")
    monkeypatch.setattr(settings, "dojah_secret_key", "test_secret_key")
    monkeypatch.setattr(settings, "dojah_webhook_secret", "dojah_wh_secret")

    access_token = _register_verify_and_onboard(
        client, db_session, email="mismatch@example.com", first_name="Chidi", last_name="Eze"
    )
    headers = {"Authorization": f"Bearer {access_token}"}

    def mismatch_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/kyc/bvn/full":
            return httpx.Response(
                200,
                json={
                    "entity": {
                        "first_name": "Someone",
                        "last_name": "Else",
                        "reference_id": "dojah-ref-mismatch",
                    }
                },
            )
        if request.url.path == "/api/v1/ml/liveness/":
            return httpx.Response(
                200,
                json={"entity": {"liveness": {"liveness_check": True, "liveness_probability": 0.91}}},
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(mismatch_handler))
    fastapi_app.dependency_overrides[get_kyc_provider] = lambda: DojahVerificationAdapter(client=mock_client)

    try:
        resp = client.post(
            "/api/v1/kyc/verify",
            headers=headers,
            json={
                "verification_type": "BVN",
                "identifier": "22113344556",
                "selfie_image_base64": "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["kyc_status"] == "rejected"
    finally:
        fastapi_app.dependency_overrides.pop(get_kyc_provider, None)
        mock_client.close()

    # Invalid Dojah webhook signature -> 401
    bad_wh = client.post(
        "/api/v1/webhooks/dojah",
        content=b'{"event_id":"evt-1"}',
        headers={"X-Dojah-Signature": "bad-sig"},
    )
    assert bad_wh.status_code == 401

    # Valid Dojah webhook updates status & replays idempotently
    wh_payload = json.dumps(
        {
            "event_id": "dojah-evt-100",
            "reference_id": "dojah-ref-mismatch",
            "verification_status": "approved",
        }
    ).encode("utf-8")
    sig = hmac.new(b"dojah_wh_secret", wh_payload, hashlib.sha256).hexdigest()

    ok_wh = client.post(
        "/api/v1/webhooks/dojah",
        content=wh_payload,
        headers={"X-Dojah-Signature": sig, "Content-Type": "application/json"},
    )
    assert ok_wh.status_code == 200
    assert ok_wh.json()["status"] == "ok"

    status_after = client.get("/api/v1/kyc/status", headers=headers)
    assert status_after.json()["kyc_status"] == "approved"

    replay_wh = client.post(
        "/api/v1/webhooks/dojah",
        content=wh_payload,
        headers={"X-Dojah-Signature": sig, "Content-Type": "application/json"},
    )
    assert replay_wh.status_code == 200
    assert replay_wh.json()["status"] == "already_processed"


def test_expected_salary_date_clamping() -> None:
    assert compute_next_expected_salary_date(31, today=date(2026, 2, 1)) == date(2026, 2, 28)
    assert compute_next_expected_salary_date(31, today=date(2026, 2, 28)) == date(2026, 2, 28)
    assert compute_next_expected_salary_date(15, today=date(2026, 2, 20)) == date(2026, 3, 15)


def test_salary_account_provisioning_and_paystack_webhook_payin(
    client: TestClient,
    db_session: Session,
    sent_emails: list[dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "paystack_secret_key", "sk_test_paystack")
    monkeypatch.setattr(settings, "paystack_webhook_secret", "sk_test_paystack")

    access_token = _register_verify_and_onboard(
        client, db_session, email="salary@example.com"
    )
    user = db_session.scalar(select(User).where(User.email == "salary@example.com"))
    assert user is not None
    user.kyc_status = KycStatus.APPROVED
    db_session.commit()

    headers = {"Authorization": f"Bearer {access_token}"}

    def paystack_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/customer":
            return httpx.Response(
                200,
                json={"status": True, "data": {"customer_code": "CUS_test_001"}},
            )
        if request.url.path == "/dedicated_account":
            return httpx.Response(
                200,
                json={
                    "status": True,
                    "data": {
                        "id": 98765,
                        "account_number": "9900112233",
                        "account_name": "PaySplit / Ada Okafor",
                        "currency": "NGN",
                        "bank": {"name": "Wema Bank", "slug": "wema-bank"},
                    },
                },
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(paystack_handler))
    fastapi_app.dependency_overrides[get_payment_provider] = lambda: PaystackPaymentAdapter(client=mock_client)

    try:
        prov = client.post("/api/v1/salary-account/provision", headers=headers)
        assert prov.status_code == 201
        data = prov.json()
        assert data["account_number"] == "9900112233"
        assert data["bank_name"] == "Wema Bank"
        assert data["balance_kobo"] == 0

        # Idempotent second call returns same account
        prov2 = client.post("/api/v1/salary-account/provision", headers=headers)
        assert prov2.status_code == 201
        assert prov2.json()["id"] == data["id"]

        # Update expected salary day
        day_resp = client.put(
            "/api/v1/salary-account/expected-salary-day",
            headers=headers,
            json={"expected_salary_day": 31},
        )
        assert day_resp.status_code == 200
        assert day_resp.json()["expected_salary_day"] == 31

        # Paystack webhook invalid signature -> 401
        bad_sig = client.post(
            "/api/v1/webhooks/paystack",
            content=b'{"event":"charge.success"}',
            headers={"x-paystack-signature": "invalid"},
        )
        assert bad_sig.status_code == 401

        # Valid Paystack charge.success credits 600,000 NGN (60,000,000 kobo)
        payin_payload = json.dumps(
            {
                "event": "charge.success",
                "data": {
                    "id": 555001,
                    "status": "success",
                    "amount": 60_000_000,
                    "reference": "PSK-SAL-001",
                    "customer": {"customer_code": "CUS_test_001"},
                    "metadata": {"receiver_account_number": "9900112233"},
                },
            }
        ).encode("utf-8")
        paystack_sig = hmac.new(b"sk_test_paystack", payin_payload, hashlib.sha512).hexdigest()

        wh_ok = client.post(
            "/api/v1/webhooks/paystack",
            content=payin_payload,
            headers={"x-paystack-signature": paystack_sig, "Content-Type": "application/json"},
        )
        assert wh_ok.status_code == 200
        assert wh_ok.json()["status"] == "ok"

        # Replay must be idempotent (no double credit)
        wh_replay = client.post(
            "/api/v1/webhooks/paystack",
            content=payin_payload,
            headers={"x-paystack-signature": paystack_sig, "Content-Type": "application/json"},
        )
        assert wh_replay.status_code == 200
        assert wh_replay.json()["status"] == "already_processed"

        acct = client.get("/api/v1/salary-account", headers=headers)
        assert acct.status_code == 200
        assert acct.json()["balance_kobo"] == 60_000_000
        assert acct.json()["balance_formatted"] == "NGN 600,000.00"
        assert any("Salary received" in mail["json"]["subject"] for mail in sent_emails)
    finally:
        fastapi_app.dependency_overrides.pop(get_payment_provider, None)
        mock_client.close()
