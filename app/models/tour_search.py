"""Transactionally maintained projection of active tour search vectors."""
from sqlalchemy import BigInteger, ForeignKey, Index
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base


class TourSearch(Base):
    __tablename__ = 'tour_search'
    __table_args__ = (Index('ix_tour_search_vector', 'search_vector', postgresql_using='gin'),)
    id: Mapped[int] = mapped_column(BigInteger, ForeignKey('tours.id', ondelete='CASCADE', onupdate='CASCADE', name='fk_tour_search_tour'), primary_key=True, autoincrement=False)
    search_vector: Mapped[str] = mapped_column(TSVECTOR, nullable=False)
