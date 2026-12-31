from datetime import date, datetime


DATE_FORMATS = (
    "%Y/%m/%d",
    "%Y-%m-%d",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d %Y",
    "%B %d %Y",
)


def parse_full_date(value):
    if not value:
        return None
    for date_format in DATE_FORMATS:
        try:
            return datetime.strptime(value.strip(), date_format).date()
        except ValueError:
            continue
    return None


def date_input_value(value):
    parsed = parse_full_date(value)
    return parsed.isoformat() if parsed else ""


def display_date(value):
    parsed = parse_full_date(value)
    return parsed.strftime("%Y/%m/%d") if parsed else value


def normalize_date_input(value):
    value = (value or "").strip()
    if not value:
        return ""
    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise ValueError("Enter a valid date using the date picker.") from error
    if parsed.isoformat() != value:
        raise ValueError("Enter a valid date using the date picker.")
    return parsed.strftime("%Y/%m/%d")
