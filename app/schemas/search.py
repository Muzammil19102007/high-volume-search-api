"""Public search response; monetary values retain decimal precision."""
from datetime import date
from decimal import Decimal
from pydantic import BaseModel, Field, field_validator, model_validator
from typing import Literal

SortOrder = Literal["relevance", "price_asc", "price_desc", "rating_desc", "duration_asc", "duration_desc", "start_date_asc", "start_date_desc"]


class SearchFilters(BaseModel):
    destination: str | None = Field(None, max_length=120)
    country: str | None = Field(None, max_length=80)
    category: str | None = Field(None, max_length=50)
    min_price: Decimal | None = Field(None, ge=0, max_digits=10, decimal_places=2, allow_inf_nan=False)
    max_price: Decimal | None = Field(None, ge=0, max_digits=10, decimal_places=2, allow_inf_nan=False)
    min_duration: int | None = Field(None, ge=1, le=2147483647)
    max_duration: int | None = Field(None, ge=1, le=2147483647)
    start_date_from: date | None = None
    start_date_to: date | None = None
    min_rating: Decimal | None = Field(None, ge=0, le=5, decimal_places=1, allow_inf_nan=False)
    min_available_seats: int | None = Field(None, ge=0, le=2147483647)
    sort: SortOrder = "relevance"

    @field_validator("destination", "country", "category")
    @classmethod
    def clean_text(cls, value):
        if value is not None:
            value = value.strip()
            if not value or "\x00" in value:
                raise ValueError("Filter must contain non-whitespace text and no null characters")
        return value

    @model_validator(mode="after")
    def check_ranges(self):
        if self.min_price is not None and self.max_price is not None:
           if self.min_price > self.max_price:
              raise ValueError("Minimum must not exceed maximum")

        if self.min_duration is not None and self.max_duration is not None:
           if self.min_duration > self.max_duration:
              raise ValueError("Minimum must not exceed maximum")

        if self.start_date_from is not None and self.start_date_to is not None:
            if self.start_date_from > self.start_date_to:
              raise ValueError("Minimum must not exceed maximum")

        return self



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
    has_more: bool = False
    next_cursor: str | None = None
