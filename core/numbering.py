"""Document numbers per farm: POS `<CODE>-YYYYMMDD-####`, invoices `INV-<CODE>-YYYYMM-####`.

One interface for both series:
- `farm_code(farm)` is the code in every number (farm #1 is GT).
- `next_in_series(model, field, prefix)` is the next free number after the highest one with that prefix.
- `claim(attempt)` runs `attempt` in a savepoint and retries on a duplicate number, so two documents
 numbered at the same moment (also the first of a day or month, when there is no row to lock) both get
 their own number instead of one failing.
"""

from collections.abc import Callable
from typing import TypeVar

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils.translation import gettext as _

T = TypeVar("T")
DEFAULT_CODE = "GT"
MAX_PER_SERIES = 9999
RETRIES = 5


def farm_code(farm=None) -> str:
    if farm is None:
        from core.tenancy import current_farm

        farm = current_farm()
    return (farm.code if farm else "") or DEFAULT_CODE


def next_in_series(model, field: str, prefix: str, *, limit_message: str) -> str:
    last = (model.all_farms.filter(**{f"{field}__startswith": prefix})
            .order_by(f"-{field}").values_list(field, flat=True).first())
    seq = int(last[len(prefix):]) + 1 if last else 1
    if seq > MAX_PER_SERIES:
        raise ValidationError(limit_message)
    return f"{prefix}{seq:04d}"


def claim(attempt: Callable[[], T], *, failure_message: str | None = None) -> T:
    """Run `attempt` (which numbers and writes one row) until it does not collide on the unique number."""
    for _i in range(RETRIES):
        try:
            with transaction.atomic():  # savepoint: a duplicate only undoes this write
                return attempt()
        except IntegrityError:
            continue
    raise ValidationError(failure_message or _("Gagal membuat nomor dokumen, silakan coba lagi."))
