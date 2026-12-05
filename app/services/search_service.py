"""Read-only, parameterized PostgreSQL full-text search."""
from sqlalchemy import bindparam, func, literal_column, select, String, Integer, or_, and_, cast
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import REAL
from app.models import Tour, Destination, TourSearch
from app.schemas.search import TourSearchItem, SearchFilters


def build_search_statement(filters: SearchFilters | None = None, after=None):
    filters = filters or SearchFilters.model_validate({})
    query = func.websearch_to_tsquery(literal_column("'english'::regconfig"), bindparam('search_text', type_=String()))
    compact = filters.sort == 'relevance' and not any(
        value is not None for key, value in filters.model_dump().items() if key != 'sort'
    )
    source = TourSearch if compact else Tour
    rank = func.ts_rank_cd(source.search_vector, query).label('relevance')
    # Filter and rank narrow candidate rows before fetching page details.
    statement = select(source.id.label('tour_id'), rank).where(
        func.numnode(query) > 0, func.querytree(query) != 'T',
        source.search_vector.bool_op('@@')(query))
    if not compact:
        statement = statement.where(Tour.is_active.is_(True))
    destinations = select(Destination.id)
    for column, value in ((Destination.name, filters.destination), (Destination.country, filters.country)):
        if value is not None:
            destinations = destinations.where(func.lower(column) == func.lower(value))
    if filters.destination is not None or filters.country is not None:
        # Keep destination matching separate from the full-text index scan.
        matching_destinations = destinations.cte('matching_destinations').prefix_with('MATERIALIZED')
        destination_match = (select(literal_column('1'))
                             .select_from(matching_destinations)
                             .where(matching_destinations.c.id == Tour.destination_id)
                             .correlate(Tour).offset(0).exists())
        statement = statement.where(destination_match)
    if filters.category is not None:
        statement = statement.where(func.lower(Tour.category) == func.lower(filters.category))
    for column, value, lower in ((Tour.price, filters.min_price, True), (Tour.price, filters.max_price, False), (Tour.duration_days, filters.min_duration, True), (Tour.duration_days, filters.max_duration, False), (Tour.start_date, filters.start_date_from, True), (Tour.start_date, filters.start_date_to, False), (Tour.rating, filters.min_rating, True), (Tour.available_seats, filters.min_available_seats, True)):
        if value is not None:
            statement = statement.where(column >= value if lower else column <= value)
    column = {"relevance": rank, "price_asc": Tour.price, "price_desc": Tour.price,
              "rating_desc": Tour.rating, "duration_asc": Tour.duration_days,
              "duration_desc": Tour.duration_days, "start_date_asc": Tour.start_date,
              "start_date_desc": Tour.start_date}[filters.sort]
    descending = filters.sort == 'relevance' or filters.sort.endswith('_desc')
    if after is not None:
        value, ident = after
        # PostgreSQL rank is float4; compare at the same precision as the sort key.
        if filters.sort == 'relevance':
            value = cast(value, REAL)
        statement = statement.where(or_(column < value if descending else column > value,
                                        and_(column == value, source.id > ident)))
    if filters.sort != 'relevance':
        statement = statement.add_columns(column.label('sort_key'))

    page = (statement
            .order_by(column.desc() if descending else column.asc(), source.id.asc())
            .limit(bindparam("result_limit", type_=Integer()))
            .cte('search_page').prefix_with('MATERIALIZED'))
    sort_key = page.c.relevance if filters.sort == 'relevance' else page.c.sort_key
    return (select(Tour.id, Tour.tour_reference, Tour.title, Tour.category,
                   Tour.destination_id, Destination.name.label('destination_name'),
                   Destination.country, Tour.price, Tour.currency, Tour.duration_days,
                   Tour.start_date, Tour.end_date, Tour.available_seats, Tour.rating,
                   page.c.relevance)
            .select_from(page).join(Tour, Tour.id == page.c.tour_id)
            .join(Destination, Tour.destination_id == Destination.id)
            .order_by(sort_key.desc() if descending else sort_key.asc(), Tour.id.asc()))



def search_tours(db: Session, query: str, limit: int, filters: SearchFilters | None = None, *, after=None, lookahead=False) -> list[TourSearchItem]:
    if not 1 <= limit <= 100 or not query.strip() or len(query) > 200 or '\x00' in query:
        raise ValueError('Invalid search parameters')
    rows = db.execute(build_search_statement(filters, after), {'search_text': query, 'result_limit': limit + int(lookahead)}).mappings()
    return [TourSearchItem.model_validate(dict(row)) for row in rows]
