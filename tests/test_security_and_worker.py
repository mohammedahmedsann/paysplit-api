from datetime import timedelta

from app.core.config import settings
from app.core.security import create_token, decode_token, hash_password, verify_password
from app.worker.tasks.system import heartbeat


def test_argon2_password_hashing() -> None:
    hashed = hash_password("StrongSalarySplit!2026")
    assert hashed.startswith("$argon2id$")
    assert verify_password("StrongSalarySplit!2026", hashed) is True
    assert verify_password("wrong-password", hashed) is False


def test_jwt_roundtrip() -> None:
    token = create_token(
        subject="user-123",
        token_type="access",
        expires_delta=timedelta(minutes=15),
        extra_claims={"role": "user"},
    )
    claims = decode_token(token)
    assert claims["sub"] == "user-123"
    assert claims["type"] == "access"
    assert claims["role"] == "user"


def test_celery_eager_heartbeat() -> None:
    settings.celery_task_always_eager = True
    from app.worker.celery_app import celery_app

    celery_app.conf.task_always_eager = True
    result = heartbeat.delay()
    assert result.get() == {"status": "alive"}
