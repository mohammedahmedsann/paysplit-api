from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.notification import Notification
from app.models.user import User


def create_notification(
    db: Session,
    *,
    user_id: uuid.UUID,
    category: str,
    title: str,
    body: str,
    metadata: dict[str, Any] | None = None,
) -> Notification | None:
    """Create an in-app notification if the user has in-app notifications enabled."""
    user = db.scalar(select(User).where(User.id == user_id))
    if user is not None and not user.in_app_notifications_enabled:
        return None

    notif = Notification(
        user_id=user_id,
        category=category,
        title=title[:160],
        body=body[:500],
        metadata_json=metadata,
    )
    db.add(notif)
    db.flush()
    return notif
