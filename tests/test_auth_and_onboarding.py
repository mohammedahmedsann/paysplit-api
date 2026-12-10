import re

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit import AuditLog


def _extract_code(email_payload: dict) -> str:
    match = re.search(r"Code:\s*(\d{6})", email_payload["json"]["text"])
    assert match is not None
    return match.group(1)


def test_full_auth_onboarding_and_session_lifecycle(
    client: TestClient,
    db_session: Session,
    sent_emails: list[dict],
) -> None:
    # 1. Register with mismatched password fails
    bad_reg = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Ada",
            "last_name": "Okafor",
            "email": "Ada@Example.com",
            "password": "Password1",
            "confirm_password": "Password2",
        },
    )
    assert bad_reg.status_code == 422

    # 2. Register successfully via application/json
    reg_res = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Ada",
            "last_name": "Okafor",
            "email": "Ada@Example.com",
            "password": "Password1",
            "confirm_password": "Password1",
        },
    )
    assert reg_res.status_code == 201
    assert len(sent_emails) == 1
    assert sent_emails[0]["json"]["to"] == ["ada@example.com"]
    verify_code = _extract_code(sent_emails[0])

    # 3. Duplicate email rejected
    dup_res = client.post(
        "/api/v1/auth/register",
        json={
            "first_name": "Ada",
            "last_name": "Okafor",
            "email": "ada@example.com",
            "password": "Password1",
            "confirm_password": "Password1",
        },
    )
    assert dup_res.status_code == 409

    # 4. Login works and shows verify_email stage
    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": "ada@example.com", "password": "Password1"},
    )
    assert login_res.status_code == 200
    tokens = login_res.json()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}

    me_res = client.get("/api/v1/users/me", headers=headers)
    assert me_res.status_code == 200
    assert me_res.json()["onboarding_stage"] == "verify_email"
    assert me_res.json()["can_execute_financial_actions"] is False

    # 5. Profile setup blocked before email verification (FR-01 / FR-03)
    blocked_profile = client.patch(
        "/api/v1/users/me/profile",
        headers=headers,
        json={"country": "NG", "phone_number": "08012345678"},
    )
    assert blocked_profile.status_code == 403

    # 6. Wrong verification code rejected, valid code succeeds
    wrong_verify = client.post(
        "/api/v1/auth/verify-email",
        json={"email": "ada@example.com", "code": "000000"},
    )
    assert wrong_verify.status_code == 400

    ok_verify = client.post(
        "/api/v1/auth/verify-email",
        json={"email": "ada@example.com", "code": verify_code},
    )
    assert ok_verify.status_code == 200

    # 7. Profile setup succeeds after email verification and normalizes NG phone
    ok_profile = client.patch(
        "/api/v1/users/me/profile",
        headers=headers,
        json={"country": "NG", "phone_number": "08012345678"},
    )
    assert ok_profile.status_code == 200
    assert ok_profile.json()["phone_number"] == "+2348012345678"
    assert ok_profile.json()["onboarding_stage"] == "complete_kyc"
    assert ok_profile.json()["can_execute_financial_actions"] is False

    # 8. Refresh rotation invalidates old refresh token
    refresh_res = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert refresh_res.status_code == 200
    new_tokens = refresh_res.json()

    replay_refresh = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert replay_refresh.status_code == 401

    # 9. Forgot + reset password revokes active refresh sessions
    forgot_res = client.post("/api/v1/auth/forgot-password", json={"email": "ada@example.com"})
    assert forgot_res.status_code == 200
    assert len(sent_emails) == 2
    reset_code = _extract_code(sent_emails[1])

    reset_res = client.post(
        "/api/v1/auth/reset-password",
        json={
            "email": "ada@example.com",
            "code": reset_code,
            "new_password": "NewPassword2",
            "confirm_password": "NewPassword2",
        },
    )
    assert reset_res.status_code == 200

    revoked_refresh = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": new_tokens["refresh_token"]},
    )
    assert revoked_refresh.status_code == 401

    old_login = client.post(
        "/api/v1/auth/login",
        json={"email": "ada@example.com", "password": "Password1"},
    )
    assert old_login.status_code == 401

    new_login = client.post(
        "/api/v1/auth/login",
        json={"email": "ada@example.com", "password": "NewPassword2"},
    )
    assert new_login.status_code == 200

    # 10. Audit logs captured key security events
    actions = db_session.execute(select(AuditLog.action)).scalars().all()
    assert "auth.register" in actions
    assert "auth.email_verified" in actions
    assert "user.profile_updated" in actions
    assert "auth.password_reset" in actions
    assert "auth.login_failed" in actions
