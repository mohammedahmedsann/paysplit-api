from datetime import UTC, datetime, timedelta
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
import jwt
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.rate_limit import limiter
from app.core.security import (
    create_token,
    decode_token,
    generate_numeric_code,
    hash_password,
    hash_token,
    verify_password,
)
from app.db.session import get_db
from app.models.user import OneTimeToken, TokenPurpose, User, UserSession
from app.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    MessageResponse,
    RefreshTokenRequest,
    RegisterRequest,
    ResendVerificationRequest,
    ResetPasswordRequest,
    TokenResponse,
    VerifyEmailRequest,
)
from app.services.audit import record_audit_log
from app.services.email_templates import (
    build_password_reset_email,
    build_welcome_verification_email,
)
from app.worker.tasks.email import send_transactional_email

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

TOKEN_EXPIRY_MINUTES = 15


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _enqueue_email(to_email: str, subject: str, html: str, text: str) -> None:
    """Queue transactional email via Celery without crashing auth flow if broker is down."""
    try:
        send_transactional_email.delay(to_email=to_email, subject=subject, html=html, text=text)
    except Exception as exc:  # pragma: no cover - defensive fallback when broker unavailable
        logger.warning("Failed to enqueue email subject=%s err=%s", subject, exc)


def _issue_one_time_code(db: Session, user: User, purpose: TokenPurpose) -> str:
    """Invalidate prior unused codes for purpose and create a fresh 6-digit code."""
    now = datetime.now(UTC)
    db.execute(
        update(OneTimeToken)
        .where(
            OneTimeToken.user_id == user.id,
            OneTimeToken.purpose == purpose,
            OneTimeToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    raw_code = generate_numeric_code(6)
    db.add(
        OneTimeToken(
            user_id=user.id,
            purpose=purpose,
            code_hash=hash_token(raw_code),
            expires_at=now + timedelta(minutes=TOKEN_EXPIRY_MINUTES),
        )
    )
    return raw_code


def _create_auth_tokens(db: Session, user: User, request: Request) -> TokenResponse:
    """Issue access + refresh JWTs and persist the refresh session."""
    access_delta = timedelta(minutes=settings.access_token_expire_minutes)
    refresh_delta = timedelta(days=settings.refresh_token_expire_days)

    access_token = create_token(
        subject=str(user.id),
        token_type="access",
        expires_delta=access_delta,
        extra_claims={"role": user.role.value},
    )
    refresh_token = create_token(
        subject=str(user.id),
        token_type="refresh",
        expires_delta=refresh_delta,
        extra_claims={"role": user.role.value},
    )

    ip_address = request.client.host if request.client else None
    raw_ua = request.headers.get("user-agent")
    db.add(
        UserSession(
            user_id=user.id,
            token_hash=hash_token(refresh_token),
            ip_address=ip_address,
            user_agent=raw_ua[:255] if raw_ua else None,
            expires_at=datetime.now(UTC) + refresh_delta,
        )
    )
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=int(access_delta.total_seconds()),
    )


@router.post("/register", response_model=MessageResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit("5/minute")
def register(
    request: Request,
    payload: RegisterRequest,
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Register a new PaySplit user and send an email verification code. Password must be at least 8 characters and contain at least 1 digit."""
    existing = db.execute(select(User).where(User.email == payload.email)).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    user = User(
        first_name=payload.first_name,
        last_name=payload.last_name,
        email=payload.email,
        password_hash=hash_password(payload.password),
    )
    db.add(user)
    db.flush()

    code = _issue_one_time_code(db, user, TokenPurpose.EMAIL_VERIFICATION)
    record_audit_log(
        db,
        action="auth.register",
        resource_type="user",
        resource_id=str(user.id),
        actor_user_id=user.id,
        request=request,
    )
    db.commit()

    verify_url = f"{settings.frontend_url.rstrip('/')}/verify-email?email={user.email}&code={code}"
    email_msg = build_welcome_verification_email(
        first_name=user.first_name,
        code=code,
        verify_url=verify_url,
        expires_minutes=TOKEN_EXPIRY_MINUTES,
    )
    _enqueue_email(user.email, email_msg.subject, email_msg.html, email_msg.text)

    return MessageResponse(message="Account created. Check your email for the verification code.")


@router.post("/verify-email", response_model=MessageResponse)
@limiter.limit("10/minute")
def verify_email(
    request: Request,
    payload: VerifyEmailRequest,
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Verify a user's email address using an unexpired one-time code."""
    user = db.execute(select(User).where(User.email == payload.email)).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired verification code.")

    if user.is_email_verified:
        return MessageResponse(message="Email is already verified.")

    now = datetime.now(UTC)
    token = db.execute(
        select(OneTimeToken).where(
            OneTimeToken.user_id == user.id,
            OneTimeToken.purpose == TokenPurpose.EMAIL_VERIFICATION,
            OneTimeToken.code_hash == hash_token(payload.code),
            OneTimeToken.used_at.is_(None),
        )
    ).scalar_one_or_none()

    if token is None or _ensure_utc(token.expires_at) < now:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired verification code.")

    token.used_at = now
    user.email_verified_at = now
    record_audit_log(
        db,
        action="auth.email_verified",
        resource_type="user",
        resource_id=str(user.id),
        actor_user_id=user.id,
        request=request,
    )
    db.commit()
    return MessageResponse(message="Email verified successfully.")


@router.post("/resend-verification", response_model=MessageResponse)
@limiter.limit("3/minute")
def resend_verification(
    request: Request,
    payload: ResendVerificationRequest,
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Resend an email verification code if the account exists and is unverified."""
    user = db.execute(select(User).where(User.email == payload.email)).scalar_one_or_none()
    if user is not None and not user.is_email_verified:
        code = _issue_one_time_code(db, user, TokenPurpose.EMAIL_VERIFICATION)
        record_audit_log(
            db,
            action="auth.resend_verification",
            resource_type="user",
            resource_id=str(user.id),
            actor_user_id=user.id,
            request=request,
        )
        db.commit()
        verify_url = f"{settings.frontend_url.rstrip('/')}/verify-email?email={user.email}&code={code}"
        email_msg = build_welcome_verification_email(
            first_name=user.first_name,
            code=code,
            verify_url=verify_url,
            expires_minutes=TOKEN_EXPIRY_MINUTES,
        )
        _enqueue_email(user.email, email_msg.subject, email_msg.html, email_msg.text)

    return MessageResponse(message="If an unverified account exists for that email, a new code has been sent.")


@router.post("/login", response_model=TokenResponse)
@limiter.limit("10/minute")
def login(
    request: Request,
    payload: LoginRequest,
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Authenticate a user via JSON email + password and issue JWT session tokens."""
    user = db.execute(select(User).where(User.email == payload.email)).scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        record_audit_log(
            db,
            action="auth.login_failed",
            resource_type="user",
            resource_id=str(user.id) if user else None,
            actor_user_id=user.id if user else None,
            request=request,
            metadata={"email": payload.email},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This account has been deactivated.",
        )

    tokens = _create_auth_tokens(db, user, request)
    record_audit_log(
        db,
        action="auth.login",
        resource_type="user",
        resource_id=str(user.id),
        actor_user_id=user.id,
        request=request,
    )
    db.commit()
    return tokens


@router.post("/refresh", response_model=TokenResponse)
def refresh_session(
    request: Request,
    payload: RefreshTokenRequest,
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Rotate a valid refresh token for a fresh access/refresh token pair."""
    try:
        claims = decode_token(payload.refresh_token)
    except jwt.PyJWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired refresh token.") from None

    if claims.get("type") != "refresh":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token type.")

    now = datetime.now(UTC)
    session = db.execute(
        select(UserSession).where(UserSession.token_hash == hash_token(payload.refresh_token))
    ).scalar_one_or_none()

    if session is None or session.revoked_at is not None or _ensure_utc(session.expires_at) < now:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh session is no longer active.")

    user = db.get(User, uuid.UUID(str(claims["sub"])))
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User account inactive.")

    session.revoked_at = now
    new_tokens = _create_auth_tokens(db, user, request)
    db.commit()
    return new_tokens


@router.post("/logout", response_model=MessageResponse)
def logout(
    request: Request,
    payload: LogoutRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Revoke the provided refresh session or all active sessions for the user."""
    now = datetime.now(UTC)
    if payload.logout_all:
        db.execute(
            update(UserSession)
            .where(UserSession.user_id == current_user.id, UserSession.revoked_at.is_(None))
            .values(revoked_at=now)
        )
    elif payload.refresh_token:
        db.execute(
            update(UserSession)
            .where(
                UserSession.user_id == current_user.id,
                UserSession.token_hash == hash_token(payload.refresh_token),
                UserSession.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )

    record_audit_log(
        db,
        action="auth.logout",
        resource_type="user",
        resource_id=str(current_user.id),
        actor_user_id=current_user.id,
        request=request,
        metadata={"logout_all": payload.logout_all},
    )
    db.commit()
    return MessageResponse(message="Logged out successfully.")


@router.post("/forgot-password", response_model=MessageResponse)
@limiter.limit("3/minute")
def forgot_password(
    request: Request,
    payload: ForgotPasswordRequest,
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Send a password-reset code via Resend if the email exists."""
    user = db.execute(select(User).where(User.email == payload.email)).scalar_one_or_none()
    if user is not None and user.is_active:
        code = _issue_one_time_code(db, user, TokenPurpose.PASSWORD_RESET)
        record_audit_log(
            db,
            action="auth.forgot_password",
            resource_type="user",
            resource_id=str(user.id),
            actor_user_id=user.id,
            request=request,
        )
        db.commit()
        reset_url = f"{settings.frontend_url.rstrip('/')}/reset-password?email={user.email}&code={code}"
        email_msg = build_password_reset_email(
            first_name=user.first_name,
            code=code,
            reset_url=reset_url,
            expires_minutes=TOKEN_EXPIRY_MINUTES,
        )
        _enqueue_email(user.email, email_msg.subject, email_msg.html, email_msg.text)

    return MessageResponse(message="If an account exists for that email, password reset instructions have been sent.")


@router.post("/reset-password", response_model=MessageResponse)
@limiter.limit("5/minute")
def reset_password(
    request: Request,
    payload: ResetPasswordRequest,
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Reset password using an unexpired reset code and revoke all existing sessions."""
    user = db.execute(select(User).where(User.email == payload.email)).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired reset code.")

    now = datetime.now(UTC)
    token = db.execute(
        select(OneTimeToken).where(
            OneTimeToken.user_id == user.id,
            OneTimeToken.purpose == TokenPurpose.PASSWORD_RESET,
            OneTimeToken.code_hash == hash_token(payload.code),
            OneTimeToken.used_at.is_(None),
        )
    ).scalar_one_or_none()

    if token is None or _ensure_utc(token.expires_at) < now:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired reset code.")

    token.used_at = now
    user.password_hash = hash_password(payload.new_password)

    # Revoke all active refresh sessions after password reset
    db.execute(
        update(UserSession)
        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    record_audit_log(
        db,
        action="auth.password_reset",
        resource_type="user",
        resource_id=str(user.id),
        actor_user_id=user.id,
        request=request,
    )
    db.commit()
    return MessageResponse(message="Password has been reset successfully.")
