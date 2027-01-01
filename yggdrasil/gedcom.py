import re


LINE_RE = re.compile(r"^(\d+)\s+(?:(@[^@]+@)\s+)?([A-Za-z0-9_]+)(?:\s+(.*))?$")
KNOWN_EVENT_FIELDS = {"BIRT", "DEAT", "MARR", "CHR", "BAPM", "BURI"}
UNSUPPORTED_FIELDS = {"NOTE", "OCCU", "EDUC", "RESI", "OBJE", "SOUR"}
INDIVIDUAL_EVENTS = {
    "BIRT": ("birth_date", "birth_place"),
    "DEAT": ("death_date", "death_place"),
    "CHR": ("baptism_date", "baptism_place"),
    "BAPM": ("baptism_date", "baptism_place"),
}


def _name_parts(value):
    match = re.match(r"\s*(.*?)\s*/(.*?)/", value)
    if match:
        given = match.group(1).split()
        return {
            "first_name": (given[0] if given else match.group(2).strip() or "Unknown")[:120],
            "middle_name": " ".join(given[1:])[:120],
            "last_name": match.group(2).strip()[:120],
        }
    words = value.split()
    if not words:
        return {"first_name": "Unknown", "middle_name": "", "last_name": ""}
    return {
        "first_name": words[0][:120],
        "middle_name": " ".join(words[1:-1])[:120],
        "last_name": (words[-1] if len(words) > 1 else "")[:120],
    }


def parse_gedcom(contents):
    people = {}
    families = {}
    warnings = set()
    current_kind = None
    current_id = None
    current_event = None

    for line_number, raw_line in enumerate(contents.splitlines(), start=1):
        if not raw_line.strip():
            continue
        match = LINE_RE.match(raw_line.rstrip())
        if not match:
            warnings.add(f"Line {line_number} could not be read and was ignored.")
            continue
        level = int(match.group(1))
        xref = match.group(2)
        tag = match.group(3).upper()
        value = (match.group(4) or "").strip()

        if level == 0:
            current_kind = tag if tag in {"INDI", "FAM"} else None
            current_id = xref
            current_event = None
            if current_kind == "INDI":
                if not current_id:
                    warnings.add(f"Line {line_number}: an individual record has no ID.")
                    current_kind = None
                elif current_id in people:
                    warnings.add(f"Line {line_number}: a duplicate individual record was ignored.")
                    current_kind = None
                else:
                    people[current_id] = {
                        "external_id": current_id,
                        "first_name": "Unknown",
                        "middle_name": "",
                        "last_name": "",
                        "sex": "",
                        "birth_date": "",
                        "birth_place": "",
                        "baptism_date": "",
                        "baptism_place": "",
                        "death_date": "",
                        "death_place": "",
                    }
            elif current_kind == "FAM":
                if not current_id:
                    warnings.add(f"Line {line_number}: a family record has no ID.")
                    current_kind = None
                elif current_id in families:
                    warnings.add(f"Line {line_number}: a duplicate family record was ignored.")
                    current_kind = None
                else:
                    families[current_id] = {
                        "partners": [],
                        "children": [],
                        "marriages": [],
                    }
            continue

        if current_kind == "INDI" and current_id in people:
            person = people[current_id]
            if level == 1:
                current_event = tag if tag in KNOWN_EVENT_FIELDS else None
                if tag == "NAME":
                    person.update(_name_parts(value))
                elif tag == "SEX":
                    person["sex"] = value[:20]
                elif tag in UNSUPPORTED_FIELDS:
                    warnings.add(f"Some {tag} data is not imported.")
                elif tag.startswith("_"):
                    warnings.add("Some service-specific GEDCOM fields are not imported.")
            elif level == 2 and current_event:
                if tag == "DATE":
                    if current_event in INDIVIDUAL_EVENTS:
                        person[INDIVIDUAL_EVENTS[current_event][0]] = value[:80]
                    else:
                        warnings.add(f"Some {current_event} dates are not imported.")
                elif tag == "PLAC":
                    if current_event in INDIVIDUAL_EVENTS:
                        person[INDIVIDUAL_EVENTS[current_event][1]] = value[:240]
                    else:
                        warnings.add(f"Some {current_event} places are not imported.")
        elif current_kind == "FAM" and current_id in families:
            if level == 1:
                family = families[current_id]
                current_event = tag if tag == "MARR" else None
                if current_event:
                    family["marriages"].append({"date": "", "place": ""})
                if tag in {"HUSB", "WIFE", "PART"} and value:
                    family["partners"].append(value)
                elif tag == "CHIL" and value:
                    family["children"].append(value)
                elif tag in UNSUPPORTED_FIELDS:
                    warnings.add(f"Some family {tag} data is not imported.")
            elif level == 2 and current_event == "MARR" and tag in {"DATE", "PLAC"}:
                target = "date" if tag == "DATE" else "place"
                limit = 80 if tag == "DATE" else 240
                families[current_id]["marriages"][-1][target] = value[:limit]

    if not people:
        raise ValueError("This file did not contain any individual records.")

    valid_ids = set(people)
    for family in families.values():
        references = family["partners"] + family["children"]
        missing = [reference for reference in references if reference not in valid_ids]
        if missing:
            warnings.add("Some family links refer to people that are not in the file.")
            family["partners"] = [ref for ref in family["partners"] if ref in valid_ids]
            family["children"] = [ref for ref in family["children"] if ref in valid_ids]
        family["partners"] = list(dict.fromkeys(family["partners"]))
        family["children"] = list(dict.fromkeys(family["children"]))
    return {
        "people": list(people.values()),
        "families": list(families.values()),
        "warnings": sorted(warnings),
    }
