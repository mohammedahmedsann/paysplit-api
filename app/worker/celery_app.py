import ssl

from celery import Celery
from celery.schedules import crontab

from app.core.config import settings


def _ssl_options(redis_url: str) -> dict | None:
    """Enable TLS options when connecting to Upstash Redis (rediss://)."""
    if redis_url.startswith("rediss://"):
        return {"ssl_cert_reqs": ssl.CERT_REQUIRED}
    return None


def create_celery_app() -> Celery:
    """Create and configure Celery tuned for Upstash Redis free tier."""
    ssl_opts = _ssl_options(settings.redis_url)

    celery = Celery(
        "paysplit",
        broker=settings.redis_url,
        backend=settings.redis_url,
        include=[
            "app.worker.tasks.system",
            "app.worker.tasks.email",
            "app.worker.tasks.payouts",
            "app.worker.tasks.summaries",
        ],
    )

    celery.conf.update(
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        timezone="UTC",
        enable_utc=True,
        task_always_eager=settings.celery_task_always_eager,
        task_eager_propagates=True,
        # Reliability: ack after execution and avoid hoarding tasks
        task_acks_late=True,
        worker_prefetch_multiplier=1,
        # Upstash free-tier command conservation
        worker_send_task_events=False,
        task_send_sent_event=False,
        broker_connection_retry_on_startup=True,
        result_expires=3600,
        broker_transport_options={
            "visibility_timeout": 3600,
            "health_check_interval": 30,
        },
        beat_schedule={
            # Reconcile stale pending transfers & send scheduled reminders cleanly
            "system-heartbeat-every-15-minutes": {
                "task": "app.worker.tasks.system.heartbeat",
                "schedule": crontab(minute="*/15"),
            },
            "monthly-split-summary": {
                "task": "app.worker.tasks.summaries.send_monthly_split_summaries",
                "schedule": crontab(day_of_month="1", hour="8", minute="0"),
            },
        },
    )

    if ssl_opts is not None:
        celery.conf.update(
            broker_use_ssl=ssl_opts,
            redis_backend_use_ssl=ssl_opts,
        )

    return celery


celery_app = create_celery_app()
