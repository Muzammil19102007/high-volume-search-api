"""Authenticated tour search endpoint."""
from typing import Annotated
from datetime import date
from decimal import Decimal
from pydantic import ValidationError
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session
from app.database import get_db
from app.schemas.error import error_responses
from app.schemas.search import SearchResponse, SearchFilters, SortOrder
from app.services.search_service import search_tours
from app.utils.dependencies import require_any_role
from app.utils.exceptions import AppError

router = APIRouter(prefix='/api/v1/tours', tags=['Tours'])


class InvalidSearchQuery(AppError):
    status_code = 422
    code = 'INVALID_SEARCH_QUERY'
    message = 'Search query must contain non-whitespace text and no null characters.'


class InvalidFilters(AppError):
    status_code = 422
    code = 'INVALID_SEARCH_FILTERS'
    message = 'Search filters are invalid or minimum exceeds maximum.'


def parse_filters(
    destination: Annotated[str | None, Query(max_length=120)] = None,
    country: Annotated[str | None, Query(max_length=80)] = None,
    category: Annotated[str | None, Query(max_length=50)] = None,
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
    min_duration: int | None = None,
    max_duration: int | None = None,
    start_date_from: date | None = None,
    start_date_to: date | None = None,
    min_rating: Decimal | None = None,
    min_available_seats: int | None = None,
    sort: SortOrder = 'relevance',
) -> SearchFilters:
    try:
        return SearchFilters(**locals())
    except ValidationError:
        raise InvalidFilters() from None


@router.get('/search', response_model=SearchResponse,
            dependencies=[Depends(require_any_role)],
            responses=error_responses(401, 403, 422, 500),
            summary='Search active group tours',
            description='English full-text search over title, category and description. Supports quoted phrases and OR. Empty parsed queries and queries without an indexable positive term return no results. Supports exact case-insensitive destination, country and category filters, inclusive numeric and departure-date ranges, and eight sorting options. Ties use ascending tour ID. Cursor pagination will be added separately.')
def search(response: Response, db: Annotated[Session, Depends(get_db)],
           q: Annotated[str, Query(min_length=1, max_length=200, description='Search terms', examples=['beach Goa'])],
           filters: Annotated[SearchFilters, Depends(parse_filters)],
           limit: Annotated[int, Query(ge=1, le=100)] = 20) -> SearchResponse:
    query = q.strip()
    if not query or '\x00' in query:
        raise InvalidSearchQuery()
    results = search_tours(db, query, limit, filters)
    response.headers['Cache-Control'] = 'no-store'
    return SearchResponse(query=query, limit=limit, returned_count=len(results), results=results)
