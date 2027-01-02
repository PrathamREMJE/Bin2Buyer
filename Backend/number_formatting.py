from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


def _decimal(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError, AttributeError):
        return None
    return number if number.is_finite() else None


def format_quantity(value):
    number = _decimal(value)
    if number is None:
        return ""
    return format(number, ".3f").rstrip("0").rstrip(".")


def format_inr(value):
    number = _decimal(value)
    if number is None:
        return "₹—"
    number = number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    rendered = format(abs(number), ".2f")
    integer, fraction = rendered.split(".")
    if len(integer) > 3:
        prefix = integer[:-3]
        prefix = ",".join(prefix[i:i + 2] for i in range(0, len(prefix), 2))
        integer = prefix + "," + integer[-3:]
    return f"₹{'-' if number < 0 else ''}{integer}.{fraction}"
