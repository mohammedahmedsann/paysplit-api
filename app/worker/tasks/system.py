from app.worker.celery_app import celery_app


@celery_app.task(name="app.worker.tasks.system.heartbeat")
def heartbeat() -> dict[str, str]:
    """Lightweight periodic task to verify worker and Beat liveness."""
    return {"status": "alive"}
