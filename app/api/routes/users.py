from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_verified_email
from app.db.session import get_db
from app.models.user import KycStatus, User
from app.schemas.auth import UpdateProfileRequest, UserResponse
from app.services.audit import record_audit_log

router = APIRouter(prefix="/users", tags=["users"])


def _compute_onboarding_stage(user: User) -> str:
    if not user.is_email_verified:
        return "verify_email"
    if not user.country or not user.phone_number:
        return "complete_profile"
    if user.kyc_status != KycStatus.APPROVED:
        return "complete_kyc"
    return "ready"


def _to_user_response(user: User) -> UserResponse:
    return UserResponse(
        id=user.id,
        first_name=user.first_name,
        last_name=user.last_name,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
        is_email_verified=user.is_email_verified,
        country=user.country,
        phone_number=user.phone_number,
        kyc_status=user.kyc_status,
        expected_salary_day=user.expected_salary_day,
        can_execute_financial_actions=user.can_execute_financial_actions,
        onboarding_stage=_compute_onboarding_stage(user),
        created_at=user.created_at,
    )


@router.get("/me", response_model=UserResponse)
def get_me(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Return the authenticated user's profile and onboarding eligibility status."""
    return _to_user_response(current_user)


@router.patch("/me/profile", response_model=UserResponse)
def update_profile(
    request: Request,
    payload: UpdateProfileRequest,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> UserResponse:
    """Set or update country and phone number (requires verified email). Use a 2-letter ISO country code (e.g. NG). For NG, phone_number accepts local format (e.g. 08012345678) or +234...; for other countries, use international E.164 format (e.g. +14155552671)."""
    current_user.country = payload.country
    current_user.phone_number = payload.phone_number
    record_audit_log(
        db,
        action="user.profile_updated",
        resource_type="user",
        resource_id=str(current_user.id),
        actor_user_id=current_user.id,
        request=request,
        metadata={"country": payload.country},
    )
    db.commit()
    db.refresh(current_user)
    return _to_user_response(current_user)


class NotificationPreferencesRequest(BaseModel):
    email_notifications_enabled: bool | None = None
    in_app_notifications_enabled: bool | None = None


@router.patch("/me/notifications")
def update_notification_preferences(
    payload: NotificationPreferencesRequest,
    current_user: User = Depends(require_verified_email),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    """Update email and in-app notification preferences."""
    if payload.email_notifications_enabled is not None:
        current_user.email_notifications_enabled = payload.email_notifications_enabled
    if payload.in_app_notifications_enabled is not None:
        current_user.in_app_notifications_enabled = payload.in_app_notifications_enabled
    db.commit()
    return {
        "email_notifications_enabled": current_user.email_notifications_enabled,
        "in_app_notifications_enabled": current_user.in_app_notifications_enabled,
    }
