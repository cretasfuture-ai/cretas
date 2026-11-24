"""Read only a complete span selected by the decision layer."""
from decimal import Decimal

from .normalization import canonical
from .resources import NUMBER_SEPARATORS


def parse_literal(text, locale):
    raw = canonical(text).replace("−", "-")
    sign = "-" if raw.startswith("-") else ""
    raw = raw[1:] if raw.startswith(("-", "+")) else raw
    grouping, decimal = NUMBER_SEPARATORS[locale]
    integer, separator, fraction = raw.partition(decimal)
    parts = integer.split(grouping)

    def digits(part):
        return bool(part) and part.isascii() and part.isdecimal()

    if not all(map(digits, parts)) or (separator and not digits(fraction)):
        return None
    if len(parts) > 1 and (len(parts[0]) > 3 or any(len(p) != 3 for p in parts[1:])):
        return None
    # One separator and three trailing digits can mean either a decimal
    # fraction or a thousands group. Require a spelling with one reading.
    if (len(parts) == 2 and not separator or len(parts) == 1 and len(fraction) == 3
            and 1 <= len(integer) <= 3 and integer != "0"):
        return None
    return Decimal(sign + "".join(parts) + (("." + fraction) if separator else ""))
