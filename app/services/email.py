import logging
from typing import Any

import httpx

from app.core.config import settings
from app.services.email_templates import EmailContent

logger = logging.getLogger(__name__)

RESEND_EMAILS_ENDPOINT = "https://api.resend.com/emails"


class EmailDeliveryError(Exception):
    """Raised when Resend fails to accept a transactional email."""


def send_email_via_resend(to_email: str, content: EmailContent) -> dict[str, Any]:
    """Send an EmailContent payload synchronously via Resend HTTP API."""
    if not settings.resend_api_key:
        raise EmailDeliveryError("RESEND_API_KEY is not configured.")

    payload = {
        "from": settings.email_from,
        "to": [to_email],
        "subject": content.subject,
        "html": content.html,
        "text": content.text,
    }
    headers = {
        "Authorization": f"Bearer {settings.resend_api_key}",
        "Content-Type": "application/json",
    }

    with httpx.Client(timeout=15.0) as client:
        response = client.post(RESEND_EMAILS_ENDPOINT, json=payload, headers=headers)

    if response.status_code >= 400:
        logger.error("Resend delivery failed status=%s body=%s", response.status_code, response.text)
        raise EmailDeliveryError(f"Resend API error ({response.status_code}): {response.text}")

    data: dict[str, Any] = response.json()
    logger.info("Resend email queued id=%s subject=%s", data.get("id"), content.subject)
    return data
