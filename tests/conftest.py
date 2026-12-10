
from collections.abc import Generator

import httpx
import pytest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.rate_limit import limiter
from app.db.base import Base
from app.db.session import get_db
from app.main import app as fastapi_app
import app.models  # noqa: F401
from app.worker.celery_app import celery_app


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    """Provide an isolated in-memory database session per test."""

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    TestingSessionLocal = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=engine,
    )

    Base.metadata.create_all(bind=engine)

    db = TestingSessionLocal()

    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def sent_emails(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[list[dict], None, None]:
    """Intercept Resend requests and execute Celery tasks eagerly."""

    sent: list[dict] = []

    # Preserve the original HTTPX method.
    original_post = httpx.Client.post

    # Preserve the original Celery configuration.
    original_eager_state = celery_app.conf.task_always_eager

    monkeypatch.setattr(
        settings,
        "resend_api_key",
        "re_test_key",
    )

    monkeypatch.setattr(
        settings,
        "celery_task_always_eager",
        True,
    )

    def fake_post(self, url, *args, **kwargs):

        # Never intercept FastAPI TestClient requests.
        if isinstance(self, TestClient):
            return original_post(self, url, *args, **kwargs)

        parsed_url = httpx.URL(url)

        # Only intercept requests sent to Resend.
        if parsed_url.host != "api.resend.com":
            return original_post(self, url, *args, **kwargs)

        payload = kwargs.get("json")
        headers = kwargs.get("headers")

        sent.append({
            "url": url,
            "json": payload,
            "headers": headers,
        })

        return httpx.Response(
            status_code=200,
            json={"id": f"email_{len(sent)}"},
            request=httpx.Request(
                method="POST",
                url=url,
                json=payload,
                headers=headers,
            ),
        )

    try:
        celery_app.conf.task_always_eager = True

        monkeypatch.setattr(
            httpx.Client,
            "post",
            fake_post,
        )

        yield sent

    finally:
        # Restore Celery configuration explicitly.
        celery_app.conf.task_always_eager = original_eager_state


@pytest.fixture()
def client(
    db_session: Session,
    sent_emails: list[dict],
) -> Generator[TestClient, None, None]:
    """Provide a TestClient using the isolated test database."""

    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    original_limiter_state = limiter.enabled

    original_overrides = (
        fastapi_app.dependency_overrides.copy()
    )

    fastapi_app.dependency_overrides[get_db] = override_get_db

    limiter.enabled = False

    try:
        with TestClient(fastapi_app) as test_client:
            yield test_client

    finally:
        limiter.enabled = original_limiter_state

        fastapi_app.dependency_overrides.clear()

        fastapi_app.dependency_overrides.update(
            original_overrides
        )
