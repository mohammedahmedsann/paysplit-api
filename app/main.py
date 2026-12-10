from fastapi import FastAPI
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.api.routes.admin import router as admin_router
from app.api.routes.auth import router as auth_router
from app.api.routes.beneficiaries import router as beneficiaries_router
from app.api.routes.dashboard import router as dashboard_router
from app.api.routes.health import router as health_router
from app.api.routes.kyc import router as kyc_router
from app.api.routes.notifications import router as notifications_router
from app.api.routes.salary_account import router as salary_account_router
from app.api.routes.splits import router as splits_router
from app.api.routes.transactions import router as transactions_router
from app.api.routes.users import router as users_router
from app.api.routes.wallets import router as wallets_router
from app.api.routes.webhooks import router as webhooks_router
from app.core.config import settings
from app.core.rate_limit import limiter


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    application = FastAPI(
        title=settings.app_name,
        debug=settings.debug,
        version="0.1.0",
    )

    application.state.limiter = limiter
    application.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

    application.include_router(health_router, prefix=settings.api_v1_prefix)
    application.include_router(auth_router, prefix=settings.api_v1_prefix)
    application.include_router(users_router, prefix=settings.api_v1_prefix)
    application.include_router(kyc_router, prefix=settings.api_v1_prefix)
    application.include_router(salary_account_router, prefix=settings.api_v1_prefix)
    application.include_router(wallets_router, prefix=settings.api_v1_prefix)
    application.include_router(beneficiaries_router, prefix=settings.api_v1_prefix)
    application.include_router(splits_router, prefix=settings.api_v1_prefix)
    application.include_router(dashboard_router, prefix=settings.api_v1_prefix)
    application.include_router(transactions_router, prefix=settings.api_v1_prefix)
    application.include_router(notifications_router, prefix=settings.api_v1_prefix)
    application.include_router(admin_router, prefix=settings.api_v1_prefix)
    application.include_router(webhooks_router, prefix=settings.api_v1_prefix)

    @application.get("/", tags=["root"])
    def read_root() -> dict[str, str]:
        return {"message": f"Welcome to {settings.app_name}"}

    return application


app = create_app()
