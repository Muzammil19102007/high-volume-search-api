"""Public search response; monetary values retain decimal precision."""
from datetime import date
from decimal import Decimal
from pydantic import BaseModel, Field


class TourSearchItem(BaseModel):
    id: int
    tour_reference: str
    title: str
    category: str
    destination_id: int
    destination_name: str
    country: str
    price: Decimal
    currency: str
    duration_days: int
    start_date: date
    end_date: date
    available_seats: int
    rating: Decimal
    relevance: float = Field(ge=0)


class SearchResponse(BaseModel):
    query: str
    limit: int
    returned_count: int
    results: list[TourSearchItem]
