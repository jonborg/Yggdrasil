import io
import json
import sqlite3
import zipfile

from yggdrasil import create_app
from yggdrasil.extensions import db
from yggdrasil.models import Attachment, Person
from yggdrasil.storage import validate_backup


def make_client(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "DATA_DIR": tmp_path,
            "SECRET_KEY": "test-key",
        }
    )
    return app, app.test_client()


def add_person(client, name, **details):
    response = client.post(
        "/people",
        data={"first_name": name, **details},
        follow_redirects=False,
    )
    assert response.status_code == 302
    return int(response.headers["Location"].rsplit("/", 1)[1])


def test_app_rejects_nonlocal_hosts_and_missing_csrf(tmp_path):
    app = create_app({"DATA_DIR": tmp_path, "SECRET_KEY": "test-key"})
    client = app.test_client()

    assert client.get("/", headers={"Host": "family.example"}).status_code == 403
    response = client.post("/people", data={"first_name": "No token"})

    assert response.status_code == 400


def test_parent_cycles_are_rejected(tmp_path):
    app, client = make_client(tmp_path)
    parent_id = add_person(client, "Parent")
    child_id = add_person(client, "Child")

    client.post(
        f"/people/{child_id}/relationships",
        data={"relative_id": parent_id, "kind": "parent"},
    )
    response = client.post(
        f"/people/{parent_id}/relationships",
        data={"relative_id": child_id, "kind": "parent"},
        follow_redirects=True,
    )

    assert b"family-tree loop" in response.data
    with app.app_context():
        parent = db.session.get(Person, parent_id)
        child = db.session.get(Person, child_id)
        assert parent in child.parents
        assert child not in parent.parents


def test_family_relationship_can_be_removed(tmp_path):
    app, client = make_client(tmp_path)
    parent_id = add_person(client, "Parent")
    child_id = add_person(client, "Child")
    client.post(
        f"/people/{child_id}/relationships",
        data={"relative_id": parent_id, "kind": "parent"},
    )

    response = client.post(
        f"/people/{child_id}/relationships/remove",
        data={"relative_id": parent_id, "kind": "parent"},
    )

    assert response.status_code == 302
    with app.app_context():
        parent = db.session.get(Person, parent_id)
        child = db.session.get(Person, child_id)
        assert parent not in child.parents


def test_tree_displays_thirty_generations(tmp_path):
    app, client = make_client(tmp_path)
    with app.app_context():
        child = Person(first_name="Generation 1")
        db.session.add(child)
        db.session.flush()
        current = child
        for generation in range(2, 31):
            parent = Person(first_name=f"Generation {generation}")
            db.session.add(parent)
            db.session.flush()
            current.parents.append(parent)
            current = parent
        db.session.commit()
        child_id = child.id

    response = client.get(f"/people/{child_id}/tree?generations=30")
    assert response.status_code == 200
    assert b"Generation 30" in response.data
    assert b"30th generation" in response.data
    assert client.get(f"/people/{child_id}/tree?generations=31").status_code == 400


def test_gedcom_import_waits_for_confirmation_and_links_people(tmp_path):
    app, client = make_client(tmp_path)
    existing_id = add_person(client, "Ada", last_name="Lovelace")
    contents = b"""0 HEAD
1 SOUR Yggdrasil
0 @I1@ INDI
1 NAME Ada /Lovelace/
1 BIRT
2 DATE 10 DEC 1815
2 PLAC London
0 @I2@ INDI
1 NAME Charles /Babbage/
0 @I3@ INDI
1 NAME Byron /Lovelace/
0 @F1@ FAM
1 HUSB @I1@
1 WIFE @I2@
1 CHIL @I3@
0 TRLR
"""
    response = client.post(
        "/import",
        data={"gedcom_file": (io.BytesIO(contents), "family.ged")},
        follow_redirects=False,
    )
    assert response.status_code == 302
    preview_url = response.headers["Location"]
    with app.app_context():
        assert Person.query.count() == 1
    preview = client.get(preview_url)
    assert b"Review family.ged" in preview.data
    batch_id = preview_url.split("batch=")[1]
    client.post(
        f"/import/{batch_id}/confirm",
        data={
            "map_@I1@": str(existing_id),
            "map_@I2@": "new",
            "map_@I3@": "new",
        },
    )

    with app.app_context():
        assert Person.query.count() == 3
        ada = db.session.get(Person, existing_id)
        charles = Person.query.filter_by(first_name="Charles").one()
        byron = Person.query.filter_by(first_name="Byron").one()
        assert ada.birth_date == "10 DEC 1815"
        assert charles in ada.partners or charles in ada.partnered_by
        assert ada in byron.parents


def test_gedcom_import_does_not_suggest_matching_conflicting_birth_dates(tmp_path):
    app, client = make_client(tmp_path)
    add_person(client, "Robin", last_name="Smith", birth_date="1910")
    contents = b"""0 @I1@ INDI
1 NAME Robin /Smith/
1 BIRT
2 DATE 1950
0 TRLR
"""

    response = client.post(
        "/import",
        data={"gedcom_file": (io.BytesIO(contents), "tree.ged")},
    )
    preview = client.get(response.headers["Location"])

    assert b'<option value="new" selected>' in preview.data
    with app.app_context():
        assert Person.query.count() == 1


def test_attachment_upload_and_backup_restore(tmp_path):
    app, client = make_client(tmp_path)
    person_id = add_person(client, "Grace", last_name="Hopper")
    response = client.post(
        f"/people/{person_id}/attachments",
        data={
            "category": "profile",
            "label": "Family portrait",
            "file": (io.BytesIO(b"\x89PNG\r\n\x1a\nportrait"), "portrait.png"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 302
    with app.app_context():
        attachment = Attachment.query.one()
        attachment_id = attachment.id
        stored_name = attachment.stored_name
    assert client.get(f"/attachments/{attachment_id}").data.startswith(b"\x89PNG")

    backup_response = client.post("/backup")
    assert backup_response.status_code == 200
    backup_data = backup_response.data
    with zipfile.ZipFile(io.BytesIO(backup_data)) as archive:
        assert "database.sqlite3" in archive.namelist()
        assert f"media/{stored_name}" in archive.namelist()
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["people_count"] == 1
        assert manifest["attachment_count"] == 1

    client.post(f"/people/{person_id}/delete", data={"confirm": "yes"})
    assert client.get(f"/people/{person_id}").status_code == 404
    preview = client.post(
        "/restore/preview",
        data={"backup_file": (io.BytesIO(backup_data), "yggdrasil-backup.zip")},
        content_type="multipart/form-data",
    )
    assert preview.status_code == 200
    assert b"Replace the current family tree?" in preview.data
    restored = client.post("/restore/confirm")
    assert restored.status_code == 302
    assert client.get(f"/people/{person_id}").status_code == 200
    assert client.get(f"/attachments/{attachment_id}").data.startswith(b"\x89PNG")


def test_backup_with_incompatible_schema_is_rejected(tmp_path):
    database_path = tmp_path / "incompatible.sqlite3"
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE person (id INTEGER PRIMARY KEY);
            CREATE TABLE attachment (id INTEGER PRIMARY KEY);
            CREATE TABLE parent_child (parent_id INTEGER, child_id INTEGER);
            CREATE TABLE partnership (person_id INTEGER, partner_id INTEGER);
            CREATE TABLE import_batch (id TEXT, source_name TEXT, payload TEXT, warnings TEXT, created_at TEXT);
            CREATE TABLE schema_migrations (version INTEGER, applied_at TEXT);
            INSERT INTO schema_migrations VALUES (1, CURRENT_TIMESTAMP);
            """
        )
    backup_path = tmp_path / "incompatible.zip"
    with zipfile.ZipFile(backup_path, "w") as archive:
        archive.write(database_path, "database.sqlite3")
        archive.writestr(
            "manifest.json",
            json.dumps({"format_version": 1, "people_count": 0, "attachment_count": 0}),
        )

    try:
        validate_backup(backup_path)
    except ValueError as error:
        assert "incompatible person table" in str(error)
    else:
        raise AssertionError("An incompatible database schema was accepted.")


def test_docx_upload_is_kept_as_a_download(tmp_path):
    app, client = make_client(tmp_path)
    person_id = add_person(client, "Mary", last_name="Anning")
    document = io.BytesIO()
    with zipfile.ZipFile(document, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
    document.seek(0)

    response = client.post(
        f"/people/{person_id}/attachments",
        data={
            "category": "birth_certificate",
            "file": (document, "birth-certificate.docx"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 302
    with app.app_context():
        attachment = Attachment.query.one()
        attachment_id = attachment.id
    download = client.get(f"/attachments/{attachment_id}")
    assert download.status_code == 200
    assert download.mimetype == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert download.headers["Content-Disposition"].startswith("attachment;")


def test_invalid_pdf_is_not_saved(tmp_path):
    app, client = make_client(tmp_path)
    person_id = add_person(client, "Isabella")
    response = client.post(
        f"/people/{person_id}/attachments",
        data={
            "category": "birth_certificate",
            "file": (io.BytesIO(b"not a PDF"), "certificate.pdf"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )

    assert b"does not match its file type" in response.data
    with app.app_context():
        assert Attachment.query.count() == 0


def test_certificate_scan_can_be_saved_as_an_image(tmp_path):
    app, client = make_client(tmp_path)
    person_id = add_person(client, "Amelia")
    response = client.post(
        f"/people/{person_id}/attachments",
        data={
            "category": "birth_certificate",
            "label": "Scanned original",
            "file": (io.BytesIO(b"\x89PNG\r\n\x1a\ncertificate scan"), "certificate.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    with app.app_context():
        attachment = Attachment.query.one()
        assert attachment.category == "birth_certificate"
        assert attachment.content_type == "image/png"
