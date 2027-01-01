import io
import json
import re
import shutil
import sqlite3
import unicodedata
import uuid
import zipfile
from datetime import date
from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from sqlalchemy import and_, or_, select
from werkzeug.utils import secure_filename

from .dates import date_input_value, display_date, normalize_date_input, parse_full_date
from .extensions import db
from .gedcom import parse_gedcom
from .models import (
    Attachment,
    ImportBatch,
    MarriageEvent,
    Person,
    parent_child,
    partnership,
)
from .storage import create_backup, restore_backup, validate_backup

bp = Blueprint("main", __name__)

DOCUMENT_CATEGORIES = {
    "profile": "Profile photo",
    "identification_card": "Identification card photo",
    "birth_certificate": "Birth certificate",
    "baptism_certificate": "Baptism certificate",
    "marriage_certificate": "Marriage certificate",
    "death_certificate": "Death certificate",
    "other": "Other document",
}
IMAGE_TYPES = {
    ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
    ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    ".png": ("image/png", b"\x89PNG\r\n\x1a\n"),
    ".gif": ("image/gif", b"GIF8"),
    ".webp": ("image/webp", b"RIFF"),
}
DOCUMENT_TYPES = {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
MAX_ATTACHMENT_SIZE = 128 * 1024 * 1024
MAX_GEDCOM_SIZE = 128 * 1024 * 1024
PEOPLE_PER_PAGE = 50
PERSON_SUGGESTION_LIMIT = 10
STORED_NAME_RE = re.compile(r"[a-f0-9]{32}\.(?:jpg|jpeg|png|gif|webp|pdf|docx)$")
MONTH_NUMBERS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}
PERSON_FIELDS = (
    "first_name",
    "middle_name",
    "last_name",
    "sex",
    "birth_date",
    "birth_place",
    "baptism_date",
    "baptism_place",
    "death_date",
    "death_place",
    "notes",
)
FIELD_LIMITS = {
    "first_name": 120,
    "middle_name": 120,
    "last_name": 120,
    "sex": 20,
    "birth_date": 80,
    "birth_place": 240,
    "baptism_date": 80,
    "baptism_place": 240,
    "death_date": 80,
    "death_place": 240,
    "notes": 10_000,
}
DATE_FIELDS = {"birth_date", "baptism_date", "death_date"}


def _person_values(form, existing=None):
    values = {}
    for field in PERSON_FIELDS:
        if field in DATE_FIELDS:
            submitted = (form.get(field) or "").strip()
            existing_value = getattr(existing, field) if existing is not None else ""
            if (
                existing_value
                and not submitted
                and not date_input_value(existing_value)
                and form.get(f"clear_{field}") != "yes"
            ):
                value = existing_value
            else:
                value = normalize_date_input(submitted)
        else:
            value = (form.get(field) or "").strip()
        if field == "first_name" and not value:
            raise ValueError("First name is required.")
        if len(value) > FIELD_LIMITS[field]:
            raise ValueError(
                f"{field.replace('_', ' ').capitalize()} must be "
                f"{FIELD_LIMITS[field]} characters or fewer."
            )
        values[field] = value
    if existing is not None:
        for field, value in values.items():
            setattr(existing, field, value)
        return existing
    return Person(**values)


def _marriage_values(form, existing=None):
    submitted_date = (form.get("date") or "").strip()
    existing_date = existing.date if existing is not None else ""
    if (
        existing_date
        and not submitted_date
        and not date_input_value(existing_date)
        and form.get("clear_date") != "yes"
    ):
        event_date = existing_date
    else:
        event_date = normalize_date_input(submitted_date)
    place = (form.get("place") or "").strip()
    if len(place) > 240:
        raise ValueError("Wedding place must be 240 characters or fewer.")
    if not event_date and not place:
        raise ValueError("Enter a wedding date or place.")
    return event_date, place


@bp.app_template_filter("date_input")
def date_input_filter(value):
    return date_input_value(value)


@bp.app_template_filter("display_date")
def display_date_filter(value):
    return display_date(value)


def _all_partners(person):
    return sorted(
        {partner.id: partner for partner in person.partners + person.partnered_by}.values(),
        key=lambda item: (item.last_name.casefold(), item.first_name.casefold()),
    )


def _birth_date_sort_key(value):
    text = (value or "").strip().upper()
    if not text:
        return None
    parsed = parse_full_date(text)
    if parsed:
        return parsed.year, parsed.month, parsed.day

    year = month = day = None

    match = re.search(r"(?<!\d)(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?!\d)", text)
    if match:
        year, month, day = map(int, match.groups())
    else:
        match = re.search(
            r"\b(\d{1,2})\s+([A-Z]{3,9})\s+(\d{3,4})\b", text
        )
        if match:
            day = int(match.group(1))
            month = MONTH_NUMBERS.get(match.group(2)[:3])
            year = int(match.group(3))
        else:
            match = re.search(r"\b([A-Z]{3,9})\s+(\d{3,4})\b", text)
            if match and match.group(1)[:3] in MONTH_NUMBERS:
                month = MONTH_NUMBERS[match.group(1)[:3]]
                year = int(match.group(2))

    if year is None:
        match = re.search(r"(?<!\d)(\d{3,4})(?!\d)", text)
        if not match:
            return None
        year = int(match.group(1))
    if month is None:
        month = 1
    if day is None:
        day = 1
    try:
        date(year, month, day)
    except ValueError:
        month, day = 1, 1
    return year, month, day


def _sort_people_by_birth_date(people, descending=False):
    dated = []
    undated = []
    for person in people:
        birth_date = _birth_date_sort_key(person.birth_date)
        if birth_date is None:
            undated.append(person)
        else:
            dated.append((birth_date, person))
    dated.sort(
        key=lambda item: (item[0], item[1].full_name.casefold()),
        reverse=descending,
    )
    undated.sort(key=lambda person: person.full_name.casefold())
    return [person for _, person in dated] + undated


def _tree_generations(person, direction, generation_limit):
    generations = [[person]]
    visited = {person.id}
    frontier = [person]
    while frontier and len(generations) < generation_limit:
        next_generation = []
        for member in frontier:
            relatives = member.parents if direction == "ancestors" else member.children
            for relative in sorted(
                relatives, key=lambda relative: relative.full_name.casefold()
            ):
                if relative.id not in visited:
                    visited.add(relative.id)
                    next_generation.append(relative)
        if not next_generation:
            break
        generations.append(next_generation)
        frontier = next_generation
    return generations


def _would_create_parent_cycle(parent, child):
    pending = [child]
    visited = set()
    while pending:
        current = pending.pop()
        if current.id in visited:
            continue
        if current.id == parent.id:
            return True
        visited.add(current.id)
        pending.extend(current.children)
    return False


def _attachment_path(attachment):
    if not STORED_NAME_RE.fullmatch(attachment.stored_name):
        abort(500, "The attachment has an invalid storage name.")
    return current_app.config["MEDIA_DIR"] / attachment.stored_name


def _remove_files(paths):
    failed = []
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            failed.append(path.name)
    return failed


def _validate_upload(upload, category):
    if not upload or not upload.filename:
        raise ValueError("Choose a file first.")
    original_name = Path(upload.filename.replace("\\", "/")).name
    safe_name = secure_filename(original_name)
    if not safe_name:
        raise ValueError("The selected file has an invalid name.")
    extension = Path(safe_name).suffix.lower()
    content = upload.stream.read(MAX_ATTACHMENT_SIZE + 1)
    if len(content) > MAX_ATTACHMENT_SIZE:
        raise ValueError("Files must be 128 MB or smaller.")
    if not content:
        raise ValueError("The selected file is empty.")

    if extension in IMAGE_TYPES:
        content_type, signature = IMAGE_TYPES[extension]
        if not content.startswith(signature):
            raise ValueError("The image file does not match its file type.")
        if extension == ".webp" and content[8:12] != b"WEBP":
            raise ValueError("The image file does not match its file type.")
    elif extension in DOCUMENT_TYPES:
        if category == "profile":
            raise ValueError("Choose an image file for a profile photo.")
        if category == "identification_card":
            raise ValueError("Choose an image file for an identification card photo.")
        content_type = DOCUMENT_TYPES[extension]
        if extension == ".pdf" and not content.startswith(b"%PDF-"):
            raise ValueError("The PDF file does not match its file type.")
        if extension == ".docx":
            try:
                with zipfile.ZipFile(io.BytesIO(content)) as archive:
                    if "[Content_Types].xml" not in archive.namelist() or "word/document.xml" not in archive.namelist():
                        raise ValueError("The Word document is not a valid DOCX file.")
            except zipfile.BadZipFile as error:
                raise ValueError("The Word document is not a valid DOCX file.") from error
    else:
        raise ValueError("Use a JPG, PNG, GIF, or WEBP image, or a PDF or DOCX document.")
    return safe_name, content_type, content


def _normalize_person_search(value):
    return "".join(
        character
        for character in unicodedata.normalize("NFKD", value).casefold()
        if character.isalnum()
    )


def _matching_people_by_name(people, search):
    normalized_search_terms = []
    for term in search.split():
        normalized_term = _normalize_person_search(term)
        if normalized_term:
            normalized_search_terms.append(normalized_term)
    return [
        person
        for person in people
        if normalized_search_terms
        and all(
            any(
                term in _normalize_person_search(name_part)
                for name_part in (
                    person.first_name,
                    person.middle_name,
                    person.last_name,
                )
            )
            for term in normalized_search_terms
        )
    ]


@bp.get("/people/suggestions")
def person_suggestions():
    search = (request.args.get("q") or "").strip()
    if not search:
        return jsonify(suggestions=[], total=0)
    people = _matching_people_by_name(Person.query.all(), search)
    exclude_id = request.args.get("exclude_id", type=int)
    if exclude_id is not None:
        people = [person for person in people if person.id != exclude_id]
    people.sort(key=lambda person: person.full_name.casefold())
    suggestions = [
        {
            "id": person.id,
            "name": person.full_name,
            "url": url_for("main.person_detail", person_id=person.id),
        }
        for person in people[:PERSON_SUGGESTION_LIMIT]
    ]
    return jsonify(suggestions=suggestions, total=len(people))


@bp.get("/")
def home():
    search = (request.args.get("q") or "").strip()
    sort_by = request.args.get("sort", "name")
    direction = request.args.get("direction", "asc")
    try:
        page = int(request.args.get("page", "1"))
    except ValueError:
        abort(400, "Choose a valid page.")
    if sort_by not in {"name", "birth_date"}:
        abort(400, "Choose alphabetical or date-of-birth sorting.")
    if direction not in {"asc", "desc"}:
        abort(400, "Choose ascending or descending order.")
    if page < 1:
        abort(400, "Choose a valid page.")

    people = Person.query.all()
    if search:
        people = _matching_people_by_name(people, search)
    matching_total = len(people)
    pages = max(1, (matching_total + PEOPLE_PER_PAGE - 1) // PEOPLE_PER_PAGE)
    if page > pages:
        abort(404, "Page does not exist.")

    if sort_by == "name":
        people.sort(
            key=lambda person: person.full_name.casefold(),
            reverse=direction == "desc",
        )
    else:
        people = _sort_people_by_birth_date(
            people, descending=direction == "desc"
        )
    start = (page - 1) * PEOPLE_PER_PAGE
    people = people[start : start + PEOPLE_PER_PAGE]
    total = Person.query.count()
    return render_template(
        "home.html",
        people=people,
        total=total,
        matching_total=matching_total,
        search=search,
        sort_by=sort_by,
        direction=direction,
        page=page,
        pages=pages,
        first_person=start + 1,
        last_person=start + len(people),
    )


@bp.post("/people")
def create_person():
    try:
        person = _person_values(request.form)
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("main.home"))
    db.session.add(person)
    db.session.commit()
    flash(f"{person.full_name} was added.", "success")
    return redirect(url_for("main.person_detail", person_id=person.id))


@bp.get("/people/<int:person_id>")
def person_detail(person_id):
    person = db.get_or_404(Person, person_id)
    relatives = [
        relative
        for relative in Person.query.filter(Person.id != person.id).all()
    ]
    relatives.sort(key=lambda relative: relative.full_name.casefold())
    parent_ids = [parent.id for parent in person.parents]
    siblings = (
        Person.query.join(parent_child, Person.id == parent_child.c.child_id)
        .filter(parent_child.c.parent_id.in_(parent_ids), Person.id != person.id)
        .distinct()
        .all()
        if parent_ids
        else []
    )
    siblings = _sort_people_by_birth_date(siblings)
    children = _sort_people_by_birth_date(person.children)
    partners = _all_partners(person)
    marriages_by_partner = {partner.id: [] for partner in partners}
    if marriages_by_partner:
        events = MarriageEvent.query.filter(
            or_(
                MarriageEvent.person_one_id == person.id,
                MarriageEvent.person_two_id == person.id,
            )
        ).order_by(MarriageEvent.id).all()
        for event in events:
            partner_id = (
                event.person_two_id
                if event.person_one_id == person.id
                else event.person_one_id
            )
            if partner_id in marriages_by_partner:
                marriages_by_partner[partner_id].append(event)
    return render_template(
        "person.html",
        person=person,
        relatives=relatives,
        siblings=siblings,
        children=children,
        partners=partners,
        marriages_by_partner=marriages_by_partner,
        categories=DOCUMENT_CATEGORIES,
    )


@bp.post("/people/<int:person_id>/edit")
def edit_person(person_id):
    person = db.get_or_404(Person, person_id)
    try:
        _person_values(request.form, person)
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("main.person_detail", person_id=person.id))
    db.session.commit()
    flash("Family member details saved.", "success")
    return redirect(url_for("main.person_detail", person_id=person.id))


@bp.post("/people/<int:person_id>/partners/<int:partner_id>/marriages")
def add_marriage_event(person_id, partner_id):
    person = db.get_or_404(Person, person_id)
    partner = db.get_or_404(Person, partner_id)
    if partner not in _all_partners(person):
        abort(404)
    try:
        event_date, place = _marriage_values(request.form)
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("main.person_detail", person_id=person.id))
    first_id, second_id = sorted((person.id, partner.id))
    db.session.add(
        MarriageEvent(
            person_one_id=first_id,
            person_two_id=second_id,
            date=event_date,
            place=place,
        )
    )
    db.session.commit()
    flash(f"Wedding details with {partner.full_name} were added.", "success")
    return redirect(url_for("main.person_detail", person_id=person.id))


@bp.post("/marriages/<int:event_id>/edit")
def edit_marriage_event(event_id):
    event = db.get_or_404(MarriageEvent, event_id)
    person = db.get_or_404(Person, request.form.get("person_id", type=int))
    if person.id not in {event.person_one_id, event.person_two_id}:
        abort(404)
    try:
        event_date, place = _marriage_values(request.form, event)
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("main.person_detail", person_id=person.id))
    event.date = event_date
    event.place = place
    db.session.commit()
    flash("Wedding details saved.", "success")
    return redirect(url_for("main.person_detail", person_id=person.id))


@bp.post("/marriages/<int:event_id>/delete")
def delete_marriage_event(event_id):
    event = db.get_or_404(MarriageEvent, event_id)
    person = db.get_or_404(Person, request.form.get("person_id", type=int))
    if person.id not in {event.person_one_id, event.person_two_id}:
        abort(404)
    db.session.delete(event)
    db.session.commit()
    flash("Wedding details were removed.", "success")
    return redirect(url_for("main.person_detail", person_id=person.id))


@bp.post("/people/<int:person_id>/relationships")
def add_relationship(person_id):
    person = db.get_or_404(Person, person_id)
    relative = db.get_or_404(Person, request.form.get("relative_id", type=int))
    kind = request.form.get("kind")
    if person.id == relative.id:
        flash("A person cannot be their own relative.", "error")
        return redirect(url_for("main.person_detail", person_id=person.id))

    if kind == "parent":
        parent, child = relative, person
        if parent in child.parents:
            flash("That parent relationship already exists.", "error")
            return redirect(url_for("main.person_detail", person_id=person.id))
        if _would_create_parent_cycle(parent, child):
            flash("That relationship would create a family-tree loop.", "error")
            return redirect(url_for("main.person_detail", person_id=person.id))
        child.parents.append(parent)
    elif kind == "child":
        parent, child = person, relative
        if parent in child.parents:
            flash("That child relationship already exists.", "error")
            return redirect(url_for("main.person_detail", person_id=person.id))
        if _would_create_parent_cycle(parent, child):
            flash("That relationship would create a family-tree loop.", "error")
            return redirect(url_for("main.person_detail", person_id=person.id))
        parent.children.append(child)
    elif kind == "partner":
        if relative in _all_partners(person):
            flash("That partner relationship already exists.", "error")
            return redirect(url_for("main.person_detail", person_id=person.id))
        first_id, second_id = sorted((person.id, relative.id))
        db.session.execute(
            partnership.insert().values(person_id=first_id, partner_id=second_id)
        )
    else:
        abort(400)

    db.session.commit()
    flash(f"{relative.full_name} was connected to {person.full_name}.", "success")
    return redirect(url_for("main.person_detail", person_id=person.id))


@bp.post("/people/<int:person_id>/relationships/remove")
def remove_relationship(person_id):
    person = db.get_or_404(Person, person_id)
    relative = db.get_or_404(Person, request.form.get("relative_id", type=int))
    kind = request.form.get("kind")
    if kind == "parent" and relative in person.parents:
        person.parents.remove(relative)
    elif kind == "child" and relative in person.children:
        person.children.remove(relative)
    elif kind == "partner" and relative in _all_partners(person):
        first_id, second_id = sorted((person.id, relative.id))
        db.session.execute(
            MarriageEvent.__table__.delete().where(
                and_(
                    MarriageEvent.person_one_id == first_id,
                    MarriageEvent.person_two_id == second_id,
                )
            )
        )
        db.session.execute(
            partnership.delete().where(
                partnership.c.person_id == first_id,
                partnership.c.partner_id == second_id,
            )
        )
    else:
        abort(404)
    db.session.commit()
    flash(f"The relationship with {relative.full_name} was removed.", "success")
    return redirect(url_for("main.person_detail", person_id=person.id))


@bp.post("/people/<int:person_id>/delete")
def delete_person(person_id):
    if request.form.get("confirm") != "yes":
        abort(400, "Confirm that you want to remove this family member.")
    person = db.get_or_404(Person, person_id)
    attachment_paths = [_attachment_path(item) for item in person.attachments]
    db.session.execute(
        parent_child.delete().where(
            or_(parent_child.c.parent_id == person.id, parent_child.c.child_id == person.id)
        )
    )
    db.session.execute(
        MarriageEvent.__table__.delete().where(
            or_(
                MarriageEvent.person_one_id == person.id,
                MarriageEvent.person_two_id == person.id,
            )
        )
    )
    db.session.execute(
        partnership.delete().where(
            or_(partnership.c.person_id == person.id, partnership.c.partner_id == person.id)
        )
    )
    db.session.delete(person)
    db.session.commit()
    flash(f"{person.full_name} was removed.", "success")
    if _remove_files(attachment_paths):
        flash("The family member was removed, but some attached files could not be deleted.", "warning")
    return redirect(url_for("main.home"))


@bp.get("/people/<int:person_id>/tree")
def ancestor_tree(person_id):
    person = db.get_or_404(Person, person_id)
    direction = request.args.get("direction", "ancestors")
    if direction not in {"ancestors", "descendants"}:
        abort(400, "Choose ancestors or descendants.")
    try:
        generation_limit = int(request.args.get("generations", "5"))
    except ValueError:
        abort(400, "Generations must be a number from 1 to 30.")
    if not 1 <= generation_limit <= 30:
        abort(400, "Choose between 1 and 30 generations.")

    generations = _tree_generations(person, direction, generation_limit)
    included_ids = {member.id for generation in generations for member in generation}
    partners = _all_partners(person)
    partner_ids = {partner.id for partner in partners}
    siblings = sorted(
        {
            sibling.id: sibling
            for parent in person.parents
            for sibling in parent.children
            if sibling.id != person.id
            and sibling.id not in included_ids
            and sibling.id not in partner_ids
        }.values(),
        key=lambda member: member.full_name.casefold(),
    )
    partners_to_add = [
        partner for partner in partners if partner.id not in included_ids
    ]
    generations[0] = [person, *siblings, *partners_to_add]

    if request.args.get("view") == "list":
        return render_template(
            "tree.html",
            person=person,
            generations=generations,
            generation_limit=generation_limit,
            direction=direction,
        )

    chart_members = {
        member.id: (member, generation_index)
        for generation_index, generation in enumerate(generations)
        for member in generation
    }
    chart_member_ids = set(chart_members)
    parent_edges = sorted(
        {
            (parent.id, member.id)
            for member, _ in chart_members.values()
            for parent in member.parents
            if parent.id in chart_member_ids
        }
    )
    partner_edges = sorted(
        {
            tuple(sorted((member.id, partner.id)))
            for member, _ in chart_members.values()
            for partner in member.partners + member.partnered_by
            if partner.id in chart_member_ids
        }
    )
    chart_data = {
        "direction": direction,
        "generationLimit": generation_limit,
        "generations": [
            [member.id for member in generation] for generation in generations
        ],
        "rootId": person.id,
        "siblings": [sibling.id for sibling in siblings],
        "partners": sorted(partner_ids),
        "nodes": [
            {
                "id": member.id,
                "name": member.full_name,
                "birth": display_date(member.birth_date) if member.birth_date else "",
                "death": display_date(member.death_date) if member.death_date else "",
                "photoUrl": (
                    url_for(
                        "main.get_attachment",
                        attachment_id=member.profile_image.id,
                    )
                    if member.profile_image
                    else ""
                ),
                "generation": generation_index,
            }
            for member, generation_index in chart_members.values()
        ],
        "parentEdges": [list(edge) for edge in parent_edges],
        "partnerEdges": [list(edge) for edge in partner_edges],
    }
    return render_template(
        "pedigree_chart.html",
        person=person,
        generation_limit=generation_limit,
        direction=direction,
        chart_data=chart_data,
    )


@bp.post("/people/<int:person_id>/attachments")
def add_attachment(person_id):
    person = db.get_or_404(Person, person_id)
    category = request.form.get("category", "")
    if category not in DOCUMENT_CATEGORIES:
        abort(400)
    try:
        original_name, content_type, content = _validate_upload(request.files.get("file"), category)
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("main.person_detail", person_id=person.id))
    label = (request.form.get("label") or "").strip() or DOCUMENT_CATEGORIES[category]
    if len(label) > 160:
        flash("The file label must be 160 characters or fewer.", "error")
        return redirect(url_for("main.person_detail", person_id=person.id))
    stored_name = f"{uuid.uuid4().hex}{Path(original_name).suffix.lower()}"
    destination = current_app.config["MEDIA_DIR"] / stored_name
    destination.write_bytes(content)
    attachment = Attachment(
        person=person,
        category=category,
        label=label[:160],
        original_name=original_name[:255],
        stored_name=stored_name,
        content_type=content_type,
    )
    db.session.add(attachment)
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        destination.unlink(missing_ok=True)
        raise
    flash(f"{attachment.label} was saved.", "success")
    return redirect(url_for("main.person_detail", person_id=person.id))


@bp.get("/attachments/<int:attachment_id>")
def get_attachment(attachment_id):
    attachment = db.get_or_404(Attachment, attachment_id)
    file_path = _attachment_path(attachment)
    if not file_path.is_file():
        abort(404)
    inline = attachment.content_type.startswith("image/") or attachment.content_type == "application/pdf"
    return send_file(
        file_path,
        mimetype=attachment.content_type,
        as_attachment=not inline,
        download_name=attachment.original_name,
    )


@bp.post("/attachments/<int:attachment_id>/delete")
def delete_attachment(attachment_id):
    attachment = db.get_or_404(Attachment, attachment_id)
    person_id = attachment.person_id
    file_path = _attachment_path(attachment)
    db.session.delete(attachment)
    db.session.commit()
    if _remove_files([file_path]):
        flash("The file record was removed, but its local file could not be deleted.", "warning")
    else:
        flash("The file was removed.", "success")
    return redirect(url_for("main.person_detail", person_id=person_id))


@bp.route("/import", methods=["GET", "POST"])
def import_gedcom():
    if request.method == "GET":
        batch_id = request.args.get("batch")
        batch = db.session.get(ImportBatch, batch_id) if batch_id else None
        if batch is None:
            return render_template("import.html", batch=None)
        payload = json.loads(batch.payload)
        people = payload["people"]
        existing = Person.query.all()
        for imported in people:
            imported["matches"] = [
                candidate
                for candidate in existing
                if candidate.full_name.casefold() == _imported_name(imported).casefold()
            ]
            has_conflicting_birth_date = (
                len(imported["matches"]) == 1
                and imported["birth_date"]
                and imported["matches"][0].birth_date
                and display_date(imported["birth_date"]).casefold()
                != display_date(imported["matches"][0].birth_date).casefold()
            )
            imported["suggested"] = (
                imported["matches"][0].id
                if len(imported["matches"]) == 1 and not has_conflicting_birth_date
                else "new"
            )
        return render_template(
            "import.html",
            batch=batch,
            people=people,
            warnings=json.loads(batch.warnings),
        )

    upload = request.files.get("gedcom_file")
    if not upload or not upload.filename:
        flash("Choose a GEDCOM file to import.", "error")
        return redirect(url_for("main.import_gedcom"))
    if Path(upload.filename).suffix.lower() not in {".ged", ".gedcom"}:
        flash("Choose a .ged or .gedcom export file.", "error")
        return redirect(url_for("main.import_gedcom"))
    contents = upload.stream.read(MAX_GEDCOM_SIZE + 1)
    if len(contents) > MAX_GEDCOM_SIZE:
        flash("GEDCOM files must be 128 MB or smaller.", "error")
        return redirect(url_for("main.import_gedcom"))
    try:
        text_contents = contents.decode("utf-8-sig")
    except UnicodeDecodeError:
        text_contents = contents.decode("latin-1")
    try:
        parsed = parse_gedcom(text_contents)
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("main.import_gedcom"))
    batch = ImportBatch(
        id=uuid.uuid4().hex,
        source_name=secure_filename(
            Path(upload.filename.replace("\\", "/")).name
        ) or "family-tree.ged",
        payload=json.dumps({"people": parsed["people"], "families": parsed["families"]}),
        warnings=json.dumps(parsed["warnings"]),
    )
    db.session.add(batch)
    db.session.commit()
    return redirect(url_for("main.import_gedcom", batch=batch.id))


def _imported_name(person):
    return " ".join(
        part
        for part in (person.get("first_name"), person.get("middle_name"), person.get("last_name"))
        if part
    )


@bp.post("/import/<batch_id>/confirm")
def confirm_import(batch_id):
    batch = db.get_or_404(ImportBatch, batch_id)
    payload = json.loads(batch.payload)
    people = payload["people"]
    mapping = {}
    selected_ids = []
    for imported in people:
        choice = request.form.get(f"map_{imported['external_id']}", "new")
        if choice != "new":
            try:
                person_id = int(choice)
            except ValueError:
                abort(400)
            selected_ids.append(person_id)
            mapping[imported["external_id"]] = db.get_or_404(Person, person_id)
    if len(selected_ids) != len(set(selected_ids)):
        flash("Each existing family member can match only one imported record.", "error")
        return redirect(url_for("main.import_gedcom", batch=batch.id))

    for imported in people:
        if imported["external_id"] in mapping:
            target = mapping[imported["external_id"]]
            for field in (
                "first_name",
                "middle_name",
                "last_name",
                "sex",
                "birth_date",
                "birth_place",
                "baptism_date",
                "baptism_place",
                "death_date",
                "death_place",
            ):
                if not getattr(target, field) and imported.get(field):
                    value = (
                        display_date(imported[field])
                        if field in DATE_FIELDS
                        else imported[field]
                    )
                    setattr(target, field, value)
        else:
            target = Person(
                **{
                    key: (
                        display_date(imported.get(key, ""))
                        if key in DATE_FIELDS
                        else imported.get(key, "")
                    )
                    for key in (
                        "first_name",
                        "middle_name",
                        "last_name",
                        "sex",
                        "birth_date",
                        "birth_place",
                        "baptism_date",
                        "baptism_place",
                        "death_date",
                        "death_place",
                    )
                }
            )
            db.session.add(target)
            mapping[imported["external_id"]] = target

    db.session.flush()
    skipped_relationships = 0
    for family in payload["families"]:
        linked_partners = [
            mapping[ref] for ref in family["partners"] if ref in mapping
        ]
        linked_children = [mapping[ref] for ref in family["children"] if ref in mapping]
        if len(linked_partners) >= 2:
            for index, first in enumerate(linked_partners):
                for second in linked_partners[index + 1 :]:
                    if first.id != second.id:
                        first_id, second_id = sorted((first.id, second.id))
                        exists = db.session.execute(
                            select(partnership).where(
                                partnership.c.person_id == first_id,
                                partnership.c.partner_id == second_id,
                            )
                        ).first()
                        if not exists:
                            db.session.execute(
                                partnership.insert().values(
                                    person_id=first_id, partner_id=second_id
                                )
                            )
                        for imported_event in family.get("marriages", []):
                            event_date = display_date(imported_event.get("date", ""))
                            place = imported_event.get("place", "")
                            if event_date or place:
                                db.session.add(
                                    MarriageEvent(
                                        person_one_id=first_id,
                                        person_two_id=second_id,
                                        date=event_date,
                                        place=place,
                                    )
                                )
        for parent in linked_partners:
            for child in linked_children:
                if parent.id != child.id and parent not in child.parents:
                    if not _would_create_parent_cycle(parent, child):
                        child.parents.append(parent)
                    else:
                        skipped_relationships += 1

    db.session.delete(batch)
    db.session.commit()
    flash(f"Imported {len(people)} family records from {batch.source_name}.", "success")
    if skipped_relationships:
        flash(
            f"{skipped_relationships} relationship(s) that would create a family-tree loop were skipped.",
            "warning",
        )
    return redirect(url_for("main.home"))


@bp.post("/import/<batch_id>/cancel")
def cancel_import(batch_id):
    batch = db.get_or_404(ImportBatch, batch_id)
    db.session.delete(batch)
    db.session.commit()
    flash("The import was cancelled; no people were added.", "success")
    return redirect(url_for("main.import_gedcom"))


@bp.get("/settings")
def settings():
    return render_template("settings.html")


@bp.post("/backup")
def download_backup():
    try:
        backup = create_backup(current_app)
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("main.settings"))
    response = send_file(
        backup,
        mimetype="application/zip",
        as_attachment=True,
        download_name="yggdrasil-backup.zip",
    )
    response.call_on_close(lambda: backup.unlink(missing_ok=True))
    return response


@bp.post("/restore/preview")
def preview_restore():
    upload = request.files.get("backup_file")
    if not upload or not upload.filename or Path(upload.filename).suffix.lower() != ".zip":
        flash("Choose a Yggdrasil .zip backup file.", "error")
        return redirect(url_for("main.settings"))
    token = uuid.uuid4().hex
    destination = current_app.config["TEMP_DIR"] / f"restore-{token}.zip"
    previous_token = session.pop("restore_token", None)
    if previous_token and re.fullmatch(r"[a-f0-9]{32}", previous_token):
        (current_app.config["TEMP_DIR"] / f"restore-{previous_token}.zip").unlink(missing_ok=True)
    upload.save(destination)
    try:
        manifest = validate_backup(destination)
    except (ValueError, zipfile.BadZipFile) as error:
        destination.unlink(missing_ok=True)
        flash(str(error), "error")
        return redirect(url_for("main.settings"))
    session["restore_token"] = token
    return render_template("restore_confirm.html", manifest=manifest)


@bp.post("/restore/confirm")
def confirm_restore():
    token = session.pop("restore_token", None)
    if not token or not re.fullmatch(r"[a-f0-9]{32}", token):
        flash("The restore confirmation expired. Choose the backup file again.", "error")
        return redirect(url_for("main.settings"))
    backup_path = current_app.config["TEMP_DIR"] / f"restore-{token}.zip"
    try:
        restore_backup(current_app, backup_path)
    except (ValueError, zipfile.BadZipFile, OSError, sqlite3.DatabaseError) as error:
        flash(f"The backup could not be restored: {error}", "error")
        return redirect(url_for("main.settings"))
    finally:
        backup_path.unlink(missing_ok=True)
    flash("The backup was restored.", "success")
    return redirect(url_for("main.home"))


@bp.post("/restore/cancel")
def cancel_restore():
    token = session.pop("restore_token", None)
    if token and re.fullmatch(r"[a-f0-9]{32}", token):
        (current_app.config["TEMP_DIR"] / f"restore-{token}.zip").unlink(missing_ok=True)
    return redirect(url_for("main.settings"))


@bp.get("/health")
def health():
    return {"status": "ok"}


@bp.post("/shutdown")
def shutdown():
    stop_event = current_app.config.get("STOP_EVENT")
    if stop_event is None:
        abort(503)
    stop_event.set()
    return render_template("closing.html")
