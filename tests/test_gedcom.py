from yggdrasil.gedcom import parse_gedcom


def test_baptism_and_death_place_events_are_imported():
    tree = parse_gedcom(
        """0 @I1@ INDI
1 NAME Sam /Example/
1 BAPM
2 DATE 03 MAR 1901
2 PLAC St Mary's Church
1 CHR
2 PLAC Another Church
1 DEAT
2 DATE 04 APR 1980
2 PLAC London
0 @I2@ INDI
1 NAME Chris /Example/
1 CHR
2 DATE 05 MAY 1902
2 PLAC Boston
0 TRLR
"""
    )

    person, chr_person = tree["people"]
    assert person["birth_date"] == ""
    assert person["baptism_date"] == "03 MAR 1901"
    assert person["baptism_place"] == "Another Church"
    assert person["death_date"] == "04 APR 1980"
    assert person["death_place"] == "London"
    assert chr_person["baptism_date"] == "05 MAY 1902"
    assert chr_person["baptism_place"] == "Boston"
    assert tree["warnings"] == []


def test_multiple_gedcom_marriage_events_are_retained():
    tree = parse_gedcom(
        """0 @I1@ INDI
1 NAME Sam /Example/
0 @I2@ INDI
1 NAME Pat /Example/
0 @F1@ FAM
1 HUSB @I1@
1 WIFE @I2@
1 MARR
2 DATE 03 MAR 1920
2 PLAC London
1 MARR
2 DATE 04 APR 1925
0 TRLR
"""
    )

    assert tree["families"][0]["marriages"] == [
        {"date": "03 MAR 1920", "place": "London"},
        {"date": "04 APR 1925", "place": ""},
    ]


def test_duplicate_gedcom_ids_are_reported_and_ignored():
    tree = parse_gedcom(
        """0 @I1@ INDI
1 NAME First /Person/
0 @I1@ INDI
1 NAME Second /Person/
0 TRLR
"""
    )

    assert len(tree["people"]) == 1
    assert tree["people"][0]["first_name"] == "First"
    assert any("duplicate individual record" in warning for warning in tree["warnings"])
