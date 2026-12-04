from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.destination import Destination


SEARCH_VECTOR_SQL = (
    "setweight(to_tsvector('english', coalesce(title, '')), 'A') || "
    "setweight(to_tsvector('english', coalesce(category, '')), 'B') || "
    "setweight(to_tsvector('english', coalesce(description, '')), 'C')"
)


class Tour(Base):
    __tablename__ = "tours"

    __table_args__ = (
        UniqueConstraint(
            "tour_reference",
            name="uq_tours_tour_reference",
        ),

        # Price constraints
        CheckConstraint(
            "price > 0",
            name="ck_tours_price_positive",
        ),
        CheckConstraint(
            "price <> 'NaN'::numeric AND price <> 'Infinity'::numeric",
            name="ck_tours_price_finite",
        ),
        CheckConstraint(
            "currency = 'INR'",
            name="ck_tours_currency_inr",
        ),

        # Duration and date constraints
        CheckConstraint(
            "duration_days > 0",
            name="ck_tours_duration_positive",
        ),
        CheckConstraint(
            "end_date >= start_date",
            name="ck_tours_dates_valid",
        ),
        CheckConstraint(
            "end_date - start_date + 1 = duration_days",
            name="ck_tours_duration_matches_dates",
        ),

        # Rating constraint
        CheckConstraint(
            "rating >= 0 AND rating <= 5",
            name="ck_tours_rating_range",
        ),

        # Seat constraints
        CheckConstraint(
            "group_capacity > 0",
            name="ck_tours_capacity_positive",
        ),
        CheckConstraint(
            "available_seats >= 0 AND available_seats <= group_capacity",
            name="ck_tours_seats_in_range",
        ),

        # Text constraints
        CheckConstraint(
            r"tour_reference ~ '\S' AND tour_reference = btrim(tour_reference)",
            name="ck_tours_reference_not_blank",
        ),
        CheckConstraint(
            r"title ~ '\S'",
            name="ck_tours_title_not_blank",
        ),
        CheckConstraint(
            r"category ~ '\S'",
            name="ck_tours_category_not_blank",
        ),

        # Search and pagination indexes
        Index(
            "ix_tours_search_vector",
            "search_vector",
            postgresql_using="gin",
        ),
        Index(
            "ix_tours_active_search_vector",
            "search_vector",
            postgresql_using="gin",
            postgresql_where=text("is_active IS TRUE"),
        ),
        Index("ix_tours_price_id", "price", "id"),
        Index("ix_tours_start_date_id", "start_date", "id"),
        Index("ix_tours_rating_id", "rating", "id"),
        Index("ix_tours_duration_id", "duration_days", "id"),
        Index(
            "ix_tours_destination_id_start_date_id",
            "destination_id",
            "start_date",
            "id",
        ),
        Index(
            "ix_tours_category_price_id",
            "category",
            "price",
            "id",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, Identity(), primary_key=True
    )

    tour_reference: Mapped[str] = mapped_column(String(32))

    destination_id: Mapped[int] = mapped_column(
        ForeignKey(
            "destinations.id",
            ondelete="RESTRICT",
            name="fk_tours_destination_id_destinations",
        )
    )

    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(50))

    price: Mapped[Decimal] = mapped_column(Numeric(10, 2))

    currency: Mapped[str] = mapped_column(
        String(3), server_default="INR"
    )

    duration_days: Mapped[int] = mapped_column(Integer)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)

    group_capacity: Mapped[int] = mapped_column(Integer)
    available_seats: Mapped[int] = mapped_column(Integer)

    rating: Mapped[Decimal] = mapped_column(
        Numeric(2, 1), server_default=text("0")
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean, server_default=true()
    )

    search_vector: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(SEARCH_VECTOR_SQL, persisted=True),
        deferred=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    destination: Mapped["Destination"] = relationship(
        back_populates="tours"
    )