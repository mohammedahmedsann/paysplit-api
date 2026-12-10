from typing import Any

from app.services.email import EmailDeliveryError, send_email_via_resend
from app.services.email_templates import EmailContent
from app.worker.celery_app import celery_app


@celery_app.task(
    name="app.worker.tasks.email.send_transactional_email",
    bind=True,
    autoretry_for=(EmailDeliveryError,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def send_transactional_email(self, to_email: str, subject: str, html: str, text: str) -> dict[str, Any]:
    """Deliver a rendered transactional email asynchronously via Resend."""
    content = EmailContent(subject=subject, html=html, text=text)
    return send_email_via_resend(to_email=to_email, content=content)
