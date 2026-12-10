from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from app.db.session import SessionLocal
from app.models.split import SplitRun
from app.models.user import KycStatus, User
from app.services.email_templates import build_monthly_split_summary_email
from app.services.salary import format_kobo
from app.worker.celery_app import celery_app
from app.worker.tasks.email import send_transactional_email


@celery_app.task(name="app.worker.tasks.summaries.send_monthly_split_summaries")
def send_monthly_split_summaries() -> dict[str, int]:
    """Send monthly split summary emails to active KYC-approved users."""
    db = SessionLocal()
    sent_count = 0
    try:
        now = datetime.now(UTC)
        period_start = now - timedelta(days=30)
        period_label = period_start.strftime("%B %Y")

        users = list(
            db.scalars(
                select(User).where(
                    User.is_active.is_(True),
                    User.kyc_status == KycStatus.APPROVED,
                    User.email_notifications_enabled.is_(True),
                )
            )
        )
        for user in users:
            runs = list(
                db.scalars(
                    select(SplitRun).where(
                        SplitRun.user_id == user.id,
                        SplitRun.created_at >= period_start,
                    )
                )
            )
            if not runs:
                continue

            total_salary = sum(r.base_amount_kobo for r in runs)
            total_allocated = sum(r.allocated_amount_kobo for r in runs)
            total_remainder = sum(r.unallocated_remainder_kobo for r in runs)

            content = build_monthly_split_summary_email(
                first_name=user.first_name,
                period_label=period_label,
                total_salary_formatted=format_kobo(total_salary),
                total_allocated_formatted=format_kobo(total_allocated),
                unallocated_formatted=format_kobo(total_remainder),
                run_count=len(runs),
            )
            send_transactional_email.delay(user.email, content.subject, content.html, content.text)
            sent_count += 1
        return {"summaries_dispatched": sent_count}
    finally:
        db.close()
