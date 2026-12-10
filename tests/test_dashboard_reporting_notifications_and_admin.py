import json

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.salary_account import get_payment_provider
from app.core.config import settings
from app.integrations.payments.paystack import PaystackPaymentAdapter
from app.main import app as fastapi_app
from app.models.user import KycStatus, User, UserRole


def _create_user_and_login(
    client: TestClient,
    db_session: Session,
    *,
    email: str,
    role: UserRole = UserRole.USER,
    kyc_approved: bool = True,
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
    user.role = role
    if kyc_approved:
        user.kyc_status = KycStatus.APPROVED
    db_session.commit()

    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword!2026"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    client.patch(
        "/api/v1/users/me/profile",
        headers={"Authorization": f"Bearer {token}"},
        json={"country": "NG", "phone_number": "+2348012345678"},
    )
    return token, user


def test_dashboard_reporting_notifications_and_admin_flow(
    client: TestClient,
    db_session: Session,
    sent_emails: list[dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "paystack_secret_key", "sk_test_paystack")

    def paystack_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/customer":
            return httpx.Response(200, json={"status": True, "data": {"customer_code": "CUS_M4_001"}})
        if request.url.path == "/dedicated_account":
            return httpx.Response(
                200,
                json={
                    "status": True,
                    "data": {
                        "id": 44401,
                        "account_number": "7700112233",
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
        user_token, user = _create_user_and_login(
            client, db_session, email="m4user@example.com", role=UserRole.USER, kyc_approved=True
        )
        admin_token, _ = _create_user_and_login(
            client, db_session, email="m4admin@example.com", role=UserRole.ADMIN, kyc_approved=True
        )
        user_headers = {"Authorization": f"Bearer {user_token}"}
        admin_headers = {"Authorization": f"Bearer {admin_token}"}

        # Non-admin blocked from admin endpoints
        assert client.get("/api/v1/admin/overview", headers=user_headers).status_code == 403

        # User provisions salary account + wallet + 25% rule
        assert client.post("/api/v1/salary-account/provision", headers=user_headers).status_code == 201
        wallet_id = client.post("/api/v1/wallets", headers=user_headers, json={"name": "Emergency"}).json()["id"]
        assert client.post(
            "/api/v1/splits/rules",
            headers=user_headers,
            json={
                "destination_type": "wallet",
                "wallet_id": wallet_id,
                "rule_type": "percentage",
                "percentage_bps": 2500,
                "priority": 1,
                "is_active": True,
            },
        ).status_code == 201

        # Admin triggers test pay-in of 200,000 NGN (20,000,000 kobo)
        payin = client.post(
            "/api/v1/admin/pay-ins",
            headers=admin_headers,
            json={"user_id": str(user.id), "amount_kobo": 20_000_000},
        )
        assert payin.status_code == 201
        assert payin.json()["is_admin_test"] is True

        # Dashboard reflects salary received, wallet allocation, remainder, and unread notification
        dash = client.get("/api/v1/dashboard", headers=user_headers)
        assert dash.status_code == 200
        d = dash.json()
        assert d["balances"]["total_salary_received_kobo"] == 20_000_000
        assert d["balances"]["total_allocated_kobo"] == 5_000_000
        assert d["balances"]["total_wallet_kobo"] == 5_000_000
        assert d["balances"]["remaining_salary_kobo"] == 15_000_000
        assert d["counts"]["unread_notifications"] == 1

        # Transactions list, PDF receipt, CSV & PDF statements
        txs = client.get("/api/v1/transactions", headers=user_headers)
        assert txs.status_code == 200
        assert txs.json()["total"] == 2
        tx_id = txs.json()["items"][0]["id"]

        receipt = client.get(f"/api/v1/transactions/{tx_id}/receipt", headers=user_headers)
        assert receipt.status_code == 200
        assert receipt.headers["content-type"] == "application/pdf"
        assert receipt.content.startswith(b"%PDF-")

        csv_stmt = client.get("/api/v1/statements?format=csv", headers=user_headers)
        assert csv_stmt.status_code == 200
        assert "text/csv" in csv_stmt.headers["content-type"]
        assert "Reference,Date (UTC),Type,Amount,Currency,Description" in csv_stmt.text

        pdf_stmt = client.get("/api/v1/statements?format=pdf", headers=user_headers)
        assert pdf_stmt.status_code == 200
        assert pdf_stmt.headers["content-type"] == "application/pdf"
        assert pdf_stmt.content.startswith(b"%PDF-")

        # Notifications & preferences
        notifs = client.get("/api/v1/notifications", headers=user_headers)
        assert notifs.status_code == 200
        assert notifs.json()["unread_count"] == 1
        assert client.post("/api/v1/notifications/read-all", headers=user_headers).json()["marked_read"] == 1
        prefs = client.patch(
            "/api/v1/users/me/notifications",
            headers=user_headers,
            json={"email_notifications_enabled": False},
        )
        assert prefs.status_code == 200
        assert prefs.json()["email_notifications_enabled"] is False

        # Admin inspection endpoints
        overview = client.get("/api/v1/admin/overview", headers=admin_headers).json()
        assert overview["total_salary_paid_kobo"] == 20_000_000
        assert client.get("/api/v1/admin/users", headers=admin_headers).status_code == 200
        assert client.get(f"/api/v1/admin/users/{user.id}", headers=admin_headers).status_code == 200
        assert client.get("/api/v1/admin/transactions", headers=admin_headers).status_code == 200
        assert client.get("/api/v1/admin/pay-ins", headers=admin_headers).json()["items"][0]["is_admin_test"] is True
    finally:
        fastapi_app.dependency_overrides.pop(get_payment_provider, None)
        mock_client.close()
