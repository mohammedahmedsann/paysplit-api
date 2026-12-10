from dataclasses import dataclass
import html
from typing import Literal

BadgeTone = Literal["info", "success", "warning", "danger"]

_TONE_STYLES: dict[BadgeTone, tuple[str, str]] = {
    "info": ("#eff6ff", "#1d4ed8"),
    "success": ("#ecfdf5", "#047857"),
    "warning": ("#fffbeb", "#b45309"),
    "danger": ("#fef2f2", "#b91c1c"),
}


@dataclass(frozen=True)
class EmailContent:
    """Rendered transactional email payload."""

    subject: str
    html: str
    text: str


def _render_layout(
    *,
    subject: str,
    title: str,
    greeting: str,
    intro: str,
    badge_text: str | None = None,
    badge_tone: BadgeTone = "info",
    highlight_code: str | None = None,
    details: list[tuple[str, str]] | None = None,
    cta_label: str | None = None,
    cta_url: str | None = None,
    closing_note: str | None = None,
) -> EmailContent:
    """Render a responsive, client-safe HTML email and plain-text fallback."""
    safe_title = html.escape(title)
    safe_greeting = html.escape(greeting)
    safe_intro = html.escape(intro)

    badge_html = ""
    if badge_text:
        bg, fg = _TONE_STYLES[badge_tone]
        badge_html = (
            f'<span style="display:inline-block;padding:4px 10px;border-radius:999px;'
            f'background-color:{bg};color:{fg};font-size:12px;font-weight:600;'
            f'letter-spacing:0.02em;">{html.escape(badge_text)}</span>'
        )

    code_html = ""
    if highlight_code:
        safe_code = html.escape(highlight_code)
        code_html = (
            '<div style="margin:20px 0;padding:16px;background-color:#f8fafc;'
            'border:1px solid #e2e8f0;border-radius:8px;text-align:center;">'
            f'<span style="font-family:Menlo,Consolas,monospace;font-size:24px;'
            f'font-weight:700;letter-spacing:0.18em;color:#0f172a;">{safe_code}</span>'
            "</div>"
        )

    details_html = ""
    details_text_lines: list[str] = []
    if details:
        rows = []
        for label, value in details:
            safe_label = html.escape(label)
            safe_value = html.escape(value)
            details_text_lines.append(f"- {label}: {value}")
            rows.append(
                "<tr>"
                f'<td style="padding:10px 12px;border-bottom:1px solid #e2e8f0;'
                f'color:#64748b;font-size:13px;width:42%;">{safe_label}</td>'
                f'<td style="padding:10px 12px;border-bottom:1px solid #e2e8f0;'
                f'color:#0f172a;font-size:13px;font-weight:600;text-align:right;">'
                f"{safe_value}</td>"
                "</tr>"
            )
        details_html = (
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            'style="margin:20px 0;border:1px solid #e2e8f0;border-radius:8px;'
            'border-collapse:collapse;background-color:#ffffff;">'
            + "".join(rows)
            + "</table>"
        )

    cta_html = ""
    if cta_label and cta_url:
        safe_cta_label = html.escape(cta_label)
        safe_cta_url = html.escape(cta_url, quote=True)
        cta_html = (
            '<div style="margin:24px 0 8px 0;">'
            f'<a href="{safe_cta_url}" style="display:inline-block;padding:12px 22px;'
            "background-color:#2563eb;color:#ffffff;text-decoration:none;"
            'border-radius:8px;font-size:14px;font-weight:600;">'
            f"{safe_cta_label}</a>"
            "</div>"
        )

    closing_html = ""
    if closing_note:
        closing_html = (
            f'<p style="margin:18px 0 0 0;color:#475569;font-size:13px;line-height:1.6;">'
            f"{html.escape(closing_note)}</p>"
        )

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(subject)}</title>
</head>
<body style="margin:0;padding:0;background-color:#f4f6f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f6f9;padding:32px 16px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:580px;background-color:#ffffff;border:1px solid #e2e8f0;border-radius:12px;overflow:hidden;">
          <tr>
            <td style="padding:22px 28px;border-bottom:1px solid #e2e8f0;background-color:#0f172a;">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
                <tr>
                  <td style="color:#ffffff;font-size:18px;font-weight:700;letter-spacing:-0.02em;">PaySplit</td>
                  <td align="right">{badge_html}</td>
                </tr>
              </table>
            </td>
          </tr>
          <tr>
            <td style="padding:28px;">
              <h1 style="margin:0 0 14px 0;font-size:20px;line-height:1.35;color:#0f172a;">{safe_title}</h1>
              <p style="margin:0 0 12px 0;color:#334155;font-size:14px;line-height:1.6;">{safe_greeting}</p>
              <p style="margin:0;color:#334155;font-size:14px;line-height:1.6;">{safe_intro}</p>
              {code_html}
              {details_html}
              {cta_html}
              {closing_html}
            </td>
          </tr>
          <tr>
            <td style="padding:18px 28px;background-color:#f8fafc;border-top:1px solid #e2e8f0;">
              <p style="margin:0;color:#64748b;font-size:12px;line-height:1.5;">
                This is an automated security and transaction notice from PaySplit. We will never ask for your password, PIN, or full BVN/NIN by email.
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    text_parts = [
        f"PaySplit — {title}",
        "",
        greeting,
        intro,
    ]
    if highlight_code:
        text_parts.extend(["", f"Code: {highlight_code}"])
    if details_text_lines:
        text_parts.extend(["", *details_text_lines])
    if cta_label and cta_url:
        text_parts.extend(["", f"{cta_label}: {cta_url}"])
    if closing_note:
        text_parts.extend(["", closing_note])
    text_parts.extend(
        [
            "",
            "---",
            "PaySplit will never ask for your password, PIN, or full BVN/NIN by email.",
        ]
    )

    return EmailContent(subject=subject, html=html_body, text="\n".join(text_parts))


def build_welcome_verification_email(
    *,
    first_name: str,
    code: str,
    verify_url: str,
    expires_minutes: int = 15,
) -> EmailContent:
    """Build welcome and email verification message (FR-01 / FR-24)."""
    return _render_layout(
        subject="Verify your PaySplit email address",
        title="Verify your email address",
        greeting=f"Hi {first_name},",
        intro=(
            "Welcome to PaySplit. Enter the verification code below or click the button "
            "to confirm your email address and unlock profile setup."
        ),
        badge_text="Email Verification",
        badge_tone="info",
        highlight_code=code,
        cta_label="Verify Email",
        cta_url=verify_url,
        closing_note=f"This verification code expires in {expires_minutes} minutes. If you did not create a PaySplit account, you can safely ignore this email.",
    )


def build_password_reset_email(
    *,
    first_name: str,
    code: str,
    reset_url: str,
    expires_minutes: int = 15,
) -> EmailContent:
    """Build password reset message."""
    return _render_layout(
        subject="Reset your PaySplit password",
        title="Password reset request",
        greeting=f"Hi {first_name},",
        intro="We received a request to reset your PaySplit password. Use the code below or click the button to set a new password.",
        badge_text="Security",
        badge_tone="warning",
        highlight_code=code,
        cta_label="Reset Password",
        cta_url=reset_url,
        closing_note=f"This reset link expires in {expires_minutes} minutes. If you didn't request a password reset, please secure your account immediately.",
    )


def build_kyc_result_email(
    *,
    first_name: str,
    status: str,
    next_step: str,
) -> EmailContent:
    """Build KYC verification outcome email (FR-24)."""
    normalized = status.lower()
    tone: BadgeTone = "success" if normalized == "approved" else ("danger" if normalized == "rejected" else "warning")
    return _render_layout(
        subject=f"PaySplit verification update: {status.title()}",
        title="Identity verification update",
        greeting=f"Hi {first_name},",
        intro="There is an update on your PaySplit identity verification.",
        badge_text=status.title(),
        badge_tone=tone,
        details=[
            ("Verification Status", status.title()),
            ("Next Step", next_step),
        ],
    )


def build_salary_received_email(
    *,
    first_name: str,
    amount_formatted: str,
    account_number_masked: str,
    reference: str,
    received_at: str,
) -> EmailContent:
    """Build confirmed salary receipt notification (FR-24)."""
    return _render_layout(
        subject=f"Salary received: {amount_formatted}",
        title="Salary payment confirmed",
        greeting=f"Hi {first_name},",
        intro="Your dedicated PaySplit salary account has received a confirmed deposit.",
        badge_text="Salary Confirmed",
        badge_tone="success",
        details=[
            ("Amount Received", amount_formatted),
            ("Salary Account", account_number_masked),
            ("Reference", reference),
            ("Date", received_at),
        ],
        closing_note="Your active split rules will be evaluated against these confirmed funds.",
    )


def build_disbursement_receipt_email(
    *,
    first_name: str,
    destination_name: str,
    destination_type: str,
    amount_formatted: str,
    reference: str,
    status: str,
    executed_at: str,
) -> EmailContent:
    """Build disbursement receipt email (FR-24)."""
    return _render_layout(
        subject=f"Disbursement receipt: {amount_formatted} to {destination_name}",
        title="Disbursement receipt",
        greeting=f"Hi {first_name},",
        intro="A salary split allocation has completed successfully.",
        badge_text=status.title(),
        badge_tone="success",
        details=[
            ("Destination", destination_name),
            ("Type", destination_type),
            ("Amount", amount_formatted),
            ("Reference", reference),
            ("Date", executed_at),
        ],
    )


def build_failed_transfer_alert_email(
    *,
    first_name: str,
    destination_name: str,
    amount_formatted: str,
    reference: str,
    reason: str,
) -> EmailContent:
    """Build failed-transfer alert email (FR-24)."""
    return _render_layout(
        subject=f"Transfer alert: {amount_formatted} to {destination_name}",
        title="Beneficiary transfer failed",
        greeting=f"Hi {first_name},",
        intro="One of your scheduled salary split transfers could not be completed.",
        badge_text="Action Needed",
        badge_tone="danger",
        details=[
            ("Beneficiary", destination_name),
            ("Amount", amount_formatted),
            ("Reference", reference),
            ("Reason", reason),
        ],
        closing_note="The unallocated funds remain safely accounted for in your PaySplit ledger. Review your beneficiary details before retrying.",
    )


def build_monthly_split_summary_email(
    *,
    first_name: str,
    period_label: str,
    total_salary_formatted: str,
    total_allocated_formatted: str,
    remaining_formatted: str,
) -> EmailContent:
    """Build monthly split summary email (FR-24)."""
    return _render_layout(
        subject=f"Your PaySplit summary for {period_label}",
        title=f"Monthly split summary — {period_label}",
        greeting=f"Hi {first_name},",
        intro="Here is a summary of your salary inflows and split allocations for the period.",
        badge_text="Monthly Summary",
        badge_tone="info",
        details=[
            ("Period", period_label),
            ("Confirmed Salary", total_salary_formatted),
            ("Total Allocated", total_allocated_formatted),
            ("Remaining in Salary Account", remaining_formatted),
        ],
    )
