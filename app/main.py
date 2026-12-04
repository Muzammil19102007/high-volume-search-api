import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import get_settings
from app.database import engine
from app.routers import auth, health, tours
from app.utils.exceptions import register_exception_handlers

settings = get_settings()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    problem = settings.jwt_secret_problem()
    if problem:
        logger.warning(
            "Authentication is not fully configured: %s "
            "Login and protected endpoints will return errors until this is fixed.",
            problem,
        )
    yield
    engine.dispose()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    debug=False,  # Never expose traceback responses, even if DEBUG is set.
    description="Search API for a boutique group-tour travel agency.",
    lifespan=lifespan,
)

register_exception_handlers(app)

app.include_router(health.router)
app.include_router(auth.router)

app.include_router(tours.router)
