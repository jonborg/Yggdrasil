import json
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from sqlalchemy import create_engine

from .extensions import db
from .models import Attachment, Person

BACKUP_VERSION = 1
MAX_BACKUP_SIZE = 1024 * 1024 * 1024
MAX_MEDIA_SIZE = 128 * 1024 * 1024
MEDIA_NAME = re.compile(
    r"media/[a-f0-9]{32}\.(?:jpg|jpeg|png|gif|webp|pdf|docx)$"
)


def _database_path():
    database = db.engine.url.database
    if not database or database == ":memory:":
        raise ValueError("Backups require a file-based SQLite database.")
    return Path(database)


def create_backup(app):
    data_dir = Path(app.config["DATA_DIR"])
    temp_dir = Path(app.config["TEMP_DIR"])
    temp_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="backup-", dir=temp_dir) as work_dir:
        database_copy = Path(work_dir) / "database.sqlite3"
        with closing(sqlite3.connect(_database_path())) as source, closing(
            sqlite3.connect(database_copy)
        ) as target:
            with source, target:
                source.backup(target)
        manifest = {
            "format_version": BACKUP_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "people_count": Person.query.count(),
            "attachment_count": Attachment.query.count(),
        }
        output_path = temp_dir / f"backup-{uuid.uuid4().hex}.zip"
        try:
            with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.write(database_copy, "database.sqlite3")
                archive.writestr("manifest.json", json.dumps(manifest, indent=2))
                media_dir = data_dir / "media"
                for file_path in sorted(media_dir.iterdir()):
                    if file_path.is_file():
                        archive.write(file_path, f"media/{file_path.name}")
            if output_path.stat().st_size > MAX_BACKUP_SIZE:
                raise ValueError("The backup is too large to restore. Save a smaller backup.")
            return output_path
        except Exception:
            output_path.unlink(missing_ok=True)
            raise


def _read_manifest(archive):
    try:
        manifest = json.loads(archive.read("manifest.json"))
    except (KeyError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("This is not a valid Yggdrasil backup.") from error
    if not isinstance(manifest, dict) or manifest.get("format_version") != BACKUP_VERSION:
        raise ValueError("This backup was made by an unsupported Yggdrasil version.")
    return manifest


def validate_backup(backup_path):
    backup_path = Path(backup_path)
    if not backup_path.is_file() or backup_path.stat().st_size > MAX_BACKUP_SIZE:
        raise ValueError("The backup file is missing or too large.")
    with zipfile.ZipFile(backup_path) as archive:
        names = archive.namelist()
        if len(names) > 10002:
            raise ValueError("This backup contains too many files.")
        if len(names) != len(set(names)):
            raise ValueError("The backup contains duplicate file entries.")
        if "database.sqlite3" not in names or "manifest.json" not in names:
            raise ValueError("This is not a valid Yggdrasil backup.")
        total_size = 0
        for info in archive.infolist():
            path = PurePosixPath(info.filename)
            if path.is_absolute() or ".." in path.parts or "\\" in info.filename:
                raise ValueError("The backup contains an unsafe file path.")
            if info.is_dir():
                raise ValueError("The backup contains an unexpected folder.")
            if info.filename not in {"database.sqlite3", "manifest.json"} and not MEDIA_NAME.fullmatch(info.filename):
                raise ValueError("The backup contains an unsupported file.")
            if info.filename.startswith("media/") and info.file_size > MAX_MEDIA_SIZE:
                raise ValueError("An attachment in this backup is too large.")
            total_size += info.file_size
            if total_size > MAX_BACKUP_SIZE:
                raise ValueError("The expanded backup is too large.")
        manifest = _read_manifest(archive)
        damaged_member = archive.testzip()
        if damaged_member:
            raise ValueError(f"The backup file {damaged_member} is damaged.")
        with tempfile.TemporaryDirectory(prefix="check-") as work_dir:
            staged_db = Path(work_dir) / "database.sqlite3"
            staged_db.write_bytes(archive.read("database.sqlite3"))
            if staged_db.stat().st_size > MAX_BACKUP_SIZE:
                raise ValueError("The backup database is too large.")
            try:
                with closing(sqlite3.connect(staged_db)) as connection:
                    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
                    tables = {
                        row[0]
                        for row in connection.execute(
                            "SELECT name FROM sqlite_master WHERE type = 'table'"
                        )
                    }
                    schema_version = connection.execute(
                        "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
                    ).fetchone()[0]
                    person_columns = {
                        "id",
                        "first_name",
                        "middle_name",
                        "last_name",
                        "sex",
                        "birth_date",
                        "birth_place",
                        "death_date",
                        "death_place",
                        "notes",
                    }
                    if schema_version >= 2:
                        person_columns.update({"baptism_date", "baptism_place"})
                    required_columns = {
                        "person": person_columns,
                        "attachment": {
                            "id",
                            "person_id",
                            "category",
                            "label",
                            "original_name",
                            "stored_name",
                            "content_type",
                            "created_at",
                        },
                        "parent_child": {"parent_id", "child_id"},
                        "partnership": {"person_id", "partner_id"},
                        "import_batch": {"id", "source_name", "payload", "warnings", "created_at"},
                        "schema_migrations": {"version", "applied_at"},
                    }
                    if schema_version >= 2:
                        required_columns["marriage_event"] = {
                            "id",
                            "person_one_id",
                            "person_two_id",
                            "date",
                            "place",
                        }
                    if not set(required_columns).issubset(tables):
                        raise ValueError("The backup database is missing required tables.")
                    for table, expected_columns in required_columns.items():
                        columns = {
                            row[1]
                            for row in connection.execute(f"PRAGMA table_info({table})")
                        }
                        if not expected_columns.issubset(columns):
                            raise ValueError(f"The backup database has an incompatible {table} table.")
                    required_foreign_keys = {
                        ("attachment", "person_id", "person", "id"),
                        ("parent_child", "parent_id", "person", "id"),
                        ("parent_child", "child_id", "person", "id"),
                        ("partnership", "person_id", "person", "id"),
                        ("partnership", "partner_id", "person", "id"),
                    }
                    if schema_version >= 2:
                        required_foreign_keys.update(
                            {
                                (
                                    "marriage_event",
                                    "person_one_id",
                                    "partnership",
                                    "person_id",
                                ),
                                (
                                    "marriage_event",
                                    "person_two_id",
                                    "partnership",
                                    "partner_id",
                                ),
                            }
                        )
                    relationship_tables = (
                        "attachment",
                        "parent_child",
                        "partnership",
                    )
                    if schema_version >= 2:
                        relationship_tables += ("marriage_event",)
                    actual_foreign_keys = {
                        (table, row[3], row[2], row[4])
                        for table in relationship_tables
                        for row in connection.execute(f"PRAGMA foreign_key_list({table})")
                    }
                    if not required_foreign_keys.issubset(actual_foreign_keys):
                        raise ValueError("The backup database has incompatible relationship tables.")
                    if connection.execute("PRAGMA foreign_key_check").fetchall():
                        raise ValueError("The backup database contains broken family or attachment links.")
                    people_count = connection.execute("SELECT COUNT(*) FROM person").fetchone()[0]
                    attachment_names = {
                        row[0]
                        for row in connection.execute("SELECT stored_name FROM attachment")
                    }
            except sqlite3.DatabaseError as error:
                raise ValueError("The backup database could not be opened.") from error
            required_tables = {"person", "attachment", "parent_child", "partnership"}
            if schema_version >= 2:
                required_tables.add("marriage_event")
            if integrity != "ok" or not required_tables.issubset(tables):
                raise ValueError("The backup database is incomplete or damaged.")
            from .migrations import MIGRATIONS

            if schema_version < 1 or schema_version > max(MIGRATIONS):
                raise ValueError("The backup database schema is incompatible with this version.")
            if not isinstance(manifest.get("people_count"), int) or not isinstance(
                manifest.get("attachment_count"), int
            ):
                raise ValueError("The backup summary is incomplete.")
            if people_count != manifest["people_count"] or len(attachment_names) != manifest["attachment_count"]:
                raise ValueError("The backup summary does not match its database.")
            packaged_media = {
                PurePosixPath(name).name for name in names if name.startswith("media/")
            }
            if not attachment_names.issubset(packaged_media):
                raise ValueError("The backup is missing one or more attached files.")
    return manifest


def restore_backup(app, backup_path):
    manifest = validate_backup(backup_path)
    data_dir = Path(app.config["DATA_DIR"])
    media_dir = Path(app.config["MEDIA_DIR"])
    database_path = _database_path()
    with tempfile.TemporaryDirectory(prefix="restore-", dir=data_dir) as work_dir:
        work_dir = Path(work_dir)
        staged_media = work_dir / "media"
        staged_media.mkdir()
        staged_db = work_dir / "database.sqlite3"
        with zipfile.ZipFile(backup_path) as archive:
            staged_db.write_bytes(archive.read("database.sqlite3"))
            for info in archive.infolist():
                if info.filename.startswith("media/"):
                    destination = staged_media / PurePosixPath(info.filename).name
                    destination.write_bytes(archive.read(info))
        from .migrations import upgrade_schema

        staged_engine = create_engine(f"sqlite:///{staged_db.as_posix()}")
        try:
            upgrade_schema(staged_engine)
        finally:
            staged_engine.dispose()

        old_media = data_dir / f".media-old-{uuid.uuid4().hex}"
        db.session.remove()
        db.engine.dispose()
        media_moved = False
        try:
            if media_dir.exists():
                os.replace(media_dir, old_media)
                media_moved = True
            os.replace(staged_media, media_dir)
            with closing(sqlite3.connect(staged_db)) as source, closing(
                sqlite3.connect(database_path)
            ) as target:
                source.backup(target)
        except (OSError, sqlite3.DatabaseError):
            if media_dir.exists():
                shutil.rmtree(media_dir, ignore_errors=True)
            if media_moved and old_media.exists():
                os.replace(old_media, media_dir)
            raise
        finally:
            db.engine.dispose()
        if old_media.exists():
            shutil.rmtree(old_media, ignore_errors=True)
    return manifest
