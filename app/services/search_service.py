"""Read-only, parameterized PostgreSQL full-text search."""
from sqlalchemy import bindparam, func, literal_column, select, String, Integer
from sqlalchemy.orm import Session
from app.models import Tour, Destination
from app.schemas.search import TourSearchItem


def build_search_statement():
    query = func.websearch_to_tsquery(literal_column("'english'::regconfig"), bindparam('search_text', type_=String()))
    rank = func.ts_rank_cd(Tour.search_vector, query).label('relevance')
    return (select(Tour.id, Tour.tour_reference, Tour.title, Tour.category,
                   Tour.destination_id, Destination.name.label('destination_name'),
                   Destination.country, Tour.price, Tour.currency, Tour.duration_days,
                   Tour.start_date, Tour.end_date, Tour.available_seats, Tour.rating, rank)
            .join(Destination, Tour.destination_id == Destination.id)
            .where(Tour.is_active.is_(True), func.numnode(query) > 0,
                   func.querytree(query) != 'T', Tour.search_vector.bool_op('@@')(query))
            .order_by(rank.desc(), Tour.id.asc())
            .limit(bindparam('result_limit', type_=Integer())))


def search_tours(db: Session, query: str, limit: int) -> list[TourSearchItem]:
    if not 1 <= limit <= 100 or not query.strip() or len(query) > 200 or '\x00' in query:
        raise ValueError('Invalid search parameters')
    rows = db.execute(build_search_statement(), {'search_text': query, 'result_limit': limit}).mappings()
    return [TourSearchItem.model_validate(dict(row)) for row in rows]
