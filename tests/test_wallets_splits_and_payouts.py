import hashlib
import hmac
import json

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.routes.salary_account import get_payment_provider
from app.core.config import settings
from app.integrations.payments.paystack import PaystackPaymentAdapter
from app.main import app as fastapi_app
from app.models.salary import SalaryAccount
from app.models.split import PayoutStatus, PayoutTransfer, SplitExecutionStatus, SplitRun
from app.models.user import KycStatus, User


def _setup_user(
    client: TestClient,
    db_session: Session,
    *,
    email: str,
    kyc_approved: bool = False,
) -> tuple[str, User]:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Ada",
            "last_name": "Okafor",
            "email": email,
            "password": "StrongPassword!2026",
            "confirm_password": "StrongPassword!2026",
        },
    )
    assert reg.status_code == 201

    user = db_session.scalar(select(User).where(User.email == email))
    assert user is not None
    user.email_verified_at = user.created_at
    if kyc_approved:
        user.kyc_status = KycStatus.APPROVED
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
    return token, user


def _make_paystack_mock_client(*, transfer_status: str = "success") -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/customer":
            return httpx.Response(200, json={"status": True, "data": {"customer_code": "CUS_M3_001"}})
        if request.url.path == "/dedicated_account":
            return httpx.Response(
                200,
                json={
                    "status": True,
                    "data": {
                        "id": 77701,
                        "account_number": "8800112233",
                        "account_name": "PaySplit / Ada Okafor",
                        "currency": "NGN",
                        "bank": {"name": "Wema Bank", "slug": "wema-bank"},
                    },
                },
            )
        if request.url.path == "/bank/resolve":
            return httpx.Response(
                200,
                json={
                    "status": True,
                    "data": {
                        "account_number": request.url.params.get("account_number", "0123456789"),
                        "account_name": "MAMA OKAFOR",
                    },
                },
            )
        if request.url.path == "/transferrecipient":
            return httpx.Response(
                200,
                json={"status": True, "data": {"recipient_code": "RCP_test_123"}},
            )
        if request.url.path == "/transfer":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "status": True,
                    "data": {
                        "transfer_code": "TRF_test_999",
                        "reference": body["reference"],
                        "status": transfer_status,
                    },
                },
            )
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_draft_rules_kyc_gate_and_one_rule_per_destination(
    client: TestClient,
    db_session: Session,
    sent_emails: list[dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "paystack_secret_key", "sk_test_paystack")
    token, _ = _setup_user(client, db_session, email="draft@example.com", kyc_approved=False)
    headers = {"Authorization": f"Bearer {token}"}

    mock_client = _make_paystack_mock_client()
    fastapi_app.dependency_overrides[get_payment_provider] = lambda: PaystackPaymentAdapter(client=mock_client)

    try:
        wallet = client.post(
            "/api/v1/wallets",
            headers=headers,
            json={"name": "Rent Savings", "target_amount_kobo": 100_000_000},
        )
        assert wallet.status_code == 201
        wallet_id = wallet.json()["id"]

        beneficiary = client.post(
            "/api/v1/beneficiaries",
            headers=headers,
            json={
                "label": "Mom",
                "account_number": "0123456789",
                "bank_code": "058",
                "bank_name": "GTBank",
            },
        )
        assert beneficiary.status_code == 201
        assert beneficiary.json()["account_number_masked"] == "******6789"

        # Cannot activate rule before KYC approval
        blocked_active = client.post(
            "/api/v1/splits/rules",
            headers=headers,
            json={
                "destination_type": "wallet",
                "wallet_id": wallet_id,
                "rule_type": "percentage",
                "percentage_bps": 1000,
                "priority": 1,
                "is_active": True,
            },
        )
        assert blocked_active.status_code == 403

        # Can save draft rule before KYC approval
        draft_rule = client.post(
            "/api/v1/splits/rules",
            headers=headers,
            json={
                "destination_type": "wallet",
                "wallet_id": wallet_id,
                "rule_type": "percentage",
                "percentage_bps": 1000,
                "priority": 1,
                "is_active": False,
            },
        )
        assert draft_rule.status_code == 201

        # Enforces 1 rule per destination (409 Conflict)
        dup_rule = client.post(
            "/api/v1/splits/rules",
            headers=headers,
            json={
                "destination_type": "wallet",
                "wallet_id": wallet_id,
                "rule_type": "fixed",
                "fixed_amount_kobo": 5_000_000,
                "priority": 2,
                "is_active": False,
            },
        )
        assert dup_rule.status_code == 409
    finally:
        fastapi_app.dependency_overrides.pop(get_payment_provider, None)
        mock_client.close()


def test_prd_split_engine_payin_priority_insufficient_funds_and_wallet_to_salary(
    client: TestClient,
    db_session: Session,
    sent_emails: list[dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "paystack_secret_key", "sk_test_paystack")
    monkeypatch.setattr(settings, "paystack_webhook_secret", "sk_test_paystack")

    token, _ = _setup_user(client, db_session, email="engine@example.com", kyc_approved=True)
    headers = {"Authorization": f"Bearer {token}"}

    mock_client = _make_paystack_mock_client(transfer_status="success")
    adapter = PaystackPaymentAdapter(client=mock_client)
    fastapi_app.dependency_overrides[get_payment_provider] = lambda: adapter
    monkeypatch.setattr("app.worker.tasks.payouts.PaystackPaymentAdapter", lambda: adapter)
    monkeypatch.setattr(
        "app.worker.tasks.payouts.SessionLocal",
        sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind()),
    )

    try:
        # Provision salary account
        prov = client.post("/api/v1/salary-account/provision", headers=headers)
        assert prov.status_code == 201

        # Create wallets & beneficiaries
        w_invest = client.post("/api/v1/wallets", headers=headers, json={"name": "Invest"}).json()["id"]
        w_save = client.post("/api/v1/wallets", headers=headers, json={"name": "Savings", "target_amount_kobo": 40_000_000}).json()["id"]
        w_car = client.post("/api/v1/wallets", headers=headers, json={"name": "Car Fund"}).json()["id"]
        w_emerg = client.post("/api/v1/wallets", headers=headers, json={"name": "Emergency"}).json()["id"]

        b_mom = client.post(
            "/api/v1/beneficiaries",
            headers=headers,
            json={"label": "Mom", "account_number": "0123456789", "bank_code": "058", "bank_name": "GTBank"},
        ).json()["id"]
        b_bro = client.post(
            "/api/v1/beneficiaries",
            headers=headers,
            json={"label": "Brother", "account_number": "9876543210", "bank_code": "058", "bank_name": "GTBank"},
        ).json()["id"]

        # Create active split rules
        rules_payloads = [
            {"destination_type": "wallet", "wallet_id": w_invest, "rule_type": "percentage", "percentage_bps": 1000, "priority": 1, "is_active": True},
            {"destination_type": "beneficiary", "beneficiary_id": b_mom, "rule_type": "fixed", "fixed_amount_kobo": 10_000_000, "priority": 2, "is_active": True},
            {"destination_type": "beneficiary", "beneficiary_id": b_bro, "rule_type": "fixed", "fixed_amount_kobo": 5_000_000, "priority": 3, "is_active": True},
            {"destination_type": "wallet", "wallet_id": w_save, "rule_type": "fixed", "fixed_amount_kobo": 20_000_000, "priority": 4, "is_active": True},
            # Remaining after P1-P4 = 190,000 NGN (19,000,000 kobo) < 250,000 NGN -> must be SKIPPED (no partial!)
            {"destination_type": "wallet", "wallet_id": w_car, "rule_type": "fixed", "fixed_amount_kobo": 25_000_000, "priority": 5, "is_active": True},
            # P6 = 10% of ORIGINAL 600,000 NGN = 60,000 NGN (6,000,000 kobo) -> fits in 190,000 NGN!
            {"destination_type": "wallet", "wallet_id": w_emerg, "rule_type": "percentage", "percentage_bps": 1000, "priority": 6, "is_active": True},
        ]
        for rp in rules_payloads:
            r = client.post("/api/v1/splits/rules", headers=headers, json=rp)
            assert r.status_code == 201

        # Trigger confirmed 600,000 NGN salary pay-in via Paystack webhook
        payin_payload = json.dumps(
            {
                "event": "charge.success",
                "data": {
                    "id": 90001,
                    "status": "success",
                    "amount": 60_000_000,
                    "reference": "PSK-PRD-600K",
                    "customer": {"customer_code": "CUS_M3_001"},
                    "metadata": {"receiver_account_number": "8800112233"},
                },
            }
        ).encode("utf-8")
        sig = hmac.new(b"sk_test_paystack", payin_payload, hashlib.sha512).hexdigest()
        wh = client.post(
            "/api/v1/webhooks/paystack",
            content=payin_payload,
            headers={"x-paystack-signature": sig, "Content-Type": "application/json"},
        )
        assert wh.status_code == 200

        # Verify SplitRun breakdown
        runs = client.get("/api/v1/splits/runs", headers=headers).json()
        assert len(runs) == 1
        run = runs[0]
        assert run["base_amount_kobo"] == 60_000_000
        assert run["allocated_amount_kobo"] == 47_000_000  # 60k + 100k + 50k + 200k + 60k
        assert run["unallocated_remainder_kobo"] == 13_000_000  # 130,000 NGN left in salary account
        assert run["status"] == "partial"

        items_by_prio = {i["priority_snapshot"]: i for i in run["items"]}
        assert items_by_prio[5]["status"] == "skipped_insufficient_funds"
        assert items_by_prio[5]["executed_amount_kobo"] == 0
        assert items_by_prio[6]["status"] == "completed"
        assert items_by_prio[6]["executed_amount_kobo"] == 6_000_000

        # Check salary account remainder & wallet progress
        sal_acct = client.get("/api/v1/salary-account", headers=headers).json()
        assert sal_acct["balance_kobo"] == 13_000_000

        save_wallet = client.get(f"/api/v1/wallets/{w_save}", headers=headers).json()
        assert save_wallet["balance_kobo"] == 20_000_000
        assert save_wallet["progress_percent"] == 50.0

        # Transfer 50,000 NGN from Savings Wallet back to Salary Account
        w2s = client.post(
            f"/api/v1/wallets/{w_save}/transfer-to-salary",
            headers=headers,
            json={"amount_kobo": 5_000_000},
        )
        assert w2s.status_code == 200
        assert w2s.json()["balance_kobo"] == 15_000_000
        assert client.get("/api/v1/salary-account", headers=headers).json()["balance_kobo"] == 18_000_000
    finally:
        fastapi_app.dependency_overrides.pop(get_payment_provider, None)
        mock_client.close()


def test_failed_payout_webhook_triggers_compensating_reversal(
    client: TestClient,
    db_session: Session,
    sent_emails: list[dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "paystack_secret_key", "sk_test_paystack")
    monkeypatch.setattr(settings, "paystack_webhook_secret", "sk_test_paystack")

    token, _ = _setup_user(client, db_session, email="reversal@example.com", kyc_approved=True)
    headers = {"Authorization": f"Bearer {token}"}

    mock_client = _make_paystack_mock_client(transfer_status="pending")
    adapter = PaystackPaymentAdapter(client=mock_client)
    fastapi_app.dependency_overrides[get_payment_provider] = lambda: adapter
    monkeypatch.setattr("app.worker.tasks.payouts.PaystackPaymentAdapter", lambda: adapter)
    monkeypatch.setattr(
        "app.worker.tasks.payouts.SessionLocal",
        sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind()),
    )

    try:
        client.post("/api/v1/salary-account/provision", headers=headers)
        b_id = client.post(
            "/api/v1/beneficiaries",
            headers=headers,
            json={"label": "Vendor", "account_number": "0123456789", "bank_code": "058", "bank_name": "GTBank"},
        ).json()["id"]
        client.post(
            "/api/v1/splits/rules",
            headers=headers,
            json={
                "destination_type": "beneficiary",
                "beneficiary_id": b_id,
                "rule_type": "fixed",
                "fixed_amount_kobo": 10_000_000,
                "priority": 1,
                "is_active": True,
            },
        )

        # Pay-in 100,000 NGN -> reserves 100,000 NGN, payout becomes processing
        payin = json.dumps(
            {
                "event": "charge.success",
                "data": {
                    "id": 91001,
                    "status": "success",
                    "amount": 10_000_000,
                    "reference": "PSK-REV-TEST",
                    "customer": {"customer_code": "CUS_M3_001"},
                    "metadata": {"receiver_account_number": "8800112233"},
                },
            }
        ).encode("utf-8")
        sig1 = hmac.new(b"sk_test_paystack", payin, hashlib.sha512).hexdigest()
        assert client.post(
            "/api/v1/webhooks/paystack",
            content=payin,
            headers={"x-paystack-signature": sig1, "Content-Type": "application/json"},
        ).status_code == 200

        # Salary balance is 0 while reserved
        assert client.get("/api/v1/salary-account", headers=headers).json()["balance_kobo"] == 0

        payout = db_session.scalar(select(PayoutTransfer))
        assert payout is not None
        assert payout.status == PayoutStatus.PROCESSING

        # Simulate Paystack transfer.failed webhook
        fail_wh = json.dumps(
            {
                "event": "transfer.failed",
                "data": {
                    "id": 91002,
                    "reference": payout.reference,
                    "transfer_code": payout.provider_transfer_code,
                    "reason": "Destination bank timeout",
                },
            }
        ).encode("utf-8")
        sig2 = hmac.new(b"sk_test_paystack", fail_wh, hashlib.sha512).hexdigest()
        assert client.post(
            "/api/v1/webhooks/paystack",
            content=fail_wh,
            headers={"x-paystack-signature": sig2, "Content-Type": "application/json"},
        ).status_code == 200

        # Compensating reversal restores 100,000 NGN to SalaryAccount!
        assert client.get("/api/v1/salary-account", headers=headers).json()["balance_kobo"] == 10_000_000
        db_session.refresh(payout)
        assert payout.status == PayoutStatus.FAILED
        assert payout.reversal_journal_entry_id is not None
        assert any("transfer alert" in m["json"]["subject"].lower() for m in sent_emails)
    finally:
        fastapi_app.dependency_overrides.pop(get_payment_provider, None)
        mock_client.close()
