import uuid

from app.db.session import SessionLocal
from app.integrations.payments.paystack import PaystackPaymentAdapter
from app.services.payouts import PayoutRetryableError, process_payout_transfer
from app.worker.celery_app import celery_app


@celery_app.task(
    name="app.worker.tasks.payouts.execute_payout_transfer",
    bind=True,
    autoretry_for=(PayoutRetryableError,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def execute_payout_transfer(self, payout_id: str) -> dict[str, str]:
    """Execute an outbound beneficiary payout transfer asynchronously."""
    db = SessionLocal()
    try:
        payout = process_payout_transfer(
            db,
            payout_id=uuid.UUID(payout_id),
            payment_provider=PaystackPaymentAdapter(),
        )
        return {"payout_id": str(payout.id), "status": payout.status.value}
    finally:
        db.close()
