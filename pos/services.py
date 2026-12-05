"""POS domain services.

Checkout and void are the only writers of sale orders. Lot quantities still
change exclusively through `inventory.services.move_lot_stock`.
Domain violations raise `ValidationError` / `PermissionDenied` with Bahasa
Indonesia messages suitable for display.
"""

from django.utils.translation import gettext as _
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Avg, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from farm.bootstrap import FINANCE_ROLES, ROLE_CASHIER, ROLE_MANAGER, ROLE_OWNER, require_finance, user_has_role
from farm.models import PaymentMethod, VoidReason
from core.numbering import claim, farm_code, next_in_series
from core.numbers import parse_id_decimal
from core.windows import JAKARTA, jakarta_date, same_day
from inventory.models import Product, StockLedger
from inventory.allocation import reserve, restore

from .models import CashMovement, LineLotAllocation, OrderLineItem, SaleOrder, Shift

ZERO = Decimal("0")
QTY_STEP = Decimal("0.001")
MONEY_STEP = Decimal("0.01")


def _q_qty(value) -> Decimal:
    return parse_id_decimal(value).quantize(QTY_STEP, rounding=ROUND_HALF_UP)


def _q_money(value) -> Decimal:
    return Decimal(value).quantize(MONEY_STEP, rounding=ROUND_HALF_UP)




def format_kg(value) -> str:
    """Human kg display: trailing zeros trimmed, decimal mark of the active language (2,5 / 2.5 kg)."""
    from farm.templatetags.gotani import kg

    return kg(value)


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


def pos_catalog():
    """Priced products with their available kg (Σ open lots). Unpriced are hidden."""
    return (
        Product.objects.filter(selling_price_idr__isnull=False)
        .select_related("variety")
        .annotate(
            available_kg=Coalesce(
                Sum("lots__qty_remaining_kg", filter=Q(lots__qty_remaining_kg__gt=0)),
                Value(ZERO),
                output_field=DecimalField(max_digits=14, decimal_places=3),
            )
        )
        .order_by("variety__name", "grade")
    )


POS_BIG_LINE_FACTOR = Decimal("3")
POS_BIG_LINE_MIN_KG = Decimal("20")


def pos_big_line_thresholds(days: int = 30) -> dict:
    """Per product: kg above which a cart line triggers the "jumlah tidak biasa" warning —
 3x the average completed line of the last `days` days, never below 20 kg."""
    since = timezone.now() - timedelta(days=days)
    rows = (OrderLineItem.objects.filter(order__status=SaleOrder.Status.COMPLETED, order__created_at__gte=since)
            .values("product_id").annotate(avg=Avg("qty_kg")))
    out = {r["product_id"]: max(r["avg"] * POS_BIG_LINE_FACTOR, POS_BIG_LINE_MIN_KG) for r in rows}
    return out


# ---------------------------------------------------------------------------
# Order numbers
# ---------------------------------------------------------------------------


def order_number_prefix(day, farm=None) -> str:
    """The farm's code, e.g. KBT-20261122-; farm #1 keeps GT."""
    return f"{farm_code(farm)}-{day:%Y%m%d}-"


def next_order_number(created_at, farm=None) -> str:
    """Next free `<CODE>-YYYYMMDD-####` for the Asia/Jakarta date of `created_at` (core.numbering)."""
    return next_in_series(SaleOrder, "order_number", order_number_prefix(jakarta_date(created_at), farm),
                          limit_message=_("Batas nomor order harian (9999) telah tercapai."))


def _create_order(payment_method, cashier, created_at) -> SaleOrder:
    return claim(
        lambda: SaleOrder.objects.create(order_number=next_order_number(created_at), payment_method=payment_method,
                                         cashier=cashier, created_at=created_at),
        failure_message=_("Gagal membuat nomor order, silakan coba lagi."),
    )


# ---------------------------------------------------------------------------
# Checkout
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CartLine:
    product_id: int
    qty_kg: Decimal


def normalize_cart(items) -> list[CartLine]:
    """Accept `{product_id: kg}` or an iterable of `(product_id, kg)` / dicts with
 `product_id` + `qty_kg`. Duplicate products are merged. Any client-supplied
 price is ignored by construction."""
    if isinstance(items, Mapping):
        pairs: Iterable = items.items()
    else:
        pairs = (
            (item["product_id"], item["qty_kg"]) if isinstance(item, Mapping) else item
            for item in items
        )

    merged: dict[int, Decimal] = {}
    for product_id, qty in pairs:
        try:
            product_id = int(product_id)
            qty = _q_qty(qty)
        except (TypeError, ValueError, InvalidOperation):
            raise ValidationError(_("Isi keranjang tidak valid.")) from None
        if qty <= 0:
            raise ValidationError(_("Jumlah kg setiap produk harus lebih dari 0."))
        merged[product_id] = merged.get(product_id, ZERO) + qty
    if not merged:
        raise ValidationError(_("Keranjang kosong."))
    return [CartLine(pid, merged[pid]) for pid in sorted(merged)]


def require_cashier(user) -> None:
    if not user_has_role(user, ROLE_OWNER, ROLE_MANAGER, ROLE_CASHIER):
        raise PermissionDenied(_("Hanya KASIR, MANAGER, atau OWNER yang dapat melakukan penjualan."))


@transaction.atomic
def checkout(items, payment_method: str, cashier, created_at=None, cash_received=None) -> SaleOrder:
    """Sell the cart atomically: lock lots, validate stock, allocate FIFO, log POS_SALE.

 All-or-nothing: if any product is short, nothing is written. Needs an open shift; a CASH sale
 stores the cash received and the change (blank = exact amount).
 """
    require_cashier(cashier)
    if payment_method not in PaymentMethod.values:
        raise ValidationError(_("Metode pembayaran tidak dikenal: %(payment_method)s.") % {"payment_method": payment_method})
    shift = Shift.objects.select_for_update().filter(is_open=True).first()
    if shift is None:
        raise ValidationError(_("Buka shift kasir terlebih dahulu sebelum berjualan."))
    cart = normalize_cart(items)
    created_at = created_at or timezone.now()

    product_ids = [line.product_id for line in cart]
    products = Product.objects.select_related("variety").in_bulk(product_ids)
    for line in cart:
        product = products.get(line.product_id)
        if product is None:
            raise ValidationError(_("Produk #%(product_id)s tidak ditemukan.") % {"product_id": line.product_id})
        if product.selling_price_idr is None:
            raise ValidationError(_("%(product)s belum memiliki harga jual dan tidak dapat dijual.") % {"product": product})

    from core.services import same_farm

    same_farm(shift, *products.values())
    # Lock, check and plan FIFO in one place (inventory.allocation).
    reservation = reserve([(products[line.product_id], line.qty_kg) for line in cart])

    order = _create_order(payment_method, cashier, created_at)
    total_gross = ZERO
    total_revenue = ZERO
    total_cogs = ZERO
    for i, line in enumerate(cart):
        product = products[line.product_id]
        price = product.selling_price_idr  # server-side snapshot
        line_cost = reservation.line_cost(i)
        gross = _q_money(line.qty_kg * price)
        net = gross  # No tax, line revenue = qty × price
        order_line = OrderLineItem.objects.create(
            order=order,
            product=product,
            qty_kg=line.qty_kg,
            unit_price_idr=price,
            net_revenue_idr=net,
            unit_cogs_idr=_q_money(line_cost / line.qty_kg),
        )
        LineLotAllocation.objects.bulk_create(
            LineLotAllocation(line=order_line, lot=t.lot, qty_kg=t.qty_kg, unit_cogs_idr=t.lot.unit_cogs_idr)
            for t in reservation.takes[i]
        )
        total_gross += gross
        total_revenue += net
        total_cogs += line_cost

    reservation.commit(StockLedger.MovementType.POS_SALE, order.order_number, created_at)
    order.total_gross_idr = total_gross
    order.total_revenue_idr = total_revenue
    order.total_cogs_idr = _q_money(total_cogs)
    order.shift = shift
    fields = ["total_gross_idr", "total_revenue_idr", "total_cogs_idr", "shift"]
    if payment_method == PaymentMethod.CASH:
        due = whole_rupiah(order.total_gross_idr)
        received = due if cash_received in (None, "") else whole_rupiah(parse_id_decimal(cash_received, "money"))
        if received < due:
            raise ValidationError(_("Uang diterima %(format_rp)s kurang dari total %(format_rp2)s.") % {"format_rp": format_rp(received), "format_rp2": format_rp(due)})
        order.cash_received_idr, order.change_idr = received, received - due
        fields += ["cash_received_idr", "change_idr"]
    order.save(update_fields=fields)
    return order


def whole_rupiah(value) -> Decimal:
    """Receipt/drawer amount: whole Rupiah, ROUND_HALF_UP (units rule)."""
    return Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def format_rp(value) -> str:
    from farm.templatetags.gotani import rupiah

    return rupiah(whole_rupiah(value))


def validate_void_reason(reason: str, note: str) -> tuple[str, str]:
    """A fixed reason; "Lainnya" needs a note."""
    note = (note or "").strip()
    if reason not in VoidReason.values:
        raise ValidationError(_("Pilih alasan pembatalan."))
    if reason == VoidReason.OTHER and not note:
        raise ValidationError(_('Alasan "Lainnya" wajib diberi catatan.'))
    return reason, note


# ---------------------------------------------------------------------------
# Shift & cash drawer
# ---------------------------------------------------------------------------

DENOMINATIONS = [100000, 50000, 20000, 10000, 5000, 2000, 1000, 500, 200, 100]
MANUAL_MOVES = (CashMovement.Kind.TOP_UP, CashMovement.Kind.DEPOSIT, CashMovement.Kind.EXPENSE)


def current_shift():
    return Shift.objects.filter(is_open=True).select_related("opened_by").first()


def suggested_float() -> Decimal:
    """Opening float prefilled from the last count."""
    last = Shift.objects.filter(is_open=False, counted_idr__isnull=False).order_by("-closed_at", "-id").first()
    return last.counted_idr if last else ZERO


@transaction.atomic
def open_shift(user, opening_float, now=None) -> Shift:
    require_cashier(user)
    amount = _q_money(parse_id_decimal(opening_float, "money"))
    if amount < 0:
        raise ValidationError(_("Modal awal tidak boleh negatif."))
    if Shift.objects.select_for_update().filter(is_open=True).exists():
        raise ValidationError(_("Masih ada shift yang terbuka; tutup dulu sebelum membuka shift baru."))
    try:
        with transaction.atomic():
            return Shift.objects.create(opened_by=user, opened_at=now or timezone.now(), opening_float_idr=amount)
    except IntegrityError:
        raise ValidationError(_("Masih ada shift yang terbuka.")) from None


def shift_summary(shift: Shift) -> dict:
    """Expected drawer cash = opening float + cash sales + top-ups/invoice cash − deposits/expenses/refunds.

    Cash sales count every CASH order of the shift (a later void is a separate refund movement)."""
    orders = list(shift.orders.all())
    cash_sales = sum((whole_rupiah(o.total_gross_idr) for o in orders if o.payment_method == PaymentMethod.CASH), ZERO)
    by_method = {}
    for o in orders:
        if o.status == SaleOrder.Status.COMPLETED:
            by_method[o.payment_method] = by_method.get(o.payment_method, ZERO) + whole_rupiah(o.total_gross_idr)
    moves = list(shift.movements.all())
    by_kind = {}
    for m in moves:
        by_kind[m.kind] = by_kind.get(m.kind, ZERO) + m.amount_idr
    expected = shift.opening_float_idr + cash_sales + sum((m.signed_idr for m in moves), ZERO)
    return {
        "opening": shift.opening_float_idr, "cash_sales": cash_sales, "by_kind": by_kind, "expected": expected,
        "orders": len(orders), "voided": sum(1 for o in orders if o.status == SaleOrder.Status.VOIDED),
        "sales_by_method": [(PaymentMethod(k).label, v) for k, v in sorted(by_method.items())],
        "movements": moves,
    }


def require_drawer_cash(shift, kind: str, amount) -> None:
    """Expected drawer cash never goes below zero. Refuses any cash-out (`kind`, a CashMovement kind) the
 drawer cannot cover, naming both amounts. `shift` must already be locked by the caller."""
    have = shift_summary(shift)["expected"]
    if amount <= have:
        return
    messages = {
        CashMovement.Kind.DEPOSIT: _("Uang di laci seharusnya %(have)s, kurang untuk setoran %(amount)s."),
        CashMovement.Kind.EXPENSE: _("Uang di laci seharusnya %(have)s, kurang untuk biaya %(amount)s."),
        CashMovement.Kind.SALE_REFUND: _("Uang di laci seharusnya %(have)s, kurang untuk pengembalian %(amount)s. "
                                         "Tambah modal dulu, lalu batalkan lagi."),
        CashMovement.Kind.PAYMENT_VOID: _("Uang di laci seharusnya %(have)s, kurang untuk pembatalan pembayaran "
                                          "%(amount)s. Tambah modal dulu, lalu batalkan lagi."),
    }
    raise ValidationError(messages[kind] % {"have": format_rp(have), "amount": format_rp(amount)})


def _locked_open(shift) -> Shift:
    shift = Shift.objects.select_for_update().get(pk=shift.pk)
    if not shift.is_open:
        raise ValidationError(_("Shift ini sudah ditutup."))
    return shift


@transaction.atomic
def add_cash_movement(shift, user, kind, amount, note="", category=None, now=None) -> CashMovement:
    """Manual drawer moves: Tambah modal / Setor ke pemilik / Bayar biaya (creates a PENDING CASH expense)."""
    from farm import services as farm

    require_cashier(user)
    if kind not in MANUAL_MOVES:
        raise ValidationError(_("Jenis mutasi kas tidak dikenal."))
    shift = _locked_open(shift)
    amount = whole_rupiah(parse_id_decimal(amount, "money"))
    if amount <= 0:
        raise ValidationError(_("Jumlah harus lebih dari 0."))
    if CashMovement.SIGN[kind] < 0:
        require_drawer_cash(shift, kind, amount)
    expense = None
    now = now or timezone.now()
    if kind == CashMovement.Kind.EXPENSE:
        if category is None:
            raise ValidationError(_("Pilih kategori biaya."))
        if not (note or "").strip():
            raise ValidationError(_("Tulis keperluan biaya."))
        expense = farm.create_expense(category, "GENERAL", amount, narration=note.strip(), payment_method="CASH",
                                      date_incurred=timezone.localdate(now))
    return CashMovement.objects.create(shift=shift, kind=kind, amount_idr=amount, note=(note or "").strip()[:255],
                                       expense=expense, created_by=user, created_at=now)


def can_close_shift(shift, user) -> bool:
    """The opener closes; OWNER/MANAGER may force-close anyone's shift."""
    return user.pk == shift.opened_by_id or user_has_role(user, *FINANCE_ROLES)


@transaction.atomic
def close_shift(shift, user, denominations: dict, note: str = "", now=None) -> Shift:
    """Blind count by denomination. Closing is always allowed; a difference stays "Perlu ditinjau"
 until a manager adds a note. The opener closes; OWNER/MANAGER may force-close anyone's shift."""
    from core.audit import log_event

    require_cashier(user)
    shift = _locked_open(shift)
    if not can_close_shift(shift, user):
        raise PermissionDenied(_("Hanya pembuka shift, MANAGER, atau OWNER yang dapat menutup shift ini."))
    counts = {}
    for denom in DENOMINATIONS:
        raw = (denominations or {}).get(denom, (denominations or {}).get(str(denom), 0)) or 0
        try:
            n = int(raw)
        except (TypeError, ValueError):
            raise ValidationError(_("Jumlah lembar/keping Rp%(denom)s tidak valid.") % {"denom": denom}) from None
        if n < 0:
            raise ValidationError(_("Jumlah lembar/keping tidak boleh negatif."))
        if n:
            counts[str(denom)] = n
    counted = Decimal(sum(int(d) * n for d, n in counts.items()))
    expected = shift_summary(shift)["expected"]
    shift.is_open = False
    shift.closed_by, shift.closed_at = user, now or timezone.now()
    shift.force_closed = user.pk != shift.opened_by_id
    shift.denominations, shift.counted_idr, shift.expected_idr = counts, counted, expected
    shift.difference_idr = counted - expected
    shift.close_note = (note or "").strip()
    shift.save()
    log_event(user, "SHIFT_CLOSE", shift, f"Tutup {shift}" + (" (paksa)" if shift.force_closed else ""),
              before={"expected_idr": expected}, after={"counted_idr": counted, "difference_idr": shift.difference_idr},
              reason=shift.close_note)
    return shift


@transaction.atomic
def review_shift(shift, user, note: str) -> Shift:
    from core.audit import log_event

    require_finance(user, _("Hanya OWNER atau MANAGER yang dapat meninjau selisih kas."))
    if not (note or "").strip():
        raise ValidationError(_("Tulis catatan tinjauan."))
    shift = Shift.objects.select_for_update().get(pk=shift.pk)
    if shift.is_open:
        raise ValidationError(_("Shift masih terbuka."))
    shift.review_note, shift.reviewed_by, shift.reviewed_at = note.strip(), user, timezone.now()
    shift.save(update_fields=["review_note", "reviewed_by", "reviewed_at"])
    log_event(user, "SHIFT_REVIEW", shift, f"Tinjau selisih {shift}", after={"difference_idr": shift.difference_idr},
              reason=shift.review_note)
    return shift


# ---------------------------------------------------------------------------
# Void
# ---------------------------------------------------------------------------


def can_void(order: SaleOrder, user, now=None) -> bool:
    """UI helper: whether the void button should be offered."""
    now = now or timezone.now()
    return (
        order.status == SaleOrder.Status.COMPLETED
        and same_day(order.created_at, now)
        and user_has_role(user, *FINANCE_ROLES)
    )


@transaction.atomic
def void_order(order: SaleOrder, user, reason: str = "", note: str = "", now=None) -> SaleOrder:
    """Cancel a whole order on its own Asia/Jakarta calendar day (OWNER/MANAGER), with a reason.

 Restores the exact kg to the exact lots recorded in `LineLotAllocation`. A CASH order needs an open
 shift: the refund is a cash-out of the current shift.
 """
    require_finance(user, _("Hanya OWNER atau MANAGER yang dapat membatalkan order."))
    reason, note = validate_void_reason(reason, note)
    now = now or timezone.now()

    order = SaleOrder.objects.select_for_update().get(pk=order.pk)
    if order.status != SaleOrder.Status.COMPLETED:
        raise ValidationError(_("Order %(order_number)s sudah dibatalkan.") % {"order_number": order.order_number})
    if not same_day(order.created_at, now):
        raise ValidationError(
            _("Order %(order_number)s hanya dapat dibatalkan pada hari yang sama (%(jakarta_date)s).") % {"order_number": order.order_number, "jakarta_date": format(jakarta_date(order.created_at), '%d-%m-%Y')}
        )

    restore(LineLotAllocation.objects.filter(line__order=order), StockLedger.MovementType.POS_VOID,
            order.order_number, now)

    if order.payment_method == PaymentMethod.CASH:
        shift = Shift.objects.select_for_update().filter(is_open=True).first()
        if shift is None:
            raise ValidationError(_("Buka shift kasir dulu: uang tunai order ini dikembalikan dari laci."))
        require_drawer_cash(shift, CashMovement.Kind.SALE_REFUND, whole_rupiah(order.total_gross_idr))
        CashMovement.objects.create(shift=shift, kind=CashMovement.Kind.SALE_REFUND, order=order,
                                    amount_idr=whole_rupiah(order.total_gross_idr), note=order.order_number,
                                    created_by=user, created_at=now)
    order.status = SaleOrder.Status.VOIDED
    order.void_reason, order.void_note = reason, note
    order.voided_by = user
    order.voided_at = now
    order.save(update_fields=["status", "void_reason", "void_note", "voided_by", "voided_at"])
    return order
