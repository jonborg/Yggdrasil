import html
import io
import json
import re
import sqlite3
import zipfile
from contextlib import closing

from sqlalchemy import text

from yggdrasil import create_app
from yggdrasil.extensions import db
from yggdrasil.models import Attachment, MarriageEvent, Person
from yggdrasil.storage import restore_backup, validate_backup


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


def chart_payload(response):
    match = re.search(rb'data-chart="([^"]+)"', response.data)
    assert match
    return json.loads(html.unescape(match.group(1).decode()))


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


def test_multiple_wedding_events_are_shared_and_removed_with_partner_link(tmp_path):
    app, client = make_client(tmp_path)
    person_id = add_person(client, "Ada")
    partner_id = add_person(client, "Charles")
    client.post(
        f"/people/{person_id}/relationships",
        data={"relative_id": partner_id, "kind": "partner"},
    )

    client.post(
        f"/people/{person_id}/partners/{partner_id}/marriages",
        data={"date": "1843-07-08", "place": "London"},
    )
    client.post(
        f"/people/{partner_id}/partners/{person_id}/marriages",
        data={"date": "1850-05-01", "place": "Bath"},
    )
    with app.app_context():
        events = MarriageEvent.query.order_by(MarriageEvent.id).all()
        assert [(event.date, event.place) for event in events] == [
            ("1843/07/08", "London"),
            ("1850/05/01", "Bath"),
        ]
        second_event_id = events[1].id

    assert b"Wedding details (2)" in client.get(f"/people/{person_id}").data
    assert b"Wedding details (2)" in client.get(f"/people/{partner_id}").data

    client.post(
        f"/marriages/{second_event_id}/edit",
        data={"person_id": person_id, "date": "1851-06-02", "place": "Oxford"},
    )
    with app.app_context():
        event = db.session.get(MarriageEvent, second_event_id)
        assert (event.date, event.place) == ("1851/06/02", "Oxford")

    client.post(
        f"/people/{person_id}/relationships/remove",
        data={"relative_id": partner_id, "kind": "partner"},
    )
    with app.app_context():
        assert MarriageEvent.query.count() == 0


def test_relationship_picker_uses_name_suggestions(tmp_path):
    _, client = make_client(tmp_path)
    person_id = add_person(client, "Zoe")
    amy_smith_id = add_person(client, "Amy", middle_name="Bea", last_name="Smith")
    amy_jones_id = add_person(client, "Amy", middle_name="Cora", last_name="Jones")

    response = client.get(f"/people/{person_id}")

    assert b'type="search"' not in response.data
    assert b'type="text"' in response.data
    assert b'type="hidden" name="relative_id"' in response.data
    assert f'data-exclude-person-id="{person_id}"'.encode() in response.data
    assert b'<select name="relative_id"' not in response.data
    assert b"family-list.js" in response.data

    suggestions = client.get(
        "/people/suggestions",
        query_string={"q": "Amy", "exclude_id": person_id},
    ).json
    assert [item["id"] for item in suggestions["suggestions"]] == [
        amy_smith_id,
        amy_jones_id,
    ]


def test_profile_links_to_chart_and_generation_list(tmp_path):
    _, client = make_client(tmp_path)
    person_id = add_person(client, "Ada")

    response = client.get(f"/people/{person_id}")

    assert f'href="/people/{person_id}/tree">View pedigree chart'.encode() in response.data
    assert (
        f'href="/people/{person_id}/tree?view=list">View generation list'.encode()
        in response.data
    )
    assert (
        f'class="button button-primary" href="/people/{person_id}/tree?view=list"'.encode()
        in response.data
    )


def test_pedigree_chart_includes_profile_photos(tmp_path):
    app, client = make_client(tmp_path)
    person_id = add_person(client, "Ada")
    png_signature = b"\x89PNG\r\n\x1a\n"
    upload = client.post(
        f"/people/{person_id}/attachments",
        data={
            "category": "profile",
            "file": (io.BytesIO(png_signature + b"photo"), "portrait.png"),
        },
        content_type="multipart/form-data",
    )
    assert upload.status_code == 302
    with app.app_context():
        attachment_id = Attachment.query.one().id

    chart = chart_payload(client.get(f"/people/{person_id}/tree"))
    node = next(node for node in chart["nodes"] if node["id"] == person_id)

    assert node["photoUrl"] == f"/attachments/{attachment_id}"
    assert client.get(node["photoUrl"]).data.startswith(png_signature)


def test_family_list_can_sort_by_name_or_birth_date(tmp_path):
    _, client = make_client(tmp_path)
    youngest_id = add_person(client, "Ada", birth_date="1912-01-01")
    undated_id = add_person(client, "Bea")
    middle_id = add_person(client, "Mina", birth_date="1900-01-01")
    oldest_id = add_person(client, "Zoe", birth_date="1815-12-10")

    def list_order(response):
        return [
            response.data.index(f'class="person-row" href="/people/{person_id}"'.encode())
            for person_id in (youngest_id, undated_id, middle_id, oldest_id)
        ]

    alphabetical = list_order(client.get("/"))
    assert alphabetical == sorted(alphabetical)

    ascending = list_order(client.get("/?sort=birth_date&direction=asc"))
    assert ascending[3] < ascending[2] < ascending[0] < ascending[1]

    descending = list_order(client.get("/?sort=birth_date&direction=desc"))
    assert descending[0] < descending[2] < descending[3] < descending[1]
    descending_page = client.get("/?sort=birth_date&direction=desc")
    assert b'value="desc"' in descending_page.data
    assert b"Descending order. Switch to ascending." in descending_page.data
    assert client.get("/static/family-list.js").status_code == 200


def test_family_list_paginates_by_50_and_preserves_filters(tmp_path):
    app, client = make_client(tmp_path)
    with app.app_context():
        db.session.add_all(
            [Person(first_name=f"Person {index:03}") for index in range(101)]
        )
        db.session.commit()

    first_page = client.get("/")
    assert first_page.data.count(b'class="person-row"') == 50
    assert b"Showing 1-50 of 101 matching people" in first_page.data

    last_page = client.get("/?page=3")
    assert last_page.data.count(b'class="person-row"') == 1
    assert b"Showing 101-101 of 101 matching people" in last_page.data

    filtered_page = client.get(
        "/?q=Person&sort=name&direction=desc&page=2"
    )
    assert filtered_page.data.count(b'class="person-row"') == 50
    assert b"Page 2 of 3" in filtered_page.data
    assert b"q=Person&amp;sort=name&amp;direction=desc&amp;page=1" in filtered_page.data
    assert b"q=Person&amp;sort=name&amp;direction=desc&amp;page=3" in filtered_page.data


def test_person_search_ignores_case_accents_and_punctuation(tmp_path):
    _, client = make_client(tmp_path)
    add_person(
        client,
        "José",
        middle_name="Anne-Marie",
        last_name="O'Neil",
    )

    for search in ("jOsE", "Jose", "annemarie", "oneil"):
        response = client.get(f"/?q={search}")
        assert response.data.count(b'class="person-row"') == 1

    for search in (
        "O'Neil José",
        "oneil anne",
        "ANN jos",
        "é oneil jose",
        "oneil anne jose",
    ):
        response = client.get(f"/?q={search}")
        assert response.data.count(b'class="person-row"') == 1

    no_match = client.get("/?q=jose+smith")
    assert b"No matches." in no_match.data

    punctuation_only = client.get("/?q=!!!")
    assert b"No matches." in punctuation_only.data


def test_person_suggestions_match_names_and_link_to_profiles(tmp_path):
    _, client = make_client(tmp_path)
    person_id = add_person(
        client,
        "José",
        middle_name="Anne-Marie",
        last_name="O'Neil",
    )
    add_person(client, "Jo", middle_name="Bea", last_name="Smith")

    response = client.get(
        "/people/suggestions",
        query_string={"q": "O'Neil Jose"},
    )

    assert response.json == {
        "suggestions": [
            {
                "id": person_id,
                "name": "José Anne-Marie O'Neil",
                "url": f"/people/{person_id}",
            }
        ],
        "total": 1,
    }
    assert client.get("/people/suggestions").json == {
        "suggestions": [],
        "total": 0,
    }
    excluded_person = client.get(
        "/people/suggestions",
        query_string={"q": "O'Neil José", "exclude_id": person_id},
    )
    assert excluded_person.json == {"suggestions": [], "total": 0}


def test_person_search_input_disables_history_and_exposes_suggestion_list(tmp_path):
    _, client = make_client(tmp_path)

    response = client.get("/")

    assert b'autocomplete="off"' in response.data
    assert b'role="combobox"' in response.data
    assert b'id="people-suggestions" class="search-suggestions" role="listbox"' in response.data
    assert client.get("/static/family-list.js").status_code == 200


def test_date_inputs_store_formatted_dates_and_reject_invalid_values(tmp_path):
    app, client = make_client(tmp_path)
    person_id = add_person(
        client,
        "Dated",
        birth_date="1815-12-10",
        baptism_date="1816-01-02",
        baptism_place="St Mary's Church",
        death_date="1880-01-02",
    )

    with app.app_context():
        person = db.session.get(Person, person_id)
        assert person.birth_date == "1815/12/10"
        assert person.baptism_date == "1816/01/02"
        assert person.baptism_place == "St Mary's Church"
        assert person.death_date == "1880/01/02"

    profile = client.get(f"/people/{person_id}")
    assert b'type="date" name="birth_date" value="1815-12-10"' in profile.data
    assert b'type="date" name="baptism_date" value="1816-01-02"' in profile.data
    assert b'Born 1815/12/10' in profile.data
    assert b'type="date" name="death_date" value="1880-01-02"' in profile.data

    response = client.post(
        "/people",
        data={"first_name": "Invalid", "birth_date": "1815/02/31"},
        follow_redirects=True,
    )
    assert b"Enter a valid date using the date picker." in response.data
    with app.app_context():
        assert Person.query.count() == 1


def test_edit_preserves_partial_dates_until_replaced_or_cleared(tmp_path):
    app, client = make_client(tmp_path)
    with app.app_context():
        person = Person(
            first_name="Legacy",
            birth_date="1912",
            baptism_date="ABT 1913",
            death_date="ABT 1980",
        )
        db.session.add(person)
        db.session.commit()
        person_id = person.id

    profile = client.get(f"/people/{person_id}")
    assert b'value=""' in profile.data
    assert b'Existing value "1912" is preserved' in profile.data
    assert b'Existing value "ABT 1913" is preserved' in profile.data
    assert b'Existing value "ABT 1980" is preserved' in profile.data

    edit_data = {
        "first_name": "Legacy",
        "birth_date": "",
        "baptism_date": "",
        "death_date": "",
    }
    client.post(f"/people/{person_id}/edit", data=edit_data)
    with app.app_context():
        person = db.session.get(Person, person_id)
        assert person.birth_date == "1912"
        assert person.baptism_date == "ABT 1913"
        assert person.death_date == "ABT 1980"

    client.post(
        f"/people/{person_id}/edit",
        data={**edit_data, "clear_birth_date": "yes"},
    )
    with app.app_context():
        person = db.session.get(Person, person_id)
        assert person.birth_date == ""
        assert person.baptism_date == "ABT 1913"
        assert person.death_date == "ABT 1980"


def test_profile_lists_siblings_from_shared_parents(tmp_path):
    app, client = make_client(tmp_path)
    parent_one_id = add_person(client, "Parent One")
    parent_two_id = add_person(client, "Parent Two")
    person_id = add_person(client, "Member")
    full_sibling_id = add_person(client, "Full Sibling", birth_date="1920-01-01")
    half_sibling_id = add_person(client, "Half Sibling", birth_date="1910-12-10")
    younger_child_id = add_person(client, "Younger Child", birth_date="2005-01-01")
    older_child_id = add_person(client, "Older Child", birth_date="1970-01-01")
    unrelated_id = add_person(client, "Unrelated")

    for child_id, parent_id in (
        (person_id, parent_one_id),
        (person_id, parent_two_id),
        (full_sibling_id, parent_one_id),
        (full_sibling_id, parent_two_id),
        (half_sibling_id, parent_one_id),
    ):
        client.post(
            f"/people/{child_id}/relationships",
            data={"relative_id": parent_id, "kind": "parent"},
        )
    for child_id in (younger_child_id, older_child_id):
        client.post(
            f"/people/{person_id}/relationships",
            data={"relative_id": child_id, "kind": "child"},
        )

    response = client.get(f"/people/{person_id}")
    relationships = response.data.split(
        b'<h2>Family relationships</h2>', 1
    )[1].split(b"</section>", 1)[0]
    headings = [
        relationships.index(f"<h3>{heading}</h3>".encode())
        for heading in ("Parents", "Partners", "Siblings", "Children")
    ]
    assert headings == sorted(headings)
    assert relationships.count(b'class="relationship-row relationship-row-pair"') == 2
    siblings = relationships.split(b"<h3>Siblings</h3>", 1)[1].split(
        b"<h3>Children</h3>", 1
    )[0]
    assert siblings.index(f'href="/people/{half_sibling_id}"'.encode()) < siblings.index(
        f'href="/people/{full_sibling_id}"'.encode()
    )
    children = relationships.split(b"<h3>Children</h3>", 1)[1]
    assert children.index(f'href="/people/{older_child_id}"'.encode()) < children.index(
        f'href="/people/{younger_child_id}"'.encode()
    )
    assert response.data.count(f'href="/people/{full_sibling_id}"'.encode()) == 1
    assert response.data.count(f'href="/people/{half_sibling_id}"'.encode()) == 1
    assert f'href="/people/{person_id}"'.encode() not in response.data
    assert f'href="/people/{unrelated_id}"'.encode() not in response.data

    client.post(
        f"/people/{person_id}/relationships/remove",
        data={"relative_id": parent_one_id, "kind": "parent"},
    )
    response = client.get(f"/people/{person_id}")
    assert f'href="/people/{full_sibling_id}"'.encode() in response.data
    assert f'href="/people/{half_sibling_id}"'.encode() not in response.data

    client.post(
        f"/people/{person_id}/relationships/remove",
        data={"relative_id": parent_two_id, "kind": "parent"},
    )
    response = client.get(f"/people/{person_id}")
    assert b"No siblings added yet." in response.data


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

    response = client.get(
        f"/people/{child_id}/tree?generations=30&view=list"
    )
    assert response.status_code == 200
    assert b"Generation 30" in response.data
    assert b"30th generation" in response.data
    assert client.get(f"/people/{child_id}/tree?generations=31").status_code == 400


def test_pedigree_chart_groups_people_by_parent_child_relationships(tmp_path):
    _, client = make_client(tmp_path)
    root_id = add_person(client, "Root")
    ancestor_one_id = add_person(client, "A Ancestor")
    ancestor_two_id = add_person(client, "Z Ancestor")
    ancestor_one_first_id = add_person(client, "A Ancestor One Grandparent")
    ancestor_one_second_id = add_person(client, "Z Ancestor One Grandparent")
    ancestor_two_first_id = add_person(client, "B Ancestor Two Grandparent")
    ancestor_two_second_id = add_person(client, "M Ancestor Two Grandparent")
    descendant_one_id = add_person(client, "A Descendant")
    descendant_two_id = add_person(client, "Z Descendant")
    descendant_one_first_id = add_person(client, "A Descendant One Grandchild")
    descendant_one_second_id = add_person(client, "Z Descendant One Grandchild")
    descendant_two_first_id = add_person(client, "B Descendant Two Grandchild")
    descendant_two_second_id = add_person(client, "M Descendant Two Grandchild")

    for child_id, parent_id in (
        (root_id, ancestor_one_id),
        (root_id, ancestor_two_id),
        (ancestor_one_id, ancestor_one_first_id),
        (ancestor_one_id, ancestor_one_second_id),
        (ancestor_two_id, ancestor_two_first_id),
        (ancestor_two_id, ancestor_two_second_id),
        (descendant_one_id, root_id),
        (descendant_two_id, root_id),
        (descendant_one_first_id, descendant_one_id),
        (descendant_one_second_id, descendant_one_id),
        (descendant_two_first_id, descendant_two_id),
        (descendant_two_second_id, descendant_two_id),
    ):
        client.post(
            f"/people/{child_id}/relationships",
            data={"relative_id": parent_id, "kind": "parent"},
        )

    ancestors = chart_payload(
        client.get(f"/people/{root_id}/tree?generations=3")
    )
    descendants = chart_payload(
        client.get(f"/people/{root_id}/tree?direction=descendants&generations=3")
    )

    assert ancestors["generations"][2] == [
        ancestor_one_first_id,
        ancestor_one_second_id,
        ancestor_two_first_id,
        ancestor_two_second_id,
    ]
    assert descendants["generations"][2] == [
        descendant_one_first_id,
        descendant_one_second_id,
        descendant_two_first_id,
        descendant_two_second_id,
    ]


def test_pedigree_chart_includes_ancestors_siblings_and_partner_edges(tmp_path):
    _, client = make_client(tmp_path)
    parent_one_id = add_person(client, "Parent One")
    parent_two_id = add_person(client, "Parent Two")
    person_id = add_person(client, "Selected Person")
    full_sibling_id = add_person(client, "Full Sibling")
    half_sibling_id = add_person(client, "Half Sibling")
    descendant_id = add_person(client, "Child")
    root_partner_id = add_person(client, "Selected Partner")
    unrelated_id = add_person(client, "Unrelated")

    for related_child_id, parent_id in (
        (person_id, parent_one_id),
        (person_id, parent_two_id),
        (full_sibling_id, parent_one_id),
        (full_sibling_id, parent_two_id),
        (half_sibling_id, parent_one_id),
    ):
        client.post(
            f"/people/{related_child_id}/relationships",
            data={"relative_id": parent_id, "kind": "parent"},
        )
    client.post(
        f"/people/{descendant_id}/relationships",
        data={"relative_id": person_id, "kind": "parent"},
    )
    client.post(
        f"/people/{parent_one_id}/relationships",
        data={"relative_id": parent_two_id, "kind": "partner"},
    )
    client.post(
        f"/people/{person_id}/relationships",
        data={"relative_id": root_partner_id, "kind": "partner"},
    )

    response = client.get(f"/people/{person_id}/tree")
    assert response.status_code == 200
    assert b'type="submit">Show' not in response.data
    chart = chart_payload(response)
    nodes = {node["id"]: node for node in chart["nodes"]}

    assert chart["direction"] == "ancestors"
    assert set(chart["generations"][0]) == {
        person_id,
        full_sibling_id,
        half_sibling_id,
        root_partner_id,
    }
    assert {parent_one_id, parent_two_id}.issubset(nodes)
    assert root_partner_id in nodes
    assert descendant_id not in nodes
    assert unrelated_id not in nodes
    assert set(chart["siblings"]) == {full_sibling_id, half_sibling_id}
    assert root_partner_id in chart["partners"]
    assert [parent_one_id, person_id] in chart["parentEdges"]
    assert [parent_one_id, half_sibling_id] in chart["parentEdges"]
    assert nodes[parent_one_id]["generation"] > 0
    assert sorted([parent_one_id, parent_two_id]) in chart["partnerEdges"]
    assert sorted([person_id, root_partner_id]) in chart["partnerEdges"]


def test_pedigree_chart_supports_descendants_and_generation_list(tmp_path):
    _, client = make_client(tmp_path)
    root_id = add_person(client, "Root")
    sibling_id = add_person(client, "Sibling")
    child_id = add_person(client, "Child")
    grandchild_id = add_person(client, "Grandchild")
    parent_id = add_person(client, "Parent")
    grandparent_id = add_person(client, "Grandparent")
    partner_id = add_person(client, "Partner")
    unrelated_id = add_person(client, "Unrelated")

    for child, parent in (
        (root_id, parent_id),
        (sibling_id, parent_id),
        (child_id, root_id),
        (grandchild_id, child_id),
        (parent_id, grandparent_id),
    ):
        client.post(
            f"/people/{child}/relationships",
            data={"relative_id": parent, "kind": "parent"},
        )
    client.post(
        f"/people/{root_id}/relationships",
        data={"relative_id": partner_id, "kind": "partner"},
    )

    response = client.get(
        f"/people/{root_id}/tree?direction=descendants&generations=2"
    )
    chart = chart_payload(response)
    nodes = {node["id"]: node for node in chart["nodes"]}
    assert chart["direction"] == "descendants"
    assert child_id in nodes
    assert grandchild_id not in nodes
    assert sibling_id in nodes
    assert parent_id not in nodes
    assert grandparent_id not in nodes
    assert partner_id in nodes
    assert unrelated_id not in nodes
    assert partner_id in chart["partners"]
    assert [root_id, child_id] in chart["parentEdges"]
    assert nodes[child_id]["generation"] > 0
    assert nodes[sibling_id]["generation"] == 0
    assert sorted([root_id, partner_id]) in chart["partnerEdges"]

    generation_list = client.get(
        f"/people/{root_id}/tree?direction=descendants&generations=2&view=list"
    )
    assert b"Descendants of Root" in generation_list.data
    assert b'name="direction" value="descendants"' in generation_list.data
    assert b"Sibling" in generation_list.data
    assert b"Partner" in generation_list.data
    assert b"View pedigree chart" in generation_list.data
    assert (
        f'href="/people/{sibling_id}/tree?direction=descendants&amp;generations=2&amp;view=list"'.encode()
        in generation_list.data
    )
    assert client.get(f"/people/{root_id}/tree?generations=31").status_code == 400
    assert client.get(f"/people/{root_id}/tree?direction=invalid").status_code == 400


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
1 BAPM
2 DATE 03 MAR 1816
2 PLAC St Mary's Church
1 DEAT
2 PLAC Paris
0 @I2@ INDI
1 NAME Charles /Babbage/
0 @I3@ INDI
1 NAME Byron /Lovelace/
0 @F1@ FAM
1 HUSB @I1@
1 WIFE @I2@
1 CHIL @I3@
1 MARR
2 DATE 08 JUL 1843
2 PLAC London
1 MARR
2 DATE 01 MAY 1850
2 PLAC Bath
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
        assert ada.birth_date == "1815/12/10"
        assert ada.baptism_date == "1816/03/03"
        assert ada.baptism_place == "St Mary's Church"
        assert ada.death_place == "Paris"
        assert charles in ada.partners or charles in ada.partnered_by
        assert ada in byron.parents
        assert [
            (event.date, event.place)
            for event in MarriageEvent.query.order_by(MarriageEvent.id)
        ] == [("1843/07/08", "London"), ("1850/05/01", "Bath")]


def test_gedcom_import_does_not_suggest_matching_conflicting_birth_dates(tmp_path):
    app, client = make_client(tmp_path)
    add_person(client, "Robin", last_name="Smith", birth_date="1910-01-01")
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
    with closing(sqlite3.connect(tmp_path / "yggdrasil.sqlite3")) as open_database:
        restored = client.post("/restore/confirm")
        assert open_database.execute("SELECT COUNT(*) FROM person").fetchone()[0] == 1
    assert restored.status_code == 302
    assert client.get(f"/people/{person_id}").status_code == 200
    assert client.get(f"/attachments/{attachment_id}").data.startswith(b"\x89PNG")


def test_legacy_backup_is_migrated_when_restored(tmp_path):
    database_path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE person (
                id INTEGER PRIMARY KEY,
                first_name VARCHAR(120) NOT NULL,
                middle_name VARCHAR(120) NOT NULL,
                last_name VARCHAR(120) NOT NULL,
                sex VARCHAR(20) NOT NULL,
                birth_date VARCHAR(80) NOT NULL,
                birth_place VARCHAR(240) NOT NULL,
                death_date VARCHAR(80) NOT NULL,
                death_place VARCHAR(240) NOT NULL,
                notes TEXT NOT NULL
            );
            CREATE TABLE attachment (
                id INTEGER PRIMARY KEY,
                person_id INTEGER NOT NULL REFERENCES person(id),
                category VARCHAR(32) NOT NULL,
                label VARCHAR(160) NOT NULL,
                original_name VARCHAR(255) NOT NULL,
                stored_name VARCHAR(80) NOT NULL UNIQUE,
                content_type VARCHAR(120) NOT NULL,
                created_at DATETIME NOT NULL
            );
            CREATE TABLE parent_child (
                parent_id INTEGER NOT NULL REFERENCES person(id),
                child_id INTEGER NOT NULL REFERENCES person(id),
                PRIMARY KEY (parent_id, child_id),
                CHECK (parent_id != child_id)
            );
            CREATE TABLE partnership (
                person_id INTEGER NOT NULL REFERENCES person(id),
                partner_id INTEGER NOT NULL REFERENCES person(id),
                PRIMARY KEY (person_id, partner_id),
                CHECK (person_id < partner_id)
            );
            CREATE TABLE import_batch (
                id VARCHAR(32) PRIMARY KEY,
                source_name VARCHAR(255) NOT NULL,
                payload TEXT NOT NULL,
                warnings TEXT NOT NULL,
                created_at DATETIME NOT NULL
            );
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO person VALUES (
                7, 'Legacy', '', 'Member', '', '', '', '', '', ''
            );
            INSERT INTO schema_migrations (version) VALUES (1);
            """
        )
    backup_path = tmp_path / "legacy-backup.zip"
    with zipfile.ZipFile(backup_path, "w") as archive:
        archive.write(database_path, "database.sqlite3")
        archive.writestr(
            "manifest.json",
            json.dumps(
                {"format_version": 1, "people_count": 1, "attachment_count": 0}
            ),
        )

    app, client = make_client(tmp_path / "current")
    assert validate_backup(backup_path)["people_count"] == 1
    with app.app_context():
        restore_backup(app, backup_path)
        person = db.session.get(Person, 7)
        assert person.baptism_date == ""
        assert person.baptism_place == ""
        assert MarriageEvent.query.count() == 0
        assert db.session.execute(
            text("SELECT MAX(version) FROM schema_migrations")
        ).scalar_one() == 2
    assert client.get("/people/7").status_code == 200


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


def test_death_certificate_option_can_be_saved(tmp_path):
    app, client = make_client(tmp_path)
    person_id = add_person(client, "Amelia")
    page = client.get(f"/people/{person_id}")
    assert b"Death certificate" in page.data

    response = client.post(
        f"/people/{person_id}/attachments",
        data={
            "category": "death_certificate",
            "file": (io.BytesIO(b"%PDF-1.7 death certificate"), "death-certificate.pdf"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    with app.app_context():
        attachment = Attachment.query.one()
        assert attachment.category == "death_certificate"
        assert attachment.label == "Death certificate"


def test_identification_card_photo_can_be_saved_but_documents_are_rejected(tmp_path):
    app, client = make_client(tmp_path)
    person_id = add_person(client, "Amelia")
    page = client.get(f"/people/{person_id}")
    assert b"Identification card photo" in page.data

    response = client.post(
        f"/people/{person_id}/attachments",
        data={
            "category": "identification_card",
            "file": (io.BytesIO(b"\x89PNG\r\n\x1a\nidentification card"), "id-card.png"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 302
    with app.app_context():
        attachment = Attachment.query.one()
        assert attachment.category == "identification_card"
        assert attachment.label == "Identification card photo"
        attachment_id = attachment.id
    assert client.get(f"/attachments/{attachment_id}").data.startswith(b"\x89PNG")

    response = client.post(
        f"/people/{person_id}/attachments",
        data={
            "category": "identification_card",
            "file": (io.BytesIO(b"%PDF-1.7 identification card"), "id-card.pdf"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert b"Choose an image file for an identification card photo" in response.data
    with app.app_context():
        assert Attachment.query.count() == 1
