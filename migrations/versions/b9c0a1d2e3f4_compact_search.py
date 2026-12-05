"""Compact active-tour search projection, maintained in the same transaction."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import TSVECTOR

revision = 'b9c0a1d2e3f4'
down_revision = 'fd1dd3a0a97b'
branch_labels = None
depends_on = None


def upgrade():
    # Prevent concurrent tour writes during backfill and trigger installation.
    op.execute('LOCK TABLE public.tours IN SHARE ROW EXCLUSIVE MODE')
    op.create_table('tour_search',
        sa.Column('id', sa.BigInteger(), autoincrement=False, primary_key=True),
        sa.Column('search_vector', TSVECTOR(), nullable=False),
        sa.ForeignKeyConstraint(['id'], ['tours.id'], name='fk_tour_search_tour', ondelete='CASCADE', onupdate='CASCADE'))
    op.execute('INSERT INTO public.tour_search (id, search_vector) SELECT id, search_vector FROM public.tours WHERE is_active IS TRUE')
    op.create_index('ix_tour_search_vector', 'tour_search', ['search_vector'], postgresql_using='gin')
    op.execute('''CREATE FUNCTION public.sync_tour_search() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.is_active IS TRUE THEN
            INSERT INTO public.tour_search (id, search_vector) VALUES (NEW.id, NEW.search_vector)
            ON CONFLICT (id) DO UPDATE SET search_vector = EXCLUDED.search_vector
            WHERE tour_search.search_vector IS DISTINCT FROM EXCLUDED.search_vector;
        ELSE
            DELETE FROM public.tour_search WHERE id = NEW.id;
        END IF;
        RETURN NEW;
    END;
    $$''')
    op.execute('''CREATE TRIGGER trg_sync_tour_search AFTER INSERT OR UPDATE ON public.tours
        FOR EACH ROW EXECUTE FUNCTION public.sync_tour_search()''')
    op.execute('ANALYZE public.tour_search')


def downgrade():
    op.execute('DROP TRIGGER trg_sync_tour_search ON public.tours')
    op.execute('DROP FUNCTION public.sync_tour_search()')
    op.drop_table('tour_search')
