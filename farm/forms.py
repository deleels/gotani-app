"""Input forms for farm operations. Forms only parse/clean input; every rule
is enforced by `farm.services` / `inventory.services`."""

from django.utils.translation import gettext as _, gettext_lazy as _l
from decimal import Decimal

from django import forms
from django.utils import timezone

from core.forms import DateInput, apply_select_prompts
from core.numbers import IDDecimalField
from inventory.models import SpoilageRecord, StockLot

from .activity_kinds import kind as activity_kind
from .models import (
    ActivityLog,
    CropCycle,
    Expense,
    ExpenseCategory,
    FarmElement,
    InputItem,
    PaymentMethod,
    PreHarvestChecklistItem,
    Supplier,
    Unit,
    Variety,
)

INPUT_CSS = "app-field"  # Design-system field (gotani.css)


class StyledForm(forms.Form):
    """Applies Tailwind classes; accepts (and ignores by default) the `roles` kwarg.

    `show_when = {"field": "other=VALUE|VALUE2"}` shows a field's row only while another field has one of the
    values (forms.js hides and disables it otherwise, so it is not submitted)."""

    show_when: dict = {}

    def __init__(self, *args, roles=None, **kwargs):
        self.roles = roles
        super().__init__(*args, **kwargs)
        for name, cond in self.show_when.items():
            if name in self.fields:
                self.fields[name].show_when = cond
        apply_select_prompts(self)
        for field in self.fields.values():
            if isinstance(field.widget, (forms.CheckboxInput, forms.RadioSelect, forms.CheckboxSelectMultiple)):
                continue
            field.widget.attrs.setdefault("class", INPUT_CSS)


class SupplierInput(forms.TextInput):
    """A text box with the active suppliers as suggestions; a new name creates a supplier on save."""

    def render(self, name, value, attrs=None, renderer=None):
        from django.utils.html import format_html, format_html_join

        attrs = dict(attrs or {})
        list_id = f"{attrs.get('id') or name}_list"
        attrs.update(list=list_id, autocomplete="off")
        names = Supplier.objects.filter(is_active=True).values_list("name", flat=True)
        options = format_html_join("", '<option value="{}"></option>', ((n,) for n in names))
        return format_html('{}<datalist id="{}">{}</datalist>', super().render(name, value, attrs, renderer),
                           list_id, options)


def supplier_field(label):
    return forms.CharField(label=label, max_length=150, required=False, widget=SupplierInput(),
                           help_text=_l("Pilih dari daftar atau ketik nama baru untuk menambah pemasok."))


def qty_field(label, required=True, min_value=Decimal("0.001")):
    return IDDecimalField(label=label, max_digits=10, decimal_places=3, min_value=min_value, required=required,
                          kind="kg")


def money_field(label, required=True, kind="money"):
    """`kind="money"` = whole-Rupiah input; `"money2"` also allows `,xx` (input purchase costs)."""
    return IDDecimalField(label=label, max_digits=14, decimal_places=2, min_value=Decimal("0.01"),
                          required=required, kind=kind)


# Short unit names shown next to a quantity (the stored values stay L / mL / KG / G).
UNIT_SHORT = {Unit.L: "L", Unit.ML: "mL", Unit.KG: "kg", Unit.G: "g"}


def follow_unit(field, select_id, items):
    """The quantity's unit suffix follows the chosen input item (its own unit; no conversion, rule 11)."""
    field.widget.unit = None
    field.widget.unit_from = select_id
    field.widget.units = {str(i.pk): UNIT_SHORT.get(i.unit, i.unit) for i in items}


def join_unit(form, number, unit):
    """Draw a choosable unit as a compact select joined to the number field (_form_fields.html)."""
    form.fields[number].widget.unit = None
    form.fields[number].unit_field = unit
    form.fields[unit].joined_into = number
    form.fields[unit].widget.attrs.update({"class": "app-field app-field--unit", "aria-label": str(form.fields[unit].label)})


# Durations in menit or jam, harvest age in hari or minggu; stored as whole minutes / days.
DURATION_UNITS = [("min", _l("menit")), ("h", _l("jam"))]
AGE_UNITS = [("d", _l("hari")), ("w", _l("minggu"))]


def to_minutes(value, unit):
    if value in (None, ""):
        return None
    minutes = Decimal(value) * (60 if unit == "h" else 1)
    if minutes <= 0 or minutes != minutes.to_integral_value():
        raise forms.ValidationError(_("Durasi harus menit utuh, misalnya 1,5 jam atau 90 menit."))
    return int(minutes)


def to_days(value, unit):
    if value in (None, ""):
        return None
    days = int(value) * (7 if unit == "w" else 1)
    if days <= 0:
        raise forms.ValidationError(_("Umur panen harus lebih dari 0."))
    return days


def duration_field(label, required=False):
    return IDDecimalField(label=label, max_digits=7, decimal_places=2, min_value=Decimal("0.01"), required=required, kind="kg")


def unit_choice(label, choices, initial):
    return forms.ChoiceField(label=label, choices=choices, required=False, initial=initial)


class DateTimeInput(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%dT%H:%M", **kwargs)


class ElementForm(StyledForm):
    name = forms.CharField(label=_l("Nama lingkungan"), max_length=100)
    element_type = forms.ChoiceField(label=_l("Jenis"), choices=FarmElement.ElementType.choices)
    area_m2 = IDDecimalField(label=_l("Luas (m²)"), max_digits=10, decimal_places=2, min_value=Decimal("0.01"), kind="m2")

    def clean_name(self):
        return self.cleaned_data["name"].strip()  # uniqueness is checked by the service


class ElementEditForm(ElementForm):
    """Edit name, area and (without an active cycle) type."""


class InputItemForm(StyledForm):
    show_when = {"phi_days": "item_type=PESTICIDE"}
    name = forms.CharField(label=_l("Nama saprodi"), max_length=100)
    item_type = forms.ChoiceField(label=_l("Jenis"), choices=InputItem.ItemType.choices)
    unit = forms.ChoiceField(label=_l("Satuan"), choices=Unit.choices)
    min_alert_qty = IDDecimalField(label=_l("Batas stok menipis"), max_digits=10, decimal_places=3,
                                   min_value=Decimal("0"), required=False, kind="kg")
    first_qty = qty_field(_l("Pembelian pertama: jumlah (opsional)"), required=False)
    first_cost_per_unit_idr = money_field(_l("Harga per satuan"), required=False, kind="money2")
    supplier = supplier_field(_l("Pemasok (opsional)"))
    phi_days = forms.IntegerField(label=_l("Masa henti (hari, opsional)"), min_value=0, max_value=365, required=False,
                                  help_text=_l("Dari label pestisida: jarak hari dari semprot terakhir sampai panen."))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("min_alert_qty", "first_qty"):  # in the item's own unit, not kg
            self.fields[name].widget.unit = None


class VarietyForm(StyledForm):
    name = forms.CharField(label=_l("Nama varietas"), max_length=100)
    crop = forms.CharField(label=_l("Tanaman"), max_length=100)
    days_to_harvest = forms.IntegerField(label=_l("Umur panen (opsional)"), min_value=1, required=False)
    age_unit = unit_choice(_l("Satuan umur panen"), AGE_UNITS, "d")
    kc = IDDecimalField(label=_l("Koefisien tanaman Kc (opsional)"), max_digits=4, decimal_places=2,
                        min_value=Decimal("0.1"), max_value=Decimal("2"), required=False, kind="kg",
                        help_text=_l("Contoh: cabai 1,05 · melon 1,0 · kakao 1,0 (FAO-56, fase tengah)."))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kc"].widget.unit = None
        days = self.initial.get("days_to_harvest")
        if days and not self.is_bound and int(days) % 7 == 0:  # shown in the unit that divides cleanly
            self.initial["days_to_harvest"], self.initial["age_unit"] = int(days) // 7, "w"
        join_unit(self, "days_to_harvest", "age_unit")

    def clean(self):
        data = super().clean()
        if "days_to_harvest" in data:
            try:
                data["days_to_harvest"] = to_days(data.get("days_to_harvest"), data.get("age_unit"))
            except forms.ValidationError as e:
                self.add_error("days_to_harvest", e)
        return data

    notes = forms.CharField(label=_l("Catatan budidaya (opsional)"), required=False,
                            widget=forms.Textarea(attrs={"rows": 3}),
                            help_text=_l("Jarak tanam, pupuk dasar, hama yang sering muncul. Tampil di halaman siklus."))


class StartCycleForm(StyledForm):
    element = forms.ModelChoiceField(label=_l("Lingkungan"), queryset=FarmElement.objects.none())
    variety = forms.ModelChoiceField(label=_l("Varietas"), queryset=Variety.objects.all())
    planting_start_date = forms.DateField(
        label=_l("Tanggal mulai tanam"), initial=timezone.localdate,
        widget=DateInput(attrs={"type": "date"}),
    )
    area_m2 = IDDecimalField(label=_l("Luas tanam (m², opsional)"), max_digits=12, decimal_places=2,
                             min_value=Decimal("0.01"), required=False, kind="kg",
                             help_text=_l("Wajib bila lingkungan ini sudah ditanami tanaman lain. Kosong = seluruh (sisa) lingkungan."))
    planted_qty = forms.IntegerField(label=_l("Jumlah tanaman"), min_value=1, required=False)
    planted_unit = forms.ChoiceField(label=_l("Satuan"), choices=CropCycle.PlantedUnit.choices,
                                     initial=CropCycle.PlantedUnit.PLANT, required=False)
    expected_harvest_date = forms.DateField(
        label=_l("Perkiraan panen"), required=False, widget=DateInput(attrs={"type": "date"}),
        help_text=_l("Kosongkan untuk memakai umur panen varietas."),
    )
    expected_yield_kg = qty_field(_l("Perkiraan hasil (kg)"), required=False, min_value=Decimal("0"))
    treatment = forms.CharField(label=_l("Perlakuan (opsional)"), max_length=120, required=False,
                                help_text=_l("Misalnya: paranet 50%, AB Mix, atau varietas pembanding."))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        join_unit(self, "planted_qty", "planted_unit")
        self.fields["element"].queryset = FarmElement.objects.filter(is_active=True)  # Several crops allowed
        self.fields["area_m2"].widget.unit = None


class EstimatesForm(StyledForm):
    planted_qty = forms.IntegerField(label=_l("Jumlah tanaman"), min_value=1, required=False)
    expected_harvest_date = forms.DateField(label=_l("Perkiraan panen"), required=False,
                                            widget=DateInput(attrs={"type": "date"}))
    expected_yield_kg = qty_field(_l("Perkiraan hasil (kg)"), required=False, min_value=Decimal("0"))
    treatment = forms.CharField(label=_l("Perlakuan"), max_length=120, required=False)


class PreHarvestForm(StyledForm):
    cycle = forms.ModelChoiceField(label=_l("Siklus"), queryset=CropCycle.objects.none())
    notes = forms.CharField(label=_l("Catatan"), required=False, widget=forms.Textarea(attrs={"rows": 2}))
    YES, NO = "YES", "NO"

    def __init__(self, *args, **kwargs):
        """One required Ya / Tidak question per active checklist line."""
        super().__init__(*args, **kwargs)
        self.fields["cycle"].queryset = CropCycle.objects.filter(is_active=True).select_related("element", "variety")
        notes = self.fields.pop("notes")
        self.lines = list(PreHarvestChecklistItem.objects.filter(is_active=True))
        for line in self.lines:
            self.fields[f"line_{line.pk}"] = forms.ChoiceField(
                label=str(line), choices=[(self.YES, _("Ya")), (self.NO, _("Tidak"))], widget=forms.RadioSelect,
                error_messages={"required": _("Jawab Ya atau Tidak.")})
        self.fields["notes"] = notes

    def clean(self):
        data = super().clean()
        data["items"] = [line for line in self.lines if data.get(f"line_{line.pk}") == self.YES]
        data["failed_items"] = [line for line in self.lines if data.get(f"line_{line.pk}") == self.NO]
        return data


class ActivityForm(StyledForm):
    cycle = forms.ModelChoiceField(
        label=_l("Siklus"), queryset=CropCycle.objects.filter(is_active=True).select_related("element", "variety")
    )
    activity_type = forms.ChoiceField(label=_l("Jenis kegiatan"), choices=ActivityLog.ActivityType.choices)
    input_item = forms.ModelChoiceField(
        label=_l("Saprodi (opsional)"), queryset=InputItem.objects.all(), required=False
    )
    quantity = qty_field(_l("Jumlah"), required=False, min_value=Decimal("0"))
    unit = forms.ChoiceField(label=_l("Satuan"), choices=[("", "-")] + list(UNIT_SHORT.items()), required=False)
    application_method = forms.CharField(label=_l("Metode aplikasi"), max_length=100, required=False)
    duration_minutes = duration_field(_l("Durasi"))
    duration_unit = unit_choice(_l("Satuan durasi"), DURATION_UNITS, "min")
    photo = forms.ImageField(label=_l("Foto"), required=False)
    notes = forms.CharField(label=_l("Catatan"), required=False, widget=forms.Textarea(attrs={"rows": 2}))
    finding = forms.ChoiceField(label=_l("Temuan"), choices=ActivityLog.Finding.choices, required=False)
    severity = forms.ChoiceField(label=_l("Tingkat"), choices=ActivityLog.Severity.choices, required=False,
                                 help_text=_l("Wajib kecuali temuan Normal."))
    task_name = forms.CharField(label=_l("Pekerjaan"), max_length=80, required=False,
                                help_text=_l("Contoh: penyiangan, pemangkasan, pasang ajir."))
    worker_count = forms.IntegerField(label=_l("Jumlah pekerja (opsional)"), min_value=1, required=False)
    logged_at = forms.DateTimeField(label=_l("Waktu kegiatan"), required=False, widget=DateTimeInput(),
                                    help_text=_l("Kosongkan untuk sekarang. Paling lama 3 hari ke belakang."))

    def __init__(self, *args, activity_type=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fixed_type = activity_type
        k = activity_kind(activity_type)
        if k is not None:
            self.fields["activity_type"].initial = activity_type
            self.fields["activity_type"].widget = forms.HiddenInput()
            self.fields["activity_type"].required = False  # fixed by the tab, not by the client
            keep = set(k.form_fields) | {"activity_type"}
            for name in list(self.fields):
                if name not in keep:
                    del self.fields[name]
            if "input_item" in self.fields:
                items = InputItem.objects.filter(item_type=k.input_type)
                self.fields["input_item"].queryset = items
                self.fields["input_item"].label = _("Saprodi")
                self.fields["input_item"].required = k.input_required
                follow_unit(self.fields["quantity"], "id_input_item", items)
            if activity_type == ActivityLog.ActivityType.IRRIGATION:
                self.fields["quantity"].label = _("Volume air")
                self.fields["unit"].initial = Unit.L
            if activity_type == ActivityLog.ActivityType.SCOUTING:
                self.fields["finding"].required = True
                self.fields["notes"].label = _("Catatan pengamatan")
                self.fields["notes"].help_text = _("Wajib kecuali temuan Normal.")
                self.fields["severity"].show_when = "finding=" + "|".join(
                    v for v in ActivityLog.Finding.values if v != ActivityLog.Finding.NORMAL)
            if activity_type == ActivityLog.ActivityType.OTHER:
                self.fields["task_name"].required = True
                self.fields["duration_minutes"].label = _("Durasi (opsional)")
            if k.on_recently_closed:
                from .services import cycles_open_for

                self.fields["cycle"].queryset = cycles_open_for(activity_type).select_related("element", "variety")
        if "unit" in self.fields and "quantity" in self.fields:
            join_unit(self, "quantity", "unit")
        if "duration_minutes" in self.fields:
            join_unit(self, "duration_minutes", "duration_unit")
        apply_select_prompts(self)  # again: the fields above changed after StyledForm ran

    def clean(self):
        data = super().clean()
        if self.fixed_type:
            data["activity_type"] = self.fixed_type
        nullable = ("input_item", "duration_minutes", "photo", "logged_at", "worker_count")
        for name in nullable + ("unit", "application_method", "notes", "task_name", "finding", "severity"):
            data.setdefault(name, None if name in nullable else "")
        item = data.get("input_item")
        if item and not data.get("unit"):
            data["unit"] = item.unit  # an input activity always uses the item's own unit
        if data.get("quantity") is None:
            data["quantity"] = Decimal("0")
        if data.get("duration_minutes") is not None:
            try:
                data["duration_minutes"] = to_minutes(data["duration_minutes"], data.get("duration_unit"))
            except forms.ValidationError as e:
                self.add_error("duration_minutes", e)
        return data


class ActivityEditForm(StyledForm):
    """The non-stock, non-cost fields of one report."""

    finding = forms.ChoiceField(label=_l("Temuan"), choices=ActivityLog.Finding.choices, required=False)
    severity = forms.ChoiceField(label=_l("Tingkat"), choices=[("", "-")] + list(ActivityLog.Severity.choices),
                                 required=False, help_text=_l("Wajib kecuali temuan Normal."))
    task_name = forms.CharField(label=_l("Pekerjaan"), max_length=80, required=False)
    application_method = forms.CharField(label=_l("Metode aplikasi"), max_length=100, required=False)
    photo = forms.ImageField(label=_l("Foto baru (opsional)"), required=False)
    notes = forms.CharField(label=_l("Catatan"), required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, editable=(), **kwargs):
        super().__init__(*args, **kwargs)
        for name in list(self.fields):
            if name not in editable:
                del self.fields[name]


class MultiActivityForm(StyledForm):
    """Shared fields once, then up to 10 rows of cycle + quantity (+ duration). Blank rows are skipped."""

    input_item = forms.ModelChoiceField(label=_l("Saprodi"), queryset=InputItem.objects.none(), required=False)
    unit = forms.ChoiceField(label=_l("Satuan air"), choices=list(UNIT_SHORT.items()), required=False)
    task_name = forms.CharField(label=_l("Pekerjaan"), max_length=80, required=False)
    application_method = forms.CharField(label=_l("Metode aplikasi"), max_length=100, required=False)
    duration_unit = unit_choice(_l("Satuan durasi"), DURATION_UNITS, "min")
    logged_at = forms.DateTimeField(label=_l("Waktu kegiatan"), required=False, widget=DateTimeInput(),
                                    help_text=_l("Kosongkan untuk sekarang. Paling lama 3 hari ke belakang."))
    notes = forms.CharField(label=_l("Catatan"), required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, activity_type=None, **kwargs):
        from .services import MULTI_MAX_ROWS

        super().__init__(*args, **kwargs)
        self.activity_type = activity_type
        A = ActivityLog.ActivityType
        k = activity_kind(activity_type)
        self.uses_input = bool(k and k.uses_input)
        self.uses_qty = bool(k and k.quantity)
        self.uses_duration = bool(k and k.duration)
        if self.uses_input:
            self.fields["input_item"].queryset = InputItem.objects.filter(item_type=k.input_type)
            self.fields["input_item"].required = True
        else:
            del self.fields["input_item"]
        if activity_type != A.IRRIGATION:
            del self.fields["unit"]
        else:
            self.fields["unit"].initial = Unit.L
        if not self.uses_duration:
            del self.fields["duration_unit"]
        if activity_type != A.OTHER:
            del self.fields["task_name"]
        else:
            self.fields["task_name"].required = True
            del self.fields["application_method"]
        cycles = CropCycle.objects.filter(is_active=True).select_related("element", "variety")
        self.rows = []
        for i in range(MULTI_MAX_ROWS):
            row = {"cycle": f"cycle_{i}", "qty": f"qty_{i}", "dur": f"dur_{i}"}
            self.fields[row["cycle"]] = forms.ModelChoiceField(label=_("Siklus"), queryset=cycles, required=False,
                                                              empty_label=_("Pilih siklus…"))
            if self.uses_qty:
                self.fields[row["qty"]] = qty_field(_l("Jumlah"), required=False, min_value=Decimal("0"))
                self.fields[row["qty"]].widget.unit = None
            if self.uses_duration:
                self.fields[row["dur"]] = duration_field(_("Durasi"))
                self.fields[row["dur"]].widget.unit = None
            self.rows.append(row)
        apply_select_prompts(self)
        for name, field in self.fields.items():
            field.widget.attrs.setdefault("class", INPUT_CSS)

    def shared_fields(self):
        return [self[n] for n in ("input_item", "unit", "task_name", "application_method", "duration_unit", "logged_at", "notes")
                if n in self.fields]

    def row_fields(self):
        return [[self[r[k]] for k in ("cycle", "qty", "dur") if r[k] in self.fields] for r in self.rows]

    def clean(self):
        data = super().clean()
        rows = []
        for r in self.rows:
            cycle = data.get(r["cycle"])
            qty, dur = data.get(r["qty"]), data.get(r["dur"])
            if cycle is None:
                if qty or dur:
                    raise forms.ValidationError(_("Pilih siklus untuk setiap baris yang diisi."))
                continue
            if self.uses_qty and not qty and self.activity_type != ActivityLog.ActivityType.IRRIGATION:
                raise forms.ValidationError(_("Isi jumlah untuk %(cycle)s.") % {"cycle": cycle})
            rows.append((cycle, qty, to_minutes(dur, data.get("duration_unit"))))
        data["rows"] = rows
        item = data.get("input_item")
        data["unit"] = item.unit if item else (data.get("unit") or "")
        return data


class PurchaseForm(StyledForm):
    item = forms.ModelChoiceField(label=_l("Saprodi"), queryset=InputItem.objects.all())
    qty = qty_field(_l("Jumlah"))
    cost_per_unit_idr = money_field(_l("Harga per satuan (Rp)"), kind="money2")
    supplier = supplier_field(_l("Pemasok"))
    payment_method = forms.ChoiceField(label=_l("Pembayaran"), choices=PaymentMethod.choices, required=False,
                                       initial=PaymentMethod.CASH)
    receipt = forms.FileField(label=_l("Bukti (opsional)"), required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        follow_unit(self.fields["qty"], "id_item", self.fields["item"].queryset)


class ExpenseForm(StyledForm):
    show_when = {"element": "scope=ELEMENT", "cycle": "scope=ELEMENT"}
    category = forms.ModelChoiceField(label=_l("Kategori"), queryset=ExpenseCategory.objects.all())
    scope = forms.ChoiceField(label=_l("Cakupan"), choices=Expense.Scope.choices)
    element = forms.ModelChoiceField(label=_l("Lingkungan"), queryset=FarmElement.objects.filter(is_active=True), required=False)
    cycle = forms.ModelChoiceField(
        label=_l("Siklus (opsional)"),
        queryset=CropCycle.objects.select_related("element", "variety"),
        required=False,
        help_text=_l("Kosongkan untuk membagi ke semua siklus aktif lingkungan ini menurut luas tanam."),
    )
    amount_idr = money_field(_l("Jumlah (Rp)"))
    vendor = supplier_field(_l("Pemasok / vendor"))
    narration = forms.CharField(label=_l("Keterangan"), max_length=255, required=False)
    date_incurred = forms.DateField(
        label=_l("Tanggal"), initial=timezone.localdate, widget=DateInput(attrs={"type": "date"})
    )
    payment_method = forms.ChoiceField(label=_l("Pembayaran"), choices=PaymentMethod.choices)
    receipt = forms.FileField(label=_l("Bukti (opsional)"), required=False)


class HarvestForm(StyledForm):
    cycle = forms.ModelChoiceField(label=_l("Siklus (tahap Panen)"), queryset=CropCycle.objects.none())
    high_quality_kg = qty_field(_l("Grade A / HIGH (kg)"))
    low_quality_kg = qty_field(_l("Grade B / LOW (kg)"), required=False, min_value=Decimal("0"))
    harvest_loss_kg = qty_field(_l("Susut panen (kg)"), required=False, min_value=Decimal("0"))
    number_of_bags = forms.IntegerField(label=_l("Jumlah karung"), min_value=1, required=False)
    weight_per_bag_kg = qty_field(_l("Berat per karung (kg)"), required=False)
    harvested_at = forms.DateTimeField(
        label=_l("Waktu panen"), required=False, widget=DateTimeInput(),
        help_text=_l("Kosongkan untuk waktu sekarang."),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cycle"].queryset = CropCycle.objects.filter(
            is_active=True, stage=CropCycle.Stage.HARVESTING
        ).select_related("element", "variety")


class LotChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, lot):
        return (
            _("Lot #%(pk)s · %(product)s · panen %(date)s · sisa %(left)s kg") % {
                "pk": lot.pk, "product": lot.product, "date": f"{timezone.localtime(lot.harvested_at):%d-%m-%Y}",
                "left": f"{lot.qty_remaining_kg.normalize():f}"}
        )


class SpoilageForm(StyledForm):
    lot = LotChoiceField(label=_l("Lot"), queryset=StockLot.objects.none(), empty_label="")
    qty_kg = qty_field(_l("Jumlah (kg)"))
    reason = forms.ChoiceField(label=_l("Alasan"), choices=SpoilageRecord.Reason.choices)
    notes = forms.CharField(label=_l("Catatan"), required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # FIFO order: the first lot of each product is its oldest (preselect).
        self.fields["lot"].queryset = (
            StockLot.objects.filter(qty_remaining_kg__gt=0)
            .select_related("product__variety")
            .order_by("product__variety__name", "product__grade", "harvested_at", "id")
        )


class PriceForm(StyledForm):
    selling_price_idr = money_field(_l("Harga jual per kg (Rp)"))
    min_alert_kg = qty_field(_l("Batas stok menipis (kg)"), required=False, min_value=Decimal("0"))


class StageForm(forms.Form):
    stage = forms.ChoiceField(choices=CropCycle.Stage.choices)


class SupplierForm(StyledForm):
    supplier = forms.IntegerField(required=False, widget=forms.HiddenInput())
    name = forms.CharField(label=_l("Nama pemasok"), max_length=150)
    phone = forms.CharField(label=_l("Telepon (opsional)"), max_length=30, required=False)
    notes = forms.CharField(label=_l("Catatan (opsional)"), required=False,
                            widget=forms.Textarea(attrs={"rows": 3}))
