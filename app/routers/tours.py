"""Authenticated tour search endpoint."""
from typing import Annotated
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session
from app.database import get_db
from app.schemas.error import error_responses
from app.schemas.search import SearchResponse
from app.services.search_service import search_tours
from app.utils.dependencies import require_any_role
from app.utils.exceptions import AppError

router = APIRouter(prefix='/api/v1/tours', tags=['Tours'])


class InvalidSearchQuery(AppError):
    status_code = 422
    code = 'INVALID_SEARCH_QUERY'
    message = 'Search query must contain non-whitespace text and no null characters.'


@router.get('/search', response_model=SearchResponse,
            dependencies=[Depends(require_any_role)],
            responses=error_responses(401, 403, 422, 500),
            summary='Search active group tours',
            description='English full-text search over title, category and description. Supports quoted phrases and OR. Empty parsed queries and queries without an indexable positive term return no results. Results are ranked by relevance, then ascending tour ID. Cursor pagination will be added separately.')
def search(response: Response, db: Annotated[Session, Depends(get_db)],
           q: Annotated[str, Query(min_length=1, max_length=200, description='Search terms', examples=['beach Goa'])],
           limit: Annotated[int, Query(ge=1, le=100)] = 20) -> SearchResponse:
    query = q.strip()
    if not query or '\x00' in query:
        raise InvalidSearchQuery()
    results = search_tours(db, query, limit)
    response.headers['Cache-Control'] = 'no-store'
    return SearchResponse(query=query, limit=limit, returned_count=len(results), results=results)
