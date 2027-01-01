from sqlalchemy import inspect, text

from .extensions import db
from .models import MarriageEvent


def _create_initial_schema(engine=None):
    db.metadata.create_all(bind=engine or db.engine)


def _add_event_schema(engine=None):
    engine = engine or db.engine
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("person")
    }
    with engine.begin() as connection:
        if "baptism_date" not in columns:
            connection.execute(
                text(
                    "ALTER TABLE person ADD COLUMN baptism_date "
                    "VARCHAR(80) NOT NULL DEFAULT ''"
                )
            )
        if "baptism_place" not in columns:
            connection.execute(
                text(
                    "ALTER TABLE person ADD COLUMN baptism_place "
                    "VARCHAR(240) NOT NULL DEFAULT ''"
                )
            )
    db.metadata.create_all(bind=engine, tables=[MarriageEvent.__table__])


MIGRATIONS = {
    1: _create_initial_schema,
    2: _add_event_schema,
}


def upgrade_schema(engine=None):
    engine = engine or db.engine
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
        )
        current = connection.execute(
            text("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
        ).scalar_one()

    latest = max(MIGRATIONS)
    if current > latest:
        raise RuntimeError(
            "The database was created by a newer version of Yggdrasil. "
            "Update the application before opening this family tree."
        )
    for version in range(current + 1, latest + 1):
        MIGRATIONS[version](engine)
        with engine.begin() as connection:
            connection.execute(
                text("INSERT INTO schema_migrations (version) VALUES (:version)"),
                {"version": version},
            )
