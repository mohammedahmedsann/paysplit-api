import httpx

from app.core.config import settings
from app.services import email as email_service
from app.services.email_templates import (
    build_disbursement_receipt_email,
    build_failed_transfer_alert_email,
    build_kyc_result_email,
    build_monthly_split_summary_email,
    build_password_reset_email,
    build_salary_received_email,
    build_welcome_verification_email,
)
from app.worker.celery_app import celery_app
from app.worker.tasks.email import send_transactional_email


def test_welcome_verification_template_escapes_html() -> None:
    msg = build_welcome_verification_email(
        first_name="<script>alert(1)</script>",
        code="482910",
        verify_url="https://app.paysplit.test/verify?token=abc",
    )
    assert "Verify your PaySplit email" in msg.subject
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in msg.html
    assert "<script>alert(1)</script>" not in msg.html
    assert "482910" in msg.html
    assert "482910" in msg.text
    assert "https://app.paysplit.test/verify?token=abc" in msg.html


def test_all_prd_transactional_templates_render() -> None:
    reset = build_password_reset_email(
        first_name="Amina",
        code="991122",
        reset_url="https://app.paysplit.test/reset?token=xyz",
    )
    kyc = build_kyc_result_email(
        first_name="Amina",
        status="approved",
        next_step="Your dedicated salary account is now ready.",
    )
    salary = build_salary_received_email(
        first_name="Amina",
        amount_formatted="NGN 600,000.00",
        account_number_masked="****4821",
        reference="SAL-202612-001",
        received_at="2026-12-09 21:00 UTC",
    )
    receipt = build_disbursement_receipt_email(
        first_name="Amina",
        destination_name="Mother",
        destination_type="Beneficiary",
        amount_formatted="NGN 100,000.00",
        reference="TRF-001",
        status="success",
        executed_at="2026-12-09 21:01 UTC",
    )
    failed = build_failed_transfer_alert_email(
        first_name="Amina",
        destination_name="Brother",
        amount_formatted="NGN 50,000.00",
        reference="TRF-002",
        reason="Destination bank timeout",
    )
    summary = build_monthly_split_summary_email(
        first_name="Amina",
        period_label="December 2026",
        total_salary_formatted="NGN 600,000.00",
        total_allocated_formatted="NGN 410,000.00",
        remaining_formatted="NGN 190,000.00",
    )

    for item in (reset, kyc, salary, receipt, failed, summary):
        assert item.subject
        assert "<!DOCTYPE html>" in item.html
        assert "PaySplit" in item.text


def test_celery_email_task_dispatches_via_resend(monkeypatch) -> None:
    monkeypatch.setattr(settings, "resend_api_key", "re_test_key")

    captured: dict = {}

    def fake_post(self, url, json, headers):
        captured["url"] = url
        captured["json"] = json
        captured["headers"] = headers
        return httpx.Response(200, json={"id": "email_123"})

    monkeypatch.setattr(httpx.Client, "post", fake_post)

    celery_app.conf.task_always_eager = True
    msg = build_welcome_verification_email(
        first_name="Amina",
        code="123456",
        verify_url="https://app.paysplit.test/verify?token=t1",
    )
    result = send_transactional_email.delay(
        to_email="amina@example.com",
        subject=msg.subject,
        html=msg.html,
        text=msg.text,
    ).get()

    assert result == {"id": "email_123"}
    assert captured["url"] == email_service.RESEND_EMAILS_ENDPOINT
    assert captured["json"]["to"] == ["amina@example.com"]
    assert captured["headers"]["Authorization"] == "Bearer re_test_key"
