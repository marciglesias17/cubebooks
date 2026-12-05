"""Bring the DB schema up to date: ``python -m app.db.migrate``.

Meant to run on every start (``docker compose up``) before the API and the
worker. Idempotent, and safe when two starts overlap (MySQL advisory lock).

- Empty DB, or DB with ``alembic_version``: ``alembic upgrade head``.
- App tables but no ``alembic_version`` (DB created by the ``create_all`` of old
  versions): create the missing tables (never drops anything); if no columns
  are missing, stamp it as ``head``; otherwise exit with an error listing them.
- At the end, warn (WARNING, never fails) about real DB/model differences.

Exit code 0 when all went well, 1 otherwise.
"""

import asyncio
import logging
import sys
import time
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

import app.db.models  # noqa: F401  (populates Base.metadata)
from alembic import command
from app.core.config import get_infra
from app.db.base import Base

log = logging.getLogger("cubebooks.migrate")

WAIT_SECONDS = 90
LOCK_NAME = "cubebooks_migrate"
LOCK_SECONDS = 120
BACKEND_DIR = Path(__file__).resolve().parents[2]


class MigrateError(Exception):
    """Expected failure: the message is shown and the exit code is 1."""


def alembic_config(url: str) -> Config:
    # No .ini file, so env.py does not reconfigure logging.
    cfg = Config()
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


# --------------------------------------------------------------------------
# DB <-> models comparison
# --------------------------------------------------------------------------


def _flatten(diffs: list) -> list[tuple]:
    out: list[tuple] = []
    for d in diffs:
        if isinstance(d, list):  # modify_*: list of tuples
            out.extend(d)
        else:
            out.append(d)
    return out


def _compare(sync_conn) -> list[tuple]:
    ctx = MigrationContext.configure(sync_conn, opts={"compare_type": True})
    return _flatten(compare_metadata(ctx, Base.metadata))


def _is_noise(diff: tuple, dialect: str) -> bool:
    """Differences MySQL introduces by itself that are not a real problem."""
    kind = diff[0]
    if dialect != "mysql":
        return False
    if kind in ("modify_type", "modify_default"):
        # GUID BINARY(16)/CHAR(32), non-native Enum VARCHAR, Boolean TINYINT(1),
        # JSON, DATETIME(n)...: the inspector reports them differently even
        # when the column is exactly what the model creates.
        return True
    if kind in ("add_index", "remove_index", "add_constraint", "remove_constraint"):
        # MySQL creates indexes on its own for FKs; only declared-but-missing
        # ones matter (reported as add_*).
        return kind.startswith("remove_")
    return False


def describe(diff: tuple) -> str:
    kind = diff[0]
    if kind == "add_table":
        return f"missing table {diff[1].name}"
    if kind == "remove_table":
        return f"extra table {diff[1].name} (not in the models)"
    if kind == "add_column":
        return f"missing column {diff[2]}.{diff[3].name}"
    if kind == "remove_column":
        return f"extra column {diff[2]}.{diff[3].name} (not in the models)"
    if kind in ("add_index", "remove_index"):
        idx = diff[1]
        verb = "missing" if kind == "add_index" else "extra"
        return f"{verb} index {idx.name} on {getattr(idx.table, 'name', '?')}"
    if kind in ("add_fk", "remove_fk"):
        fk = diff[1]
        verb = "missing" if kind == "add_fk" else "extra"
        table = getattr(fk.table, "name", None) or fk.parent.name
        cols = ",".join(c.name for c in fk.columns) if kind == "add_fk" else ",".join(fk.constrained_columns)
        target = fk.referred_table.name if kind == "add_fk" else fk.referred_table
        return f"{verb} foreign key {table}({cols}) -> {target}"
    if kind in ("add_constraint", "remove_constraint"):
        c = diff[1]
        verb = "missing" if kind.startswith("add") else "extra"
        return f"{verb} constraint {getattr(c, 'name', None) or c!r} on {getattr(c.table, 'name', '?')}"
    if kind == "modify_nullable":
        return f"{diff[2]}.{diff[3]}: nullable differs (DB={diff[5]}, model={diff[6]})"
    if kind == "modify_type":
        return f"{diff[2]}.{diff[3]}: type differs (DB={diff[5]}, model={diff[6]})"
    return repr(diff)


async def real_diffs(conn: AsyncConnection) -> list[tuple]:
    dialect = conn.dialect.name
    return [d for d in await conn.run_sync(_compare) if not _is_noise(d, dialect)]


# --------------------------------------------------------------------------
# Steps
# --------------------------------------------------------------------------


async def wait_for_db(url: str) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    attempt = 0
    while True:
        attempt += 1
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            if attempt > 1:
                log.info("DB available.")
            return
        except Exception as exc:  # noqa: BLE001 - any connection failure
            if time.monotonic() >= deadline:
                raise MigrateError(
                    f"The DB did not respond after {WAIT_SECONDS} s: {type(exc).__name__}: {exc}"
                ) from exc
            if attempt == 1 or attempt % 5 == 0:
                log.info("Waiting for the DB (%s)...", type(exc).__name__)
            await asyncio.sleep(2)
        finally:
            await engine.dispose()


def _state(sync_conn) -> tuple[set[str], str | None]:
    """App tables present and current revision (None if there is none)."""
    tables = set(inspect(sync_conn).get_table_names())
    revision = None
    if "alembic_version" in tables:
        revision = sync_conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        tables.discard("alembic_version")
    return tables, revision


async def migrate(url: str) -> None:
    cfg = alembic_config(url)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as lock_conn:
            dialect = lock_conn.dialect.name
            if dialect == "mysql":
                got = (
                    await lock_conn.execute(
                        text("SELECT GET_LOCK(:n, :t)"), {"n": LOCK_NAME, "t": LOCK_SECONDS}
                    )
                ).scalar()
                if got != 1:
                    raise MigrateError(f"Another migration has held the lock for more than {LOCK_SECONDS} s.")
            try:
                await _migrate_locked(cfg, engine, dialect)
            finally:
                if dialect == "mysql":
                    await lock_conn.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": LOCK_NAME})
    finally:
        await engine.dispose()


# alembic's env.py calls asyncio.run, hence asyncio.to_thread for every command.
async def _migrate_locked(cfg: Config, engine, dialect: str) -> None:
    async with engine.connect() as conn:
        tables, revision = await conn.run_sync(_state)

    if revision is not None:
        log.info("Current revision %s: applying pending migrations.", revision)
        await asyncio.to_thread(command.upgrade, cfg, "head")
    elif not tables:
        log.info("Empty DB: creating the schema with the migrations.")
        await asyncio.to_thread(command.upgrade, cfg, "head")
    else:
        await _adopt_unversioned(cfg, engine, tables)

    async with engine.connect() as conn:
        _, revision = await conn.run_sync(_state)
        diffs = await real_diffs(conn)
    log.info("Schema at revision %s.", revision)
    for d in diffs:
        log.warning("Difference between the DB and the models: %s", describe(d))


async def _adopt_unversioned(cfg: Config, engine, tables: set[str]) -> None:
    log.info("DB with %d tables but no alembic_version: adopting it.", len(tables))
    missing_tables = set(Base.metadata.tables) - tables
    if missing_tables:
        log.info("Creating missing tables: %s.", ", ".join(sorted(missing_tables)))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)  # only creates, never drops
    async with engine.connect() as conn:
        diffs = await real_diffs(conn)
    missing_cols = [d for d in diffs if d[0] == "add_column"]
    if missing_cols:
        lines = "\n".join(f"  - {describe(d)}" for d in missing_cols)
        raise MigrateError(
            "The DB has no alembic_version and is missing columns; it is not stamped as up to date.\n"
            f"{lines}\n"
            "Add those columns by hand (ALTER TABLE) and start again."
        )
    await asyncio.to_thread(command.stamp, cfg, "head")
    log.info("DB stamped as head (only tables were missing).")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="[migrate] %(levelname)s %(message)s", stream=sys.stdout)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    url = get_infra().database_url
    try:
        asyncio.run(wait_for_db(url))
        asyncio.run(migrate(url))
    except MigrateError as exc:
        log.error("%s", exc)
        return 1
    except Exception:  # noqa: BLE001
        log.exception("The migration failed")
        return 1
    log.info("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
