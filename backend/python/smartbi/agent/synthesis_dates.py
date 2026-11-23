"""Calendar checks for explicit dates in generated synthesis narratives."""
from datetime import date
import re


_MONTHS = {
    name: month
    for names in (
        "january february march april may june july august september october november december",
        "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre",
    )
    for month, name in enumerate(names.split(), start=1)
}
_MONTH_NAME = "|".join(_MONTHS)
_DATE_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9_-])(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})(?![0-9-])"),
    re.compile(r"(?<![0-9])(?:(?P<year>[0-9]{4})\s*年\s*)?(?P<month>[0-9]{1,2})\s*月\s*(?P<day>[0-9]{1,2})\s*[日号]"),
    re.compile(
        rf"\b(?P<day>[0-9]{{1,2}})(?:st|nd|rd|th|°)?\s+(?:(?:of|di)\s+)?"
        rf"(?P<month>{_MONTH_NAME})\b(?:,?\s+(?P<year>[0-9]{{4}})\b)?",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?P<month>{_MONTH_NAME})\s+(?P<day>[0-9]{{1,2}})(?:st|nd|rd|th)?"
        r"\b(?:,?\s+(?P<year>[0-9]{4})\b)?",
        re.IGNORECASE,
    ),
)


def has_impossible_date(text: str) -> bool:
    """Allow February 29 without a year, since it can refer to a leap year."""
    for pattern in _DATE_PATTERNS:
        for match in pattern.finditer(text):
            month = match["month"].lower()
            month_number = int(month) if month.isdecimal() else _MONTHS[month]
            try:
                date(int(match["year"]) if match["year"] else 2000, month_number, int(match["day"]))
            except ValueError:
                return True
    return False
