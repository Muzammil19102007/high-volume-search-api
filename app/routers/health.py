from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.schemas.health import HealthResponse
from app.services.health_service import check_database

router = APIRouter(tags=["Health"])


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Service and database health check",
    responses={
        503: {
            "model": HealthResponse,
            "description": "Database unreachable"
        }
    },
)
def health(
    response: Response,
    db: Session = Depends(get_db)
) -> HealthResponse:

    db_ok = check_database(db)

    if not db_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status="ok" if db_ok else "degraded",
        database="up" if db_ok else "down",
        version=get_settings().app_version,
    )