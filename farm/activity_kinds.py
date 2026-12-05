"""What each field activity type allows, declared once.

Services, forms, the Laporan Kerja tabs and the Ringkasan weekly strip all read this table, so adding or
changing a type touches one place:

- `kind(activity_type)` / `by_tab(key)` return the `ActivityKind` for a type or a Laporan Kerja tab key.
- `KINDS` keeps the tab order.
"""

from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _l

from .models import ActivityLog, InputItem

A = ActivityLog.ActivityType
I = InputItem.ItemType

# Where the cost of a used input lands (rule 11).
INPUT_EXPENSE_CATEGORY = {I.FERTILIZER: "PUPUK", I.PESTICIDE: "PESTISIDA", I.SEED: "BIBIT"}

_INPUT_FORM = ("cycle", "logged_at", "input_item", "quantity", "application_method", "notes")
_DURATION = ("duration_minutes", "duration_unit")


@dataclass(frozen=True)
class ActivityKind:
    type: str
    tab: str  # Laporan Kerja tab key
    label: object
    form_fields: tuple[str, ...]  # fields shown in the single-cycle form
    editable: tuple[str, ...]  # Fields that may be changed later without delete and re-enter
    input_type: str | None = None  # the InputItem type it consumes
    input_required: bool = False
    duration: bool = False  # rule 15
    photo: bool = False  # rule 15
    multi: bool = False  # May be logged for several cycles at once
    quantity: bool = True
    on_recently_closed: bool = False  # May be logged on a cycle closed at CLEARING within the window

    @property
    def uses_input(self) -> bool:
        return self.input_type is not None


KINDS = (
    ActivityKind(A.FERTILIZER, "pemupukan", _l("Pemupukan"), _INPUT_FORM, ("application_method", "notes"),
                 input_type=I.FERTILIZER, multi=True),
    ActivityKind(A.PESTICIDE, "pestisida", _l("Pestisida"), _INPUT_FORM, ("application_method", "notes"),
                 input_type=I.PESTICIDE, multi=True),
    ActivityKind(A.IRRIGATION, "irigasi", _l("Irigasi"),
                 ("cycle", "logged_at", "quantity", "unit", *_DURATION, "application_method", "notes"),
                 ("application_method", "notes"), duration=True, multi=True),
    ActivityKind(A.SCOUTING, "scouting", _l("Pengamatan"),  # Indonesian for scouting
                 ("cycle", "logged_at", "finding", "severity", "photo", "notes"),
                 ("finding", "severity", "notes", "photo"), photo=True, quantity=False),
    ActivityKind(A.SEEDING, "penanaman", _l("Penanaman"), _INPUT_FORM, ("application_method", "notes"),
                 input_type=I.SEED, input_required=True, multi=True),
    ActivityKind(A.OTHER, "lainnya", _l("Lainnya"),
                 ("cycle", "logged_at", "task_name", *_DURATION, "worker_count", "photo", "notes"),
                 ("task_name", "notes", "photo"), duration=True, photo=True, multi=True, quantity=False,
                 on_recently_closed=True),
)
_BY_TYPE = {k.type: k for k in KINDS}
_BY_TAB = {k.tab: k for k in KINDS}


def kind(activity_type) -> ActivityKind | None:
    return _BY_TYPE.get(activity_type)


def by_tab(key) -> ActivityKind | None:
    return _BY_TAB.get(key)
