from sqlalchemy import text

from .extensions import db


def _create_initial_schema():
    db.create_all()


MIGRATIONS = {
    1: _create_initial_schema,
}


def upgrade_schema():
    with db.engine.begin() as connection:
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
        MIGRATIONS[version]()
        with db.engine.begin() as connection:
            connection.execute(
                text("INSERT INTO schema_migrations (version) VALUES (:version)"),
                {"version": version},
            )
