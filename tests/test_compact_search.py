"""Projection synchronization and exact ranking parity on the guarded test DB."""
from sqlalchemy import text
from app.schemas.search import SearchFilters
from app.services.search_service import search_tours
from tests.test_search import search_data


def test_projection_lifecycle(session_factory, search_data):
    word, ids = search_data
    with session_factory() as db:
        def projected(i):
            return db.execute(text('SELECT search_vector::text FROM tour_search WHERE id=:id'), {'id': i}).scalar_one_or_none()
        assert projected(ids[0]) is not None
        assert projected(ids[3]) is None
        db.execute(text('UPDATE tours SET is_active=false WHERE id=:id'), {'id': ids[0]})
        assert projected(ids[0]) is None
        db.execute(text('UPDATE tours SET is_active=true, title=:title WHERE id=:id'), {'id': ids[0], 'title': 'uniquechangedword'})
        assert 'uniquechangedword' in projected(ids[0])
        db.execute(text('DELETE FROM tours WHERE id=:id'), {'id': ids[0]})
        assert projected(ids[0]) is None
        db.rollback()
        assert projected(ids[0]) is not None


def test_compact_rank_and_cursor_parity(session_factory, search_data):
    word, ids = search_data
    with session_factory() as db:
        compact = search_tours(db, word, 100)
        original = search_tours(db, word, 100, SearchFilters.model_validate({}))
        assert compact == original
        first = search_tours(db, word, 1)
        rest = search_tours(db, word, 100, after=(first[0].relevance, first[0].id))
        assert first + rest == compact
