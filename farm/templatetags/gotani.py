"""Display filters: `Rp15.000` / `Rp15,000` by active language (whole Rupiah, ROUND_HALF_UP), kg and percentages."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import template

register = template.Library()


def _dec(value):
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _seps():
    from core.numbers import separators

    return separators()


def _thousands(n: Decimal) -> str:
    return f"{int(n):,}".replace(",", _seps()[0])


@register.filter
def rupiah(value):
    d = _dec(value)
    if d is None:
        return "-"
    whole = d.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    sign = "-" if whole < 0 else ""
    return f"{sign}Rp{_thousands(abs(whole))}"


@register.filter
def kg(value):
    """1500.250 → '1.500,25'; trailing zeros trimmed."""
    d = _dec(value)
    if d is None:
        return "-"
    d = d.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    sign = "-" if d < 0 else ""
    d = abs(d)
    whole = int(d)
    frac = f"{d - whole:f}"[2:].rstrip("0") if d != whole else ""
    return f"{sign}{_thousands(Decimal(whole))}" + (f"{_seps()[1]}{frac}" if frac else "")


@register.filter
def idnum(value, places=3):
    """Pre-fill for a `data-num` input: `25000.00` → `25.000`, `0.500` → `0,5`."""
    from core.numbers import format_id_decimal

    return format_id_decimal(value, int(places)) if _dec(value) is not None else ""


@register.filter
def pct(value, places=1):
    d = _dec(value)
    if d is None:
        return "-"
    if places == "auto":  # as typed: up to 2 decimals, no trailing zeros (2,5% / 10%)
        d = d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        text = f"{d:f}".rstrip("0").rstrip(".") if "." in f"{d:f}" else f"{d:f}"
        return text.replace(".", _seps()[1]) + "%"
    q = Decimal(1).scaleb(-int(places))
    return f"{d.quantize(q, rounding=ROUND_HALF_UP)}".replace(".", _seps()[1]) + "%"


def duration_text(minutes):
    """45 -> "45 mnt", 120 -> "2 jam", 90 -> "1 jam 30 mnt"."""
    from django.utils.translation import gettext

    if minutes in (None, ""):
        return "-"
    h, m = divmod(int(minutes), 60)
    parts = ([f"{h} {gettext('jam')}"] if h else []) + ([f"{m} {gettext('mnt')}"] if m or not h else [])
    return " ".join(parts)


@register.filter
def duration(minutes):
    return duration_text(minutes)


@register.filter
def pvalue(value):
    """p of an F test: four decimals in the user's format, "< 0,0001" below that (never a bare 0,0000)."""
    if value is None:
        return ""
    if value < 0.0001:
        return "< " + idnum(Decimal("0.0001"), 4)
    return idnum(Decimal(str(round(value, 4))), 4)


UNIT_LABELS = {"KG": "kg", "G": "g", "L": "L", "ML": "mL"}


@register.filter
def unitlabel(value):
    """Units the way they are written (kg, g, L, mL), not the stored codes KG / G."""
    return UNIT_LABELS.get(str(value).upper(), value) if value else value


@register.filter
def rolename(value):
    from farm.access import role_name

    return role_name(value)


@register.filter
def person(user):
    """A user as people know them: full name, else username, else "-"."""
    if not user:
        return "-"
    return user.get_full_name() or user.username
