from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Identity,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.tour import Tour


class Destination(Base):
    __tablename__ = "destinations"

    __table_args__ = (
        UniqueConstraint(
            "country",
            "name",
            name="uq_destinations_country_name",
        ),
        CheckConstraint(
            "btrim(name) <> '' AND btrim(country) <> '' AND btrim(region) <> ''",
            name="ck_destinations_text_not_blank",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, Identity(), primary_key=True
    )

    name: Mapped[str] = mapped_column(String(120))
    country: Mapped[str] = mapped_column(String(80))
    region: Mapped[str] = mapped_column(String(80))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    tours: Mapped[list["Tour"]] = relationship(
        back_populates="destination",
        passive_deletes="all",
    )