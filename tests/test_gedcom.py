from yggdrasil.gedcom import parse_gedcom


def test_non_birth_events_are_reported_without_becoming_birth_dates():
    tree = parse_gedcom(
        """0 @I1@ INDI
1 NAME Sam /Example/
1 BAPM
2 DATE 03 MAR 1901
1 DEAT
2 DATE 04 APR 1980
0 TRLR
"""
    )

    person = tree["people"][0]
    assert person["birth_date"] == ""
    assert person["death_date"] == "04 APR 1980"
    assert "Some BAPM dates are not imported." in tree["warnings"]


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
