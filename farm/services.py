"""Farm domain services.

Views stay thin: every rule, cost computation and stock mutation lives here.
Domain violations raise `django.core.exceptions.ValidationError` with a
Bahasa Indonesia message suitable for display.
"""

from django.utils.translation import gettext as _
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max, Sum
from django.utils import timezone

from core.windows import BACKDATE_DAYS as ACTIVITY_BACKDATE_DAYS, backdate_limit
from inventory.models import Grade, Product, StockLedger, StockLot
from inventory.services import move_lot_stock

from .activity_kinds import INPUT_EXPENSE_CATEGORY, kind as activity_kind
from .bootstrap import ROLE_MANAGER, ROLE_OWNER, require_finance, require_finance_if_given, user_has_role
from .models import (
    ActivityLog,
    CropCycle,
    Expense,
    ExpenseCategory,
    FarmElement,
    HarvestBatch,
    InputItem,
    InputLedger,
    InputPurchase,
    PreHarvestCheck,
    PreHarvestChecklistItem,
    Supplier,
    Variety,
)

ZERO = Decimal("0")
MONEY_STEP = Decimal("0.01")
QTY_STEP = Decimal("0.001")


def q_money(value) -> Decimal:
    return Decimal(value).quantize(MONEY_STEP, rounding=ROUND_HALF_UP)


def q_qty(value) -> Decimal:
    return Decimal(value).quantize(QTY_STEP, rounding=ROUND_HALF_UP)


require_approver = require_finance  # rule 9: only OWNER/MANAGER approve, reject or revert expenses


# ---------------------------------------------------------------------------
# Elements & cycles
# ---------------------------------------------------------------------------


@transaction.atomic
def set_element_active(element: FarmElement, is_active: bool, actor=None) -> FarmElement:
    require_finance_if_given(actor)
    element = FarmElement.objects.select_for_update().get(pk=element.pk)
    if not is_active and element.cycles.filter(is_active=True).exists():
        raise ValidationError(
            _("Lingkungan %(name)s masih memiliki siklus tanam aktif; tutup siklusnya terlebih dahulu.") % {"name": element.name}
        )
    element.is_active = is_active
    element.save(update_fields=["is_active"])
    return element


def element_has_history(element: FarmElement) -> bool:
    """A lingkungan that ever had a cycle, an expense or a map polygon is archived, never deleted."""
    return element.cycles.exists() or element.expenses.exists() or element.polygons.exists()


@transaction.atomic
def delete_element(element: FarmElement, user=None) -> None:
    from core.audit import log_event

    require_finance_if_given(user)
    element = FarmElement.objects.select_for_update().get(pk=element.pk)
    if element_has_history(element):
        raise ValidationError(_("Lingkungan %(name)s punya riwayat; arsipkan saja agar laporan lama tetap utuh.")
                              % {"name": element.name})
    log_event(user, "ELEMENT_DELETE", element, _("Lingkungan %(name)s dihapus") % {"name": element.name})
    element.delete()


def _clean_element(name, area_m2, exclude_pk=None):
    name = (name or "").strip()
    if not name:
        raise ValidationError(_("Nama lingkungan wajib diisi."))
    if FarmElement.objects.filter(name__iexact=name).exclude(pk=exclude_pk).exists():
        raise ValidationError(_("Nama lingkungan sudah dipakai."))
    area = Decimal(area_m2).quantize(Decimal("0.01"))
    if area <= 0:
        raise ValidationError(_("Luas harus lebih dari 0."))
    return name, area


@transaction.atomic
def create_element(*, name: str, area_m2, element_type: str, user=None) -> FarmElement:
    """A new lingkungan tumbuh; name unique per farm, audited."""
    from core.audit import log_event

    require_finance_if_given(user)
    name, area = _clean_element(name, area_m2)
    if element_type not in FarmElement.ElementType.values:
        raise ValidationError(_("Jenis lingkungan tidak dikenal."))
    element = FarmElement.objects.create(name=name, area_m2=area, element_type=element_type)
    log_event(user, "ELEMENT_CREATE", element, _("Lingkungan %(name)s ditambahkan") % {"name": element.name})
    return element


@transaction.atomic
def update_element(element: FarmElement, *, name: str, area_m2, element_type: str, user=None) -> FarmElement:
    """Rename / resize an element. The type changes only while no cycle is active; audited."""
    from core.audit import log_event

    require_finance_if_given(user)
    element = FarmElement.objects.select_for_update().get(pk=element.pk)
    name, area = _clean_element(name, area_m2, exclude_pk=element.pk)
    if element_type != element.element_type and element.cycles.filter(is_active=True).exists():
        raise ValidationError(_("Jenis lingkungan hanya bisa diubah saat tidak ada siklus tanam aktif."))
    crops = sum((c.area_m2 for c in element.cycles.filter(is_active=True) if c.area_m2), Decimal("0"))
    if area < crops:
        raise ValidationError(_("Luas tidak boleh lebih kecil dari luas tanam yang sedang dipakai (%(m2)s m²).") % {"m2": crops})
    fields = ("name", "area_m2", "element_type")
    before = {f: getattr(element, f) for f in fields}
    element.name, element.area_m2, element.element_type = name, area, element_type
    after = {f: getattr(element, f) for f in fields}
    changed = [f for f in fields if before[f] != after[f]]
    if changed:
        element.save(update_fields=changed)
        log_event(user, "ELEMENT_EDIT", element, _("Lingkungan %(name)s diubah") % {"name": element.name},
                  before={f: before[f] for f in changed}, after={f: after[f] for f in changed})
    return element


# --- Suppliers ------------------------------------------------------------


def resolve_supplier(value) -> Supplier | None:
    """A Supplier, or a typed name: an existing supplier (any case) is reused, a new name becomes a new row."""
    if value is None or isinstance(value, Supplier):
        return value
    name = str(value).strip()[:150]
    if not name:
        return None
    existing = Supplier.objects.filter(name__iexact=name).first()
    return existing or Supplier.objects.create(name=name)


@transaction.atomic
def save_supplier(supplier: Supplier | None, *, name: str, phone: str = "", notes: str = "", user=None) -> Supplier:
    from core.audit import log_event

    name = (name or "").strip()
    if not name:
        raise ValidationError(_("Nama pemasok wajib diisi."))
    clash = Supplier.objects.filter(name__iexact=name)
    if supplier is not None:
        clash = clash.exclude(pk=supplier.pk)
    if clash.exists():
        raise ValidationError(_("Nama pemasok sudah dipakai."))
    if supplier is None:
        return Supplier.objects.create(name=name, phone=(phone or "").strip(), notes=(notes or "").strip())
    supplier = Supplier.objects.select_for_update().get(pk=supplier.pk)
    before = {"name": supplier.name, "phone": supplier.phone, "notes": supplier.notes}
    supplier.name, supplier.phone, supplier.notes = name, (phone or "").strip(), (notes or "").strip()
    supplier.save(update_fields=["name", "phone", "notes"])
    after = {"name": supplier.name, "phone": supplier.phone, "notes": supplier.notes}
    changed = [f for f in before if before[f] != after[f]]
    if changed:
        log_event(user, "SUPPLIER_EDIT", supplier, _("Pemasok %(name)s diubah") % {"name": supplier.name},
                  before={f: before[f] for f in changed}, after={f: after[f] for f in changed})
    return supplier


def set_supplier_active(supplier: Supplier, is_active: bool) -> Supplier:
    supplier.is_active = is_active
    supplier.save(update_fields=["is_active"])
    return supplier


@transaction.atomic
def create_input_item(*, name: str, item_type: str, unit: str, min_alert_qty=0, first_qty=None,
                      first_cost_per_unit_idr=None, supplier=None, user=None, phi_days=None) -> InputItem:
    """New input item, optionally with its first purchase in the same step."""
    name = (name or "").strip()
    if not name:
        raise ValidationError(_("Nama saprodi wajib diisi."))
    if InputItem.objects.filter(name__iexact=name).exists():
        raise ValidationError(_("Nama saprodi sudah dipakai."))
    if bool(first_qty) != bool(first_cost_per_unit_idr):
        raise ValidationError(_("Isi jumlah dan harga pembelian pertama, atau kosongkan keduanya."))
    item = InputItem.objects.create(name=name, item_type=item_type, unit=unit, min_alert_qty=q_qty(min_alert_qty or 0),
                                    phi_days=phi_days if item_type == InputItem.ItemType.PESTICIDE else None)
    if first_qty:
        record_input_purchase(item, first_qty, first_cost_per_unit_idr, supplier=supplier, user=user)
        item.refresh_from_db()
    return item


def save_variety(variety: Variety | None, *, name: str, crop: str, days_to_harvest=None, kc=None,
                 user=None, notes=None) -> Variety:
    """Create or fix a variety in the app. Existing cycles keep their own expected dates."""
    from core.audit import log_event

    name, crop = (name or "").strip(), (crop or "").strip()
    if not name or not crop:
        raise ValidationError(_("Nama varietas dan tanaman wajib diisi."))
    clash = Variety.objects.filter(name__iexact=name)
    if variety is not None:
        clash = clash.exclude(pk=variety.pk)
    if clash.exists():
        raise ValidationError(_("Nama varietas sudah dipakai."))
    fields = ("name", "crop", "days_to_harvest", "kc", "notes")
    before = {f: getattr(variety, f) for f in fields} if variety else {}
    variety = variety or Variety()
    variety.name, variety.crop, variety.days_to_harvest, variety.kc = name, crop, days_to_harvest, kc
    if notes is not None:
        variety.notes = notes.strip()
    variety.full_clean()
    variety.save()
    if before:
        changed = [f for f in fields if before[f] != getattr(variety, f)]
        if changed:
            log_event(user, "VARIETY_EDIT", variety, _("Varietas %(name)s diubah") % {"name": variety.name},
                      before={f: before[f] for f in changed}, after={f: getattr(variety, f) for f in changed})
    return variety


@transaction.atomic
def start_cycle(element: FarmElement, variety: Variety, planting_start_date, *, planted_qty=None, planted_unit="PLANT",
                expected_harvest_date=None, expected_yield_kg=None, treatment="", area_m2=None) -> CropCycle:
    from core.services import same_farm

    same_farm(element, variety)
    element = FarmElement.objects.select_for_update().get(pk=element.pk)
    if not element.is_active:
        raise ValidationError(_("Lingkungan %(name)s tidak aktif.") % {"name": element.name})
    area = check_cycle_area(element, area_m2)  # Several crops may share a lingkungan
    if expected_harvest_date is None and variety.days_to_harvest:
        expected_harvest_date = planting_start_date + timedelta(days=variety.days_to_harvest)  # rule 13
    if planted_unit not in CropCycle.PlantedUnit.values:
        raise ValidationError(_("Satuan tanam tidak dikenal."))
    cycle = CropCycle(element=element, variety=variety, planting_start_date=planting_start_date,
                      planted_unit=planted_unit, treatment=(treatment or "").strip()[:120], area_m2=area)
    _set_estimates(cycle, planted_qty, expected_harvest_date, expected_yield_kg)
    cycle.save()
    return cycle


def check_cycle_area(element: FarmElement, area_m2):
    """A crop alone may leave its area blank (all of the lingkungan). Once another crop is active the new one
 needs its own area; at most one active crop may stay blank (it gets the rest), and the areas never exceed the
 lingkungan (with a blank one, they must leave it some room)."""
    area = Decimal(str(area_m2)).quantize(Decimal("0.01")) if area_m2 not in (None, "") else None
    if area is not None and area <= 0:
        raise ValidationError(_("Luas tanam harus lebih dari 0."))
    others = list(element.cycles.filter(is_active=True))
    if others and area is None:
        raise ValidationError(_("%(name)s sudah ditanami; isi luas tanam untuk tanaman baru ini.") % {"name": element.name})
    taken = sum((c.area_m2 for c in others if c.area_m2), Decimal("0")) + (area or Decimal("0"))
    blank = any(c.area_m2 is None for c in others) or area is None
    if taken > element.area_m2 or (blank and others and taken >= element.area_m2):
        raise ValidationError(_("Luas tanam melebihi sisa %(name)s (%(left)s m²).")
                              % {"name": element.name, "left": max(element.area_m2 - taken + (area or 0), Decimal("0"))})
    return area


def _set_estimates(cycle, planted_qty, expected_harvest_date, expected_yield_kg):
    if planted_qty is not None and int(planted_qty) <= 0:
        raise ValidationError(_("Jumlah tanaman harus lebih dari 0."))
    if expected_yield_kg is not None and Decimal(expected_yield_kg) < 0:
        raise ValidationError(_("Perkiraan hasil tidak boleh negatif."))
    if expected_harvest_date and expected_harvest_date < cycle.planting_start_date:
        raise ValidationError(_("Perkiraan panen tidak boleh sebelum tanggal mulai tanam."))
    cycle.planted_qty = planted_qty
    cycle.expected_harvest_date = expected_harvest_date
    cycle.expected_yield_kg = q_qty(expected_yield_kg) if expected_yield_kg is not None else None


def update_cycle_estimates(cycle: CropCycle, *, planted_qty=None, expected_harvest_date=None,
                           expected_yield_kg=None, treatment=None) -> CropCycle:
    _set_estimates(cycle, planted_qty, expected_harvest_date, expected_yield_kg)
    fields = ["planted_qty", "expected_harvest_date", "expected_yield_kg"]
    if treatment is not None:
        cycle.treatment = treatment.strip()[:120]
        fields.append("treatment")
    cycle.save(update_fields=fields)
    return cycle


def cycle_yield_summary(cycle: CropCycle) -> dict:
    """Rule 13: sellable kg over all batches vs `expected_yield_kg`."""
    agg = cycle.harvests.aggregate(h=Sum("high_quality_kg"), lo=Sum("low_quality_kg"), x=Sum("harvest_loss_kg"))
    high, low = agg["h"] or ZERO, agg["lo"] or ZERO
    actual = high + low
    expected = cycle.expected_yield_kg
    return {
        "actual_kg": actual, "high_kg": high, "low_kg": low, "loss_kg": agg["x"] or ZERO,
        "expected_kg": expected,
        "pct": (actual / expected * 100).quantize(Decimal("0.1")) if expected else None,
        "per_plant_kg": (actual / cycle.planted_qty).quantize(QTY_STEP) if cycle.planted_qty else None,
    }


# --- Pre-harvest checklist -------------------------------------


@transaction.atomic
def record_preharvest_check(cycle: CropCycle, checked_items, user=None, notes="", recorded_at=None,
                            failed_items=None) -> PreHarvestCheck:
    """Each active line is answered Ya (`checked_items`) or Tidak (`failed_items`). Leaving
 `failed_items` out answers every line that is not Ya with Tidak."""
    if not cycle.is_active:
        raise ValidationError(_("Siklus sudah ditutup."))
    active = list(PreHarvestChecklistItem.objects.filter(is_active=True))
    if not active:
        raise ValidationError(_("Belum ada butir cek pra-panen yang aktif."))
    active_ids = {i.pk for i in active}
    chosen = {int(getattr(i, "pk", i)) for i in checked_items}
    failed = active_ids - chosen if failed_items is None else {int(getattr(i, "pk", i)) for i in failed_items}
    if (chosen | failed) - active_ids:
        raise ValidationError(_("Butir cek tidak dikenal atau tidak aktif."))
    if chosen & failed:
        raise ValidationError(_("Satu butir hanya bisa dijawab Ya atau Tidak."))
    if active_ids - chosen - failed:
        raise ValidationError(_("Jawab setiap butir dengan Ya atau Tidak."))
    pct = (Decimal(len(chosen)) / Decimal(len(active)) * 100).quantize(MONEY_STEP, rounding=ROUND_HALF_UP)
    check = PreHarvestCheck.objects.create(cycle=cycle, completed_pct=pct, notes=notes, recorded_by=user,
                                           recorded_at=recorded_at or timezone.now())
    check.checked_items.set(chosen)
    check.failed_items.set(failed)
    return check


def latest_preharvest_check(cycle: CropCycle):
    return cycle.preharvest_checks.order_by("-recorded_at", "-id").first()


def harvest_readiness_warning(cycle: CropCycle, new_stage: str) -> str | None:
    """Soft warning (never a block) before HARVESTING without a complete checklist (rule 14)."""
    if new_stage != CropCycle.Stage.HARVESTING:
        return None
    check = latest_preharvest_check(cycle)
    if check is None:
        return _("Peringatan: belum ada cek pra-panen untuk siklus ini.")
    if check.completed_pct < 100:
        return _("Peringatan: cek pra-panen terakhir baru %(pct)s%% lengkap.") % {"pct": f"{check.completed_pct.normalize():f}"}
    return None


def _cycle_marks(cycle: CropCycle) -> dict:
    """Highest ids of everything recorded on a cycle; an undo is allowed only while they are unchanged."""
    def top(qs):
        return qs.aggregate(m=Max("id"))["m"] or 0

    return {
        "activity": top(ActivityLog.objects.filter(cycle=cycle)),
        "harvest": top(HarvestBatch.objects.filter(cycle=cycle)),
        "check": top(PreHarvestCheck.objects.filter(cycle=cycle)),
        "expense": top(Expense.objects.filter(cycle=cycle)),
    }


@transaction.atomic
def advance_cycle_stage(cycle: CropCycle, new_stage: str, actor=None, allow_skip: bool = False) -> CropCycle:
    """Move a cycle strictly forward in `CropCycle.STAGE_ORDER`.

 Only the next stage unless `allow_skip` ("Lewati tahap"); staying put or going back is not
 allowed. Reaching CLEARING closes the cycle. Logged for the undo (up to 3 calendar days).
 """
    cycle = CropCycle.objects.select_for_update().get(pk=cycle.pk)
    if new_stage not in CropCycle.STAGE_ORDER:
        raise ValidationError(_("Tahap tidak dikenal: %(new_stage)s.") % {"new_stage": new_stage})
    if not cycle.is_active:
        raise ValidationError(_("Siklus sudah ditutup; tahap tidak dapat diubah."))
    target = CropCycle.STAGE_ORDER.index(new_stage)
    if target <= cycle.stage_index:
        raise ValidationError(
            _("Tahap hanya boleh maju: %(stage)s → %(label)s ditolak.") % {"stage": cycle.get_stage_display(), "label": CropCycle.Stage(new_stage).label}
        )
    if target > cycle.stage_index + 1 and not allow_skip:
        raise ValidationError(_('Melewati tahap harus dikonfirmasi dengan mencentang "Lewati tahap".'))
    before = {"stage": cycle.stage, "is_active": cycle.is_active}
    cycle.stage = new_stage
    fields = ["stage"]
    if new_stage == CropCycle.Stage.CLEARING:
        cycle.is_active = False
        cycle.closed_at = timezone.now()
        fields += ["is_active", "closed_at"]
    cycle.save(update_fields=fields)
    from core.audit import log_event

    log_event(actor, "STAGE_ADVANCE", cycle,
              f"{cycle}: {CropCycle.Stage(before['stage']).label} → {cycle.get_stage_display()}",
              before=before, after={"stage": cycle.stage, "is_active": cycle.is_active, "marks": _cycle_marks(cycle)})
    return cycle


def last_stage_event(cycle: CropCycle):
    from core.models import AuditLog

    return (AuditLog.objects.filter(target_type="farm.cropcycle", target_id=cycle.pk,
                                    action__in=["STAGE_ADVANCE", "STAGE_UNDO"]).order_by("-id").first())


def stage_undo_block(cycle: CropCycle, today=None):
    """(advance entry, None) when the last advance can be undone now, else (entry|None, reason)."""
    entry = last_stage_event(cycle)
    if entry is None or entry.action != "STAGE_ADVANCE":
        return None, _("Tidak ada perpindahan tahap yang bisa dibatalkan.")
    today = today or timezone.localdate()
    from core.windows import CORRECTION_DAYS, within_correction_days as within_correction_window

    if not within_correction_window(entry.created_at, today):
        return entry, _("Pembatalan hanya bisa sampai %(days)s hari setelah perpindahan tahap.") % {"days": CORRECTION_DAYS}
    if _cycle_marks(cycle) != entry.after.get("marks"):
        return entry, _("Sudah ada catatan baru (kegiatan, panen, cek pra-panen, atau biaya) sejak tahap dimajukan.")
    if not cycle.is_active:
        other = CropCycle.objects.filter(element_id=cycle.element_id).exclude(pk=cycle.pk)
        if other.filter(is_active=True).exists() or other.filter(pk__gt=cycle.pk).exists():
            return entry, _("Lingkungan ini sudah punya siklus baru, jadi siklus lama tidak bisa dibuka kembali.")
    return entry, None


@transaction.atomic
def undo_last_advance(cycle: CropCycle, actor, reason: str) -> CropCycle:
    """Exception to the forward-only rule: OWNER/MANAGER may undo the *last* advance the same day, with a reason,
    while nothing was recorded since. Undoing CLEARING reopens the cycle (if the element has no new cycle)."""
    require_finance(actor, _("Hanya OWNER atau MANAGER yang dapat membatalkan perpindahan tahap."))
    if not (reason or "").strip():
        raise ValidationError(_("Alasan pembatalan wajib diisi."))
    cycle = CropCycle.objects.select_for_update().get(pk=cycle.pk)
    entry, blocked = stage_undo_block(cycle)
    if blocked:
        raise ValidationError(blocked)
    current = cycle.get_stage_display()
    cycle.stage = entry.before["stage"]
    cycle.is_active = True
    cycle.closed_at = None
    cycle.save(update_fields=["stage", "is_active", "closed_at"])
    from core.audit import log_event

    log_event(actor, "STAGE_UNDO", cycle, f"{cycle}: {current} → {cycle.get_stage_display()} (dibatalkan)",
              before={"stage": entry.after["stage"]}, after={"stage": cycle.stage}, reason=reason.strip())
    return cycle


def close_cycle(cycle: CropCycle, actor=None) -> CropCycle:
    return advance_cycle_stage(cycle, CropCycle.Stage.CLEARING, actor=actor, allow_skip=True)


def unabsorbed_cycle_cost(cycle: CropCycle) -> Decimal:
    """Approved expenses never absorbed by a harvest — write-off once closed."""
    total = Expense.objects.filter(
        cycle=cycle, status=Expense.Status.APPROVED, absorbed_by__isnull=True
    ).aggregate(s=Sum("amount_idr"))["s"]
    return total or ZERO


# ---------------------------------------------------------------------------
# Input inventory
# ---------------------------------------------------------------------------


def weighted_average_cost(stock_qty, avg_cost, qty, cost_per_unit) -> Decimal:
    """avg = (stock×avg + qty×cost) / (stock+qty); purchase cost if stock was 0."""
    stock_qty, avg_cost, qty, cost_per_unit = map(Decimal, (stock_qty, avg_cost, qty, cost_per_unit))
    if stock_qty <= 0:
        return q_money(cost_per_unit)
    return q_money((stock_qty * avg_cost + qty * cost_per_unit) / (stock_qty + qty))


_INPUT_SIGN_RULES = {
    InputLedger.MovementType.USAGE: lambda q: q < 0,
    InputLedger.MovementType.USAGE_REVERSAL: lambda q: q > 0,
    # Positive = restock; negative = cancellation of a deleted purchase.
    InputLedger.MovementType.PURCHASE: lambda q: q != 0,
}


@transaction.atomic
def move_input_stock(
    item_id: int,
    qty: Decimal,
    movement_type: str,
    reference: str = "",
    timestamp=None,
    new_avg_cost: Decimal | None = None,
) -> InputItem:
    """Single choke point for input stock (rule 13): lock, validate, mutate, log."""
    qty = q_qty(qty)
    check = _INPUT_SIGN_RULES.get(movement_type)
    if check is None:
        raise ValidationError(_("Jenis mutasi saprodi tidak dikenal: %(movement_type)s.") % {"movement_type": movement_type})
    if qty == 0 or not check(qty):
        raise ValidationError(_("Jumlah %(qty)s tidak valid untuk mutasi %(movement_type)s.") % {"qty": qty, "movement_type": movement_type})

    item = InputItem.objects.select_for_update().get(pk=item_id)
    new_stock = item.stock_qty + qty
    if new_stock < 0:
        raise ValidationError(
            _("Stok %(name)s tidak cukup: tersedia %(stock_qty)s %(unit)s, dibutuhkan %(v)s %(unit2)s.") % {"name": item.name, "stock_qty": item.stock_qty, "unit": item.unit, "v": -qty, "unit2": item.unit}
        )
    item.stock_qty = new_stock
    fields = ["stock_qty"]
    if new_avg_cost is not None:
        item.avg_cost_per_unit_idr = q_money(max(new_avg_cost, ZERO))
        fields.append("avg_cost_per_unit_idr")
    item.save(update_fields=fields)
    InputLedger.objects.create(
        item=item,
        movement_type=movement_type,
        qty=qty,
        reference=reference,
        timestamp=timestamp or timezone.now(),
    )
    return item


@transaction.atomic
def record_input_purchase(
    item: InputItem, qty, cost_per_unit_idr, supplier=None, purchased_at=None, user=None,
    payment_method: str = "CASH", receipt=None,
) -> InputPurchase:
    require_finance_if_given(user)  # a purchase is money (cash-out report)
    from core.services import same_farm

    same_farm(item, supplier if isinstance(supplier, Supplier) else None)
    qty, cost = q_qty(qty), q_money(cost_per_unit_idr)
    if qty <= 0:
        raise ValidationError(_("Jumlah pembelian harus lebih dari 0."))
    if cost <= 0:
        raise ValidationError(_("Harga per satuan harus lebih dari 0."))
    purchased_at = purchased_at or timezone.now()

    locked = InputItem.objects.select_for_update().get(pk=item.pk)
    avg = weighted_average_cost(locked.stock_qty, locked.avg_cost_per_unit_idr, qty, cost)
    purchase = InputPurchase.objects.create(
        item=locked,
        qty=qty,
        cost_per_unit_idr=cost,
        supplier=resolve_supplier(supplier),
        purchased_at=purchased_at,
        recorded_by=user,
        payment_method=payment_method or "CASH",
        receipt=receipt or "",
    )
    move_input_stock(
        locked.pk,
        qty,
        InputLedger.MovementType.PURCHASE,
        reference=f"PUR-{purchase.pk}",
        timestamp=purchased_at,
        new_avg_cost=avg,
    )
    return purchase


@transaction.atomic
def delete_input_purchase(purchase: InputPurchase) -> None:
    """Allowed only while no (still-existing) usage of the item happened after it."""
    purchase = InputPurchase.objects.select_for_update().get(pk=purchase.pk)
    item = InputItem.objects.select_for_update().get(pk=purchase.item_id)
    if ActivityLog.objects.filter(input_item=item, logged_at__gte=purchase.purchased_at).exists():
        raise ValidationError(
            _("Pembelian tidak dapat dihapus karena saprodi ini sudah dipakai setelah pembelian tersebut.")
        )
    remaining = item.stock_qty - purchase.qty
    if remaining < 0:
        raise ValidationError(_("Stok %(name)s tidak cukup untuk membatalkan pembelian ini.") % {"name": item.name})
    # Reverse the weighted average; when stock returns to 0 the next purchase resets it.
    if remaining > 0:
        new_avg = (
            item.stock_qty * item.avg_cost_per_unit_idr - purchase.qty * purchase.cost_per_unit_idr
        ) / remaining
    else:
        new_avg = item.avg_cost_per_unit_idr
    move_input_stock(
        item.pk,
        -purchase.qty,
        InputLedger.MovementType.PURCHASE,
        reference=f"PUR-{purchase.pk}-DEL",
        new_avg_cost=new_avg,
    )
    purchase.delete()




def check_scouting(activity_type, finding="", severity="", notes=""):
    """A scouting entry names its finding; anything but Normal needs a severity and an observation.
 An empty finding on a service call means Normal (the form always asks)."""
    Finding, Severity = ActivityLog.Finding, ActivityLog.Severity
    if activity_type != ActivityLog.ActivityType.SCOUTING:
        if finding or severity:
            raise ValidationError(_("Temuan dan tingkat hanya untuk pengamatan (scouting)."))
        return "", ""
    finding = finding or Finding.NORMAL
    if finding not in Finding.values:
        raise ValidationError(_("Temuan tidak dikenal."))
    if finding == Finding.NORMAL:
        return finding, ""
    if severity not in Severity.values:
        raise ValidationError(_("Pilih tingkat temuan (ringan, sedang atau berat)."))
    if not (notes or "").strip():
        raise ValidationError(_("Tulis apa yang diamati."))
    return finding, severity


def severe_scouting_cycles(now=None):
    """Bell: active cycles with a Berat scouting finding in the last 3 days and no newer Normal or Ringan
 scouting on that cycle. Returns [(cycle, latest severe activity)]."""
    from django.db.models import Q

    now = now or timezone.now()
    scouting = ActivityLog.objects.filter(activity_type=ActivityLog.ActivityType.SCOUTING)
    severe = (scouting.filter(cycle__is_active=True, severity=ActivityLog.Severity.SEVERE,
                              logged_at__gte=backdate_limit(now))
              .select_related("cycle__variety", "cycle__element").order_by("cycle_id", "-logged_at", "-id"))
    out, seen = [], set()
    for act in severe:
        if act.cycle_id in seen:
            continue
        seen.add(act.cycle_id)
        calm = Q(finding=ActivityLog.Finding.NORMAL) | Q(severity=ActivityLog.Severity.LIGHT)
        if not scouting.filter(calm, cycle_id=act.cycle_id, logged_at__gt=act.logged_at).exists():
            out.append((act.cycle, act))
    return out


@transaction.atomic
def update_activity_details(activity: ActivityLog, user=None, **changes) -> ActivityLog:
    """Edit only fields that touch neither stock nor cost; quantity, input and cycle still need delete and
 re-enter. Every edit goes to the audit log."""
    from core.audit import log_event

    require_finance_if_given(user)  # OWNER/MANAGER
    activity = ActivityLog.objects.select_for_update().get(pk=activity.pk)
    k = activity_kind(activity.activity_type)
    allowed = k.editable if k else ()
    unknown = set(changes) - set(allowed)
    if unknown:
        raise ValidationError(_("Kolom ini tidak bisa diubah; hapus dan catat ulang laporannya."))
    new = {f: getattr(activity, f) for f in allowed}
    new.update({k: v for k, v in changes.items() if not (k == "photo" and not v)})
    if activity.activity_type == ActivityLog.ActivityType.SCOUTING:
        new["finding"], new["severity"] = check_scouting(activity.activity_type, new["finding"], new["severity"],
                                                         new["notes"])
    if activity.activity_type == ActivityLog.ActivityType.OTHER:
        new["task_name"] = (new["task_name"] or "").strip()
        if not new["task_name"] or len(new["task_name"]) > 80:
            raise ValidationError(_("Isi nama pekerjaan (paling banyak 80 huruf)."))
    changed = [f for f in allowed if new[f] != getattr(activity, f)]
    if not changed:
        return activity
    before = {f: str(getattr(activity, f)) for f in changed}
    for f in changed:
        setattr(activity, f, new[f])
    activity.save(update_fields=changed)
    log_event(user, "ACTIVITY_EDIT", activity, _("Laporan %(what)s diubah") % {"what": activity},
              before=before, after={f: str(getattr(activity, f)) for f in changed})
    return activity


MULTI_MAX_ROWS = 10

@transaction.atomic
def log_activities_multi(activity_type: str, rows, *, input_item=None, unit="", application_method="", notes="",
                         logged_at=None, task_name="", user=None):
    """One report for several cycles. `rows` = [(cycle, quantity, duration_minutes)]. All or nothing:
 each row runs the normal log_activity rules; a short input stock rejects the whole batch with the shortfall."""
    k = activity_kind(activity_type)
    if k is None or not k.multi:
        raise ValidationError(_("Jenis laporan ini tidak bisa dicatat untuk banyak siklus sekaligus."))
    rows = list(rows)
    if not rows:
        raise ValidationError(_("Isi minimal satu baris siklus."))
    if len(rows) > MULTI_MAX_ROWS:
        raise ValidationError(_("Paling banyak %(n)s baris sekaligus.") % {"n": MULTI_MAX_ROWS})
    cycle_ids = [c.pk for c, _q, _d in rows]
    if len(set(cycle_ids)) != len(cycle_ids):
        raise ValidationError(_("Setiap siklus hanya boleh muncul sekali."))
    if input_item is not None:
        total = sum((q_qty(q or 0) for _c, q, _d in rows), ZERO)
        stock = InputItem.objects.select_for_update().get(pk=input_item.pk).stock_qty
        if total > stock:
            raise ValidationError(
                _("Stok %(name)s kurang %(short)s %(unit)s (dibutuhkan %(total)s, tersedia %(stock)s).")
                % {"name": input_item.name, "short": f"{(total - stock).normalize():f}", "unit": input_item.unit,
                   "total": f"{total.normalize():f}", "stock": f"{stock.normalize():f}"})
    out = []
    for cycle, quantity, duration in rows:
        try:
            out.append(log_activity(
                cycle, activity_type, quantity=quantity or ZERO, unit=unit, input_item=input_item,
                application_method=application_method, notes=notes, logged_at=logged_at, user=user,
                duration_minutes=duration, task_name=task_name))
        except ValidationError as exc:
            raise ValidationError(f"{cycle}: {' '.join(exc.messages)}")
    return out


def recently_closed_q():
    """Cycles closed at CLEARING within the back-dating window (Lainnya clean-up may still be logged)."""
    from django.db.models import Q

    return Q(stage=CropCycle.Stage.CLEARING, closed_at__gte=backdate_limit())


def cycles_open_for(activity_type):
    """Cycles an activity of this type may be logged on: active ones, plus recently closed for Lainnya."""
    from django.db.models import Q

    k = activity_kind(activity_type)
    q = Q(is_active=True) | recently_closed_q() if k and k.on_recently_closed else Q(is_active=True)
    return CropCycle.objects.filter(q)


def other_allowed_on_closed(cycle: CropCycle) -> bool:
    return CropCycle.objects.filter(recently_closed_q(), pk=cycle.pk).exists()


def check_activity_time(cycle: CropCycle, logged_at=None, limit_backdate: bool = True):
    """When the work was done. Default now; at most 3 days back, never in the future, never before the
 cycle started."""
    now = timezone.now()
    if logged_at is None:
        return now
    if logged_at > now + timedelta(minutes=5):
        raise ValidationError(_("Waktu kegiatan tidak boleh di masa depan."))
    if limit_backdate and logged_at < backdate_limit(now):
        raise ValidationError(_("Waktu kegiatan paling lama %(days)s hari ke belakang.") % {"days": ACTIVITY_BACKDATE_DAYS})
    if timezone.localdate(logged_at) < cycle.planting_start_date:
        raise ValidationError(_("Waktu kegiatan tidak boleh sebelum siklus dimulai (%(date)s).")
                              % {"date": cycle.planting_start_date.strftime("%d-%m-%Y")})
    return logged_at


@transaction.atomic
def log_activity(
    cycle: CropCycle,
    activity_type: str,
    quantity=ZERO,
    unit: str = "",
    input_item: InputItem | None = None,
    application_method: str = "",
    notes: str = "",
    logged_at=None,
    user=None,
    duration_minutes=None,
    photo=None,
    limit_backdate: bool = True,
    task_name: str = "",
    worker_count=None,
    finding: str = "",
    severity: str = "",
) -> ActivityLog:
    """Log a field activity; consuming an input deducts stock and books an
 APPROVED INPUT_USAGE cycle expense of qty × avg cost."""
    from core.services import same_farm

    cycle = CropCycle.objects.select_for_update().get(pk=cycle.pk)
    same_farm(cycle, input_item)
    k = activity_kind(activity_type)
    if k is None:
        raise ValidationError(_("Jenis kegiatan tidak dikenal."))
    is_other = activity_type == ActivityLog.ActivityType.OTHER
    if not cycle.is_active and not (k.on_recently_closed and other_allowed_on_closed(cycle)):
        raise ValidationError(_("Kegiatan tidak dapat dicatat pada siklus yang sudah ditutup."))
    quantity = q_qty(quantity)
    if quantity < 0:
        raise ValidationError(_("Jumlah tidak boleh negatif."))
    # limit_backdate=False only for seed_demo history and tests of old records.
    logged_at = check_activity_time(cycle, logged_at, limit_backdate)

    expected_type = k.input_type
    if input_item is not None:
        if expected_type is None:
            raise ValidationError(_("Kegiatan ini tidak menggunakan saprodi."))
        if input_item.item_type != expected_type:
            raise ValidationError(
                _("%(name)s bukan saprodi jenis %(label)s.") % {"name": input_item.name, "label": InputItem.ItemType(expected_type).label}
            )
        if unit != input_item.unit:
            raise ValidationError(
                _("Satuan kegiatan (%(v)s) harus sama dengan satuan saprodi (%(unit)s).") % {"v": unit or '-', "unit": input_item.unit}
            )
        if quantity <= 0:
            raise ValidationError(_("Jumlah pemakaian saprodi harus lebih dari 0."))
    elif k.input_required:
        raise ValidationError(_("Penanaman benih harus memilih saprodi benih."))
    # Duration only for irrigation and Lainnya, photo only for scouting and Lainnya.
    if duration_minutes is not None:
        if not k.duration:
            raise ValidationError(_("Durasi hanya untuk kegiatan irigasi dan lainnya."))
        if int(duration_minutes) <= 0:
            raise ValidationError(_("Durasi harus lebih dari 0 menit."))
    if photo and not k.photo:
        raise ValidationError(_("Foto hanya untuk kegiatan pengamatan (scouting) dan lainnya."))
    finding, severity = check_scouting(activity_type, finding, severity, notes)
    task_name = (task_name or "").strip()
    if is_other:
        if not task_name:
            raise ValidationError(_("Isi nama pekerjaan."))
        if len(task_name) > 80:
            raise ValidationError(_("Nama pekerjaan paling banyak 80 huruf."))
        if worker_count is not None and int(worker_count) <= 0:
            raise ValidationError(_("Jumlah pekerja harus lebih dari 0."))
    elif task_name or worker_count is not None:
        raise ValidationError(_("Nama pekerjaan dan jumlah pekerja hanya untuk kegiatan lainnya."))

    activity = ActivityLog.objects.create(
        cycle=cycle,
        activity_type=activity_type,
        stage_at_activity=cycle.stage,
        input_item=input_item,
        quantity=quantity,
        unit=unit,
        application_method=application_method,
        notes=notes,
        logged_at=logged_at,
        recorded_by=user,
        duration_minutes=duration_minutes,
        photo=photo or "",
        task_name=task_name,
        worker_count=worker_count,
        finding=finding,
        severity=severity,
    )

    if input_item is not None:
        item = move_input_stock(
            input_item.pk,
            -quantity,
            InputLedger.MovementType.USAGE,
            reference=f"ACT-{activity.pk}",
            timestamp=logged_at,
        )
        amount = q_money(quantity * item.avg_cost_per_unit_idr)
        if amount > 0:
            Expense.objects.create(
                category=ExpenseCategory.objects.get(code=INPUT_EXPENSE_CATEGORY[item.item_type]),
                scope=Expense.Scope.ELEMENT,
                element=cycle.element,
                cycle=cycle,
                amount_idr=amount,
                narration=f"Pemakaian {item.name} {quantity} {item.unit}",
                date_incurred=timezone.localdate(logged_at),
                status=Expense.Status.APPROVED,
                source=Expense.Source.INPUT_USAGE,
                source_activity=activity,
                approved_by=user,
                approved_at=timezone.now(),
            )
    return activity


@transaction.atomic
def delete_activity(activity: ActivityLog, actor=None) -> None:
    """Reverse input stock and delete the usage expense — only while unabsorbed (rule 11)."""
    require_finance_if_given(actor)
    activity = ActivityLog.objects.select_for_update().get(pk=activity.pk)
    expenses = list(Expense.objects.select_for_update().filter(source_activity=activity))
    if any(e.absorbed_by_id for e in expenses):
        raise ValidationError(
            _("Kegiatan tidak dapat dihapus: biaya pemakaian inputnya sudah diserap oleh panen.")
        )
    for expense in expenses:
        expense.delete()
    if activity.input_item_id:
        move_input_stock(
            activity.input_item_id,
            activity.quantity,
            InputLedger.MovementType.USAGE_REVERSAL,
            reference=f"ACT-{activity.pk}-DEL",
        )
    activity.delete()


# ---------------------------------------------------------------------------
# Expenses
# ---------------------------------------------------------------------------


def _validate_expense_scope(scope, element, cycle) -> None:
    if scope == Expense.Scope.GENERAL:
        if element is not None or cycle is not None:
            raise ValidationError(_("Biaya umum tidak boleh terkait lingkungan atau siklus."))
    elif scope == Expense.Scope.ELEMENT:
        if element is None:
            raise ValidationError(_("Biaya lingkungan harus memilih lingkungan."))
        if cycle is not None and cycle.element_id != element.pk:
            raise ValidationError(_("Siklus tidak berada pada lingkungan yang dipilih."))
    else:
        raise ValidationError(_("Cakupan biaya tidak dikenal: %(scope)s.") % {"scope": scope})


def create_expense(
    category: ExpenseCategory,
    scope: str,
    amount_idr,
    element: FarmElement | None = None,
    cycle: CropCycle | None = None,
    **fields,
) -> Expense:
    """Create a MANUAL expense in PENDING state."""
    from core.services import same_farm

    same_farm(category, element, cycle)
    _validate_expense_scope(scope, element, cycle)
    if "vendor" in fields:
        fields["vendor"] = resolve_supplier(fields["vendor"])
    amount = q_money(amount_idr)
    if amount <= 0:
        raise ValidationError(_("Jumlah biaya harus lebih dari 0."))
    return Expense.objects.create(
        category=category,
        scope=scope,
        element=element,
        cycle=cycle,
        amount_idr=amount,
        status=Expense.Status.PENDING,
        source=Expense.Source.MANUAL,
        **fields,
    )


EDITABLE_EXPENSE_FIELDS = {
    "category", "scope", "element", "cycle", "amount_idr", "vendor", "narration",
    "date_incurred", "payment_method", "receipt",
}


@transaction.atomic
def update_expense(expense: Expense, *, actor=None, **changes) -> Expense:
    """Edit a MANUAL expense while it is PENDING or REJECTED (approved ones must be reverted first)."""
    require_finance_if_given(actor)
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    if expense.source != Expense.Source.MANUAL:
        raise ValidationError(_("Biaya pemakaian saprodi tidak dapat diubah dari menu biaya."))
    if expense.status == Expense.Status.APPROVED:
        raise ValidationError(_("Biaya yang sudah disetujui tidak dapat diubah; kembalikan ke Menunggu dulu."))
    unknown = set(changes) - EDITABLE_EXPENSE_FIELDS
    if unknown:
        raise ValidationError(_("Field tidak dapat diubah: %(join)s.") % {"join": ', '.join(sorted(unknown))})
    if "vendor" in changes:
        changes["vendor"] = resolve_supplier(changes["vendor"])
    for field, value in changes.items():
        setattr(expense, field, value)
    _validate_expense_scope(expense.scope, expense.element, expense.cycle)
    expense.amount_idr = q_money(expense.amount_idr)
    if expense.amount_idr <= 0:
        raise ValidationError(_("Jumlah biaya harus lebih dari 0."))
    expense.status = Expense.Status.PENDING
    expense.save()
    return expense


@transaction.atomic
def approve_expense(expense: Expense, user) -> Expense:
    """PENDING → APPROVED. A cycle-less ELEMENT expense attaches to the element's
 active cycle; with none it stays element overhead."""
    require_approver(user)
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    if expense.status != Expense.Status.PENDING:
        raise ValidationError(_("Hanya biaya berstatus Menunggu yang dapat disetujui."))
    actives = []
    if expense.scope == Expense.Scope.ELEMENT and expense.cycle_id is None:
        actives = list(expense.element.cycles.filter(is_active=True).order_by("planting_start_date", "pk"))
        expense.cycle = actives[0] if len(actives) == 1 else None
    expense.status = Expense.Status.APPROVED
    expense.approved_by = user
    expense.approved_at = timezone.now()
    expense.save(update_fields=["cycle", "status", "approved_by", "approved_at"])
    if len(actives) > 1:
        _split_by_area(expense, actives)
    return expense


def _split_by_area(expense: Expense, cycles) -> None:
    """One approved expense per active cycle, by area (equal when no area is known); the last part takes the
 rounding remainder so the parts add up to the amount exactly. The original becomes the first part."""
    weights = [c.effective_area_m2 or Decimal("0") for c in cycles]
    total = sum(weights, Decimal("0"))
    if total <= 0:
        weights, total = [Decimal("1")] * len(cycles), Decimal(len(cycles))
    amount, left, shares = expense.amount_idr, expense.amount_idr, []
    for w in weights[:-1]:
        part = q_money(amount * w / total)
        shares.append(part)
        left -= part
    shares.append(left)
    first = True
    for cycle, share in zip(cycles, shares):
        if first:
            expense.cycle, expense.amount_idr = cycle, share
            expense.save(update_fields=["cycle", "amount_idr"])
            first = False
            continue
        Expense.objects.create(
            category=expense.category, scope=expense.scope, element=expense.element, cycle=cycle, amount_idr=share,
            vendor=expense.vendor, narration=expense.narration, date_incurred=expense.date_incurred,
            payment_method=expense.payment_method, receipt=expense.receipt, status=Expense.Status.APPROVED,
            source=expense.source, approved_by=expense.approved_by, approved_at=expense.approved_at,
            split_from=expense, farm_id=expense.farm_id)


def _merge_split(expense: Expense) -> Expense:
    """Reverting one part puts the whole shared expense back together, while no part is absorbed."""
    root = expense.split_from or expense
    parts = list(Expense.objects.select_for_update().filter(split_from=root))
    if not parts:
        return expense
    if root.absorbed_by_id or any(p.absorbed_by_id for p in parts):
        raise ValidationError(_("Sebagian biaya bersama ini sudah diserap panen, jadi tidak bisa dikembalikan."))
    root = Expense.objects.select_for_update().get(pk=root.pk)
    root.amount_idr = root.amount_idr + sum((p.amount_idr for p in parts), Decimal("0"))
    root.cycle = None
    root.save(update_fields=["amount_idr", "cycle"])
    Expense.objects.filter(pk__in=[p.pk for p in parts]).delete()
    return root


@transaction.atomic
def reject_expense(expense: Expense, user) -> Expense:
    require_approver(user)
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    if expense.status != Expense.Status.PENDING:
        raise ValidationError(_("Hanya biaya berstatus Menunggu yang dapat ditolak."))
    expense.status = Expense.Status.REJECTED
    expense.approved_by = user
    expense.approved_at = timezone.now()
    expense.save(update_fields=["status", "approved_by", "approved_at"])
    return expense


@transaction.atomic
def revert_expense_to_pending(expense: Expense, user) -> Expense:
    """APPROVED-but-unabsorbed MANUAL expense → PENDING (rule 9). Absorbed ones are immutable."""
    require_approver(user)
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    if expense.status != Expense.Status.APPROVED:
        raise ValidationError(_("Hanya biaya yang disetujui yang dapat dikembalikan ke Menunggu."))
    if expense.absorbed_by_id:
        raise ValidationError(_("Biaya sudah diserap oleh panen dan tidak dapat diubah."))
    if expense.source != Expense.Source.MANUAL:
        raise ValidationError(_("Biaya pemakaian saprodi dikelola melalui log kegiatan."))
    expense = _merge_split(expense)
    expense.status = Expense.Status.PENDING
    expense.approved_by = None
    expense.approved_at = None
    expense.save(update_fields=["status", "approved_by", "approved_at"])
    return expense


@transaction.atomic
def delete_expense(expense: Expense, actor=None) -> None:
    require_finance_if_given(actor)
    expense = Expense.objects.select_for_update().get(pk=expense.pk)
    if expense.source != Expense.Source.MANUAL:
        raise ValidationError(_("Biaya pemakaian saprodi dihapus melalui log kegiatan."))
    if expense.status == Expense.Status.APPROVED:
        raise ValidationError(_("Biaya yang sudah disetujui tidak dapat dihapus."))
    expense.delete()


# ---------------------------------------------------------------------------
# Harvest & cost pool
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GradeSplit:
    unit_cogs_high: Decimal
    unit_cogs_low: Decimal
    method: str  # "RSV", "EQUAL", "SINGLE_GRADE", "ZERO_YIELD"


def split_cost_by_grade(total_cost, high_kg, low_kg, high_price=None, low_price=None) -> GradeSplit:
    """Joint-cost split per kg.

 * zero yield → nothing to split (0, 0); caller must not absorb cost;
 * one grade only → it carries the whole cost;
 * both priced → relative sales value: share ∝ kg × price;
 * otherwise → equal per-kg COGS.
 """
    total_cost, high_kg, low_kg = Decimal(total_cost), Decimal(high_kg), Decimal(low_kg)
    if high_kg + low_kg == 0:
        return GradeSplit(ZERO, ZERO, "ZERO_YIELD")
    if low_kg == 0:
        return GradeSplit(q_money(total_cost / high_kg), ZERO, "SINGLE_GRADE")
    if high_kg == 0:
        return GradeSplit(ZERO, q_money(total_cost / low_kg), "SINGLE_GRADE")
    if high_price and low_price:
        value_high = high_kg * Decimal(high_price)
        value_low = low_kg * Decimal(low_price)
        share_high = total_cost * value_high / (value_high + value_low)
        return GradeSplit(
            q_money(share_high / high_kg),
            q_money((total_cost - share_high) / low_kg),
            "RSV",
        )
    unit = q_money(total_cost / (high_kg + low_kg))
    return GradeSplit(unit, unit, "EQUAL")


def _price_of(variety, grade):
    return (
        Product.objects.filter(variety=variety, grade=grade)
        .values_list("selling_price_idr", flat=True)
        .first()
    )


@transaction.atomic
def record_harvest(
    cycle: CropCycle,
    high_quality_kg,
    low_quality_kg=ZERO,
    harvest_loss_kg=ZERO,
    number_of_bags: int | None = None,
    weight_per_bag_kg=None,
    harvested_at=None,
    user=None,
) -> HarvestBatch:
    """Record a harvest, absorb the cycle's open cost pool and create lots (rules 2–6)."""
    cycle = CropCycle.objects.select_for_update().select_related("variety").get(pk=cycle.pk)
    if cycle.stage != CropCycle.Stage.HARVESTING or not cycle.is_active:
        raise ValidationError(_("Panen hanya dapat dicatat saat siklus berada pada tahap Panen."))
    high, low, loss = q_qty(high_quality_kg), q_qty(low_quality_kg), q_qty(harvest_loss_kg)
    if high <= 0:
        raise ValidationError(_("Berat grade HIGH harus lebih dari 0 kg."))
    if low < 0 or loss < 0:
        raise ValidationError(_("Berat grade LOW dan susut panen tidak boleh negatif."))
    if number_of_bags is not None and number_of_bags <= 0:
        raise ValidationError(_("Jumlah karung harus lebih dari 0."))
    if weight_per_bag_kg is not None and q_qty(weight_per_bag_kg) <= 0:
        raise ValidationError(_("Berat per karung harus lebih dari 0 kg."))
    harvested_at = harvested_at or timezone.now()

    batch = HarvestBatch.objects.create(
        cycle=cycle,
        high_quality_kg=high,
        low_quality_kg=low,
        harvest_loss_kg=loss,
        number_of_bags=number_of_bags,
        weight_per_bag_kg=weight_per_bag_kg,
        harvested_at=harvested_at,
        recorded_by=user,
    )
    _absorb_and_stock(batch, cycle)
    return batch


HARVEST_OVER_EXPECTED_PCT = Decimal("150")
HARVEST_OVER_BATCH_AVG = Decimal("3")


FIRST_HARVEST_SHARE = Decimal("0.6")


def first_harvest_skewed(cycle: CropCycle) -> bool:
    """(warning only, COGS unchanged): the cycle has one harvest batch that absorbed cost, or its first batch
 absorbed more than 60% of the cycle's absorbed cost."""
    batches = list(cycle.harvests.order_by("harvested_at", "id").values_list("absorbed_cost_idr", flat=True))
    total = sum(batches, ZERO)
    if not batches or total <= 0:
        return False
    return len(batches) == 1 or batches[0] > total * FIRST_HARVEST_SHARE


def first_harvest_skewed_varieties() -> set:
    """Variety ids with at least one skewed cycle (Analitik margin by variety x grade)."""
    ids = set()
    for cycle in CropCycle.objects.filter(harvests__isnull=False).distinct():
        if first_harvest_skewed(cycle):
            ids.add(cycle.variety_id)
    return ids


def masa_henti_warnings(cycle: CropCycle, today=None) -> list:
    """A pesticide sprayed on this cycle fewer days ago than its label's masa henti → a warning."""
    today = today or timezone.localdate()
    out, seen = [], set()
    logs = (ActivityLog.objects.filter(cycle=cycle, input_item__item_type=InputItem.ItemType.PESTICIDE,
                                       input_item__phi_days__isnull=False)
            .select_related("input_item").order_by("-logged_at"))
    for log in logs:
        item = log.input_item
        if item.pk in seen:
            continue
        seen.add(item.pk)
        days = (today - timezone.localdate(log.logged_at)).days
        if days < item.phi_days:
            out.append(_("%(item)s disemprot %(days)s hari lalu; masa hentinya %(phi)s hari. Pastikan aman sebelum panen.")
                       % {"item": item.name, "days": days, "phi": item.phi_days})
    return out


def set_input_phi(item: InputItem, phi_days) -> InputItem:
    if item.item_type != InputItem.ItemType.PESTICIDE:
        raise ValidationError(_("Masa henti hanya untuk pestisida."))
    item.phi_days = phi_days
    item.save(update_fields=["phi_days"])
    return item


def preview_harvest(cycle: CropCycle, high_quality_kg, low_quality_kg=ZERO) -> dict:
    """Read-only review before saving a harvest: what the batch would absorb and cost per kg,
 expected vs actual yield after it, and soft warnings (> 150% of expected, > 3× the batch average)."""
    from core.numbers import format_id_decimal as fmt_kg

    high, low = q_qty(high_quality_kg or 0), q_qty(low_quality_kg or 0)
    pool = Expense.objects.filter(cycle=cycle, status=Expense.Status.APPROVED, absorbed_by__isnull=True)
    total = pool.aggregate(s=Sum("amount_idr"))["s"] or ZERO
    split = (split_cost_by_grade(total, high, low, _price_of(cycle.variety, Grade.HIGH),
                                 _price_of(cycle.variety, Grade.LOW)) if high + low > 0 else None)
    summary = cycle_yield_summary(cycle)
    batches = cycle.harvests.count()
    sellable = high + low
    after = summary["actual_kg"] + sellable
    expected = cycle.expected_yield_kg
    warnings = []
    if expected and after > expected * HARVEST_OVER_EXPECTED_PCT / 100:
        warnings.append(_("Total panen siklus menjadi %(after)s kg, lebih dari 150%% perkiraan (%(expected)s kg). Periksa angka atau satuan.")
                        % {"after": fmt_kg(after), "expected": fmt_kg(expected)})
    if not batches and total > 0:
        from farm.templatetags.gotani import rupiah

        warnings.append(_("Biaya awal siklus terbebankan ke panen pertama: batch ini menyerap seluruh biaya siklus "
                          "sampai sekarang (%(pool)s), jadi HPP per kg-nya tinggi dan panen berikutnya lebih murah.")
                        % {"pool": rupiah(total)})
    warnings += masa_henti_warnings(cycle)
    avg = (summary["actual_kg"] / batches) if batches else None
    if avg and sellable > avg * HARVEST_OVER_BATCH_AVG:
        warnings.append(_("Batch ini %(kg)s kg, lebih dari 3× rata-rata batch sebelumnya (%(avg)s kg).")
                        % {"kg": fmt_kg(sellable), "avg": fmt_kg(avg)})
    return {
        "sellable_kg": sellable, "high_kg": high, "low_kg": low, "pool_idr": q_money(total), "expenses": pool.count(),
        "unit_cogs_high": split.unit_cogs_high if split else ZERO,
        "unit_cogs_low": split.unit_cogs_low if split else ZERO,
        "expected_kg": expected, "actual_after_kg": after,
        "pct_after": (after / expected * 100).quantize(Decimal("0.1")) if expected else None,
        "batch_avg_kg": avg.quantize(QTY_STEP) if avg else None, "warnings": warnings,
    }


def _absorb_and_stock(batch: HarvestBatch, cycle: CropCycle) -> None:
    high, low = batch.high_quality_kg, batch.low_quality_kg
    if high + low == 0:
        # Zero yield: costs stay in the pool, no lots, unit COGS 0.
        return

    pool = list(
        Expense.objects.select_for_update().filter(
            cycle=cycle, status=Expense.Status.APPROVED, absorbed_by__isnull=True
        )
    )
    total = sum((e.amount_idr for e in pool), ZERO)
    split = split_cost_by_grade(
        total, high, low, _price_of(cycle.variety, Grade.HIGH), _price_of(cycle.variety, Grade.LOW)
    )

    Expense.objects.filter(pk__in=[e.pk for e in pool]).update(absorbed_by=batch)
    batch.absorbed_cost_idr = q_money(total)
    batch.unit_cogs_high_idr = split.unit_cogs_high
    batch.unit_cogs_low_idr = split.unit_cogs_low
    batch.save(update_fields=["absorbed_cost_idr", "unit_cogs_high_idr", "unit_cogs_low_idr"])

    from core.tenancy import is_research_farm

    if is_research_farm(cycle.element.farm):  # Kg per grade and cost per kg, but nothing to sell or write off
        return
    for grade, kg, unit_cogs in (
        (Grade.HIGH, high, split.unit_cogs_high),
        (Grade.LOW, low, split.unit_cogs_low),
    ):
        if kg <= 0:
            continue
        # Auto-created products start unpriced and hidden from POS.
        product, _created = Product.objects.get_or_create(
            variety=cycle.variety, grade=grade, defaults={"selling_price_idr": None}
        )
        lot = StockLot.objects.create(
            product=product,
            harvest_batch=batch,
            qty_initial_kg=kg,
            qty_remaining_kg=ZERO,
            unit_cogs_idr=unit_cogs,
            harvested_at=batch.harvested_at,
        )
        move_lot_stock(
            lot.pk,
            kg,
            StockLedger.MovementType.HARVEST_IN,
            reference=f"HB-{batch.pk}",
            timestamp=batch.harvested_at,
        )


@transaction.atomic
def delete_harvest_batch(batch: HarvestBatch, actor=None) -> None:
    """Delete only while every lot has nothing but its HARVEST_IN movement;
 un-absorbs the batch's expenses in the same transaction."""
    require_finance_if_given(actor)
    batch = HarvestBatch.objects.select_for_update().get(pk=batch.pk)
    lots = list(StockLot.objects.select_for_update().filter(harvest_batch=batch))
    if StockLedger.objects.filter(lot__in=lots).exclude(
        movement_type=StockLedger.MovementType.HARVEST_IN
    ).exists():
        raise ValidationError(
            _("Batch panen tidak dapat dihapus: stoknya sudah terjual, rusak, atau dimutasi.")
        )
    Expense.objects.filter(absorbed_by=batch).update(absorbed_by=None)
    batch.delete()  # cascades lots and their HARVEST_IN ledger rows


# --- Input usage history ------------------------------------------------


def _activity_id(reference: str):
    if reference.startswith("ACT-") and reference[4:].isdigit():
        return int(reference[4:])
    return None


def input_usage_history(item: InputItem):
    """Ledger rows (oldest first) with the activity -> cycle behind each usage and a running balance."""
    rows = list(item.ledger.order_by("timestamp", "id"))
    ids = [i for i in (_activity_id(r.reference) for r in rows) if i]
    activities = ActivityLog.objects.select_related("cycle__element", "cycle__variety").in_bulk(ids)
    balance = ZERO
    for row in rows:
        balance += row.qty
        row.balance = balance
        row.activity = activities.get(_activity_id(row.reference))
    return rows
