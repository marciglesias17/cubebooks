"""Alembic environment. Uses the async engine URL from infra settings,
converted to its sync driver for migrations."""

import asyncio
from logging.config import fileConfig

from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

import app.db.models  # noqa: F401  (populate metadata)
from alembic import context
from app.core.config import get_infra
from app.db.base import GUID, Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

config.set_main_option("sqlalchemy.url", get_infra().database_url)
target_metadata = Base.metadata


def render_item(type_, obj, autogen_context):
    """Write the GUID column type as ``GUID()`` with its import, not as the
    unimportable ``app.db.base.GUID(length=32)`` autogenerate would emit."""
    if type_ == "type" and isinstance(obj, GUID):
        autogen_context.imports.add("from app.db.base import GUID")
        return "GUID()"
    return False


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        render_item=render_item,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection, target_metadata=target_metadata, render_item=render_item
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
