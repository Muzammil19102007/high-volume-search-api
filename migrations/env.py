import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import make_url

from app.config import get_settings
from app.database import Base
import app.models

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def get_database_url():
    settings = get_settings()
    target = os.getenv("MIGRATION_TARGET", "development")

    if target == "test":
        test_url = os.getenv("TEST_DATABASE_URL")

        if not test_url:
            raise RuntimeError("TEST_DATABASE_URL is missing")

        url = make_url(test_url)

        if url.database != "travel_search_test":
            raise RuntimeError("Unsafe test database")

        return url

    if target != "development":
        raise RuntimeError("Invalid migration target")

    url = settings.database_url

    if url.database != "travel_search":
        raise RuntimeError("Unexpected development database")

    return url


def run_migrations_offline():
    context.configure(
        url=get_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    connectable = create_engine(
        get_database_url(),
        poolclass=pool.NullPool,
    )

    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
            )

            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()