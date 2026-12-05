"""Invoicing services.

Invariants:
- ISSUED invoices hold real stock via locked FIFO allocations (`INVOICE_SALE`); VOID restores it.
- Payment status and buyer credit are derived from `PaymentAllocation`, never stored.
"""

from django.utils.translation import gettext_lazy as _l
from django.utils.translation import gettext as _
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from farm.bootstrap import ROLE_MANAGER, ROLE_OWNER, require_finance as _require_finance, user_has_role
from core.numbering import claim, farm_code, next_in_series
from farm.models import PaymentMethod
from inventory.models import StockLedger
from inventory.allocation import reserve, restore


def _rp(value) -> str:
    from farm.templatetags.gotani import rupiah

    return rupiah(value)

from .models import InvoicePaymentMethod
from .models import (
    Buyer,
    Invoice,
    InvoiceLine,
    InvoiceLineLotAllocation,
    InvoicePayment,
    PaymentAllocation,
)

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
KG = Decimal("0.001")


def q_money(value) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def require_finance(actor):
    _require_finance(actor, _("Hanya OWNER/MANAGER yang dapat mengelola invoice dan pembayaran."))


# ---------------------------------------------------------------------------
# Totals (rule 26) — pure function, no DB.
# ---------------------------------------------------------------------------


@dataclass
class LineCalc:
    subtotal: Decimal
    discount_share: Decimal
    net_revenue: Decimal


@dataclass
class TotalsCalc:
    subtotal: Decimal
    discount: Decimal
    shipping: Decimal
    total: Decimal
    lines: list


def compute_totals(lines, discount_type, discount_value, shipping) -> TotalsCalc:
    """`lines`: iterable of (qty_kg, unit_price_idr). Total = subtotal − discount + shipping (no tax).

 Discount is spread over lines proportionally to their subtotal; the last line takes the
 rounding remainder so Σ shares == discount exactly.
 """
    lines = list(lines)
    discount_value = Decimal(discount_value or 0)
    shipping = q_money(shipping or 0)
    if shipping < 0:
        raise ValidationError(_("Ongkos kirim tidak boleh negatif."))
    subtotals = [q_money(Decimal(qty) * Decimal(price)) for qty, price, *_ in lines]
    subtotal = sum(subtotals, ZERO)

    if discount_type == Invoice.DiscountType.NONE:
        discount = ZERO
    elif discount_type == Invoice.DiscountType.PERCENT:
        if not 0 <= discount_value <= 100:
            raise ValidationError(_("Diskon persen harus 0–100."))
        discount = q_money(subtotal * discount_value / 100)
    elif discount_type == Invoice.DiscountType.AMOUNT:
        discount = q_money(discount_value)
        if discount < 0 or discount > subtotal:
            raise ValidationError(_("Diskon nominal harus antara 0 dan subtotal."))
    else:
        raise ValidationError(_("Jenis diskon tidak dikenal."))

    shares = []
    remaining = discount
    for i, sub in enumerate(subtotals):
        if i == len(subtotals) - 1:
            share = remaining
        else:
            share = q_money(discount * sub / subtotal) if subtotal else ZERO
            remaining -= share
        shares.append(share)

    calcs = []
    for sub, share in zip(subtotals, shares):
        calcs.append(LineCalc(sub, share, sub - share))
    return TotalsCalc(subtotal, discount, shipping, subtotal - discount + shipping, calcs)


# ---------------------------------------------------------------------------
# Buyers & drafts (rule 24)
# ---------------------------------------------------------------------------


def create_buyer(actor, **fields) -> Buyer:
    require_finance(actor)
    buyer = Buyer(**fields)
    buyer.full_clean()
    buyer.save()
    return buyer


def _normalize_lines(raw_lines):
    """[(product, qty, price-or-None)] -> validated [(product, qty, price)]."""
    out = []
    for product, qty, price in raw_lines:
        qty = Decimal(qty).quantize(KG, rounding=ROUND_HALF_UP)
        if qty <= 0:
            raise ValidationError(_("Jumlah %(product)s harus lebih dari 0 kg.") % {"product": product})
        if price in (None, ""):
            price = product.selling_price_idr
        if price is None:
            raise ValidationError(_("%(product)s belum memiliki harga; isi harga per kg.") % {"product": product})
        price = q_money(price)
        if price <= 0:
            raise ValidationError(_("Harga %(product)s harus lebih dari 0.") % {"product": product})
        out.append((product, qty, price))
    if not out:
        raise ValidationError(_("Invoice harus memiliki minimal satu baris."))
    return out


def _apply_totals(invoice, lines):
    """Write per-line and header totals; `lines` are saved InvoiceLine rows."""
    calc = compute_totals(
        [(ln.qty_kg, ln.unit_price_idr) for ln in lines],
        invoice.discount_type, invoice.discount_value, invoice.shipping_idr,
    )
    for ln, c in zip(lines, calc.lines):
        ln.line_subtotal_idr, ln.discount_share_idr, ln.net_revenue_idr = (
            c.subtotal, c.discount_share, c.net_revenue)
        ln.save(update_fields=["line_subtotal_idr", "discount_share_idr", "net_revenue_idr"])
    invoice.subtotal_idr, invoice.discount_idr, invoice.total_idr = calc.subtotal, calc.discount, calc.total
    invoice.save(update_fields=["subtotal_idr", "discount_idr", "total_idr"])
    return calc


@transaction.atomic
def save_draft(actor, buyer, raw_lines, *, discount_type=Invoice.DiscountType.NONE, discount_value=0,
               shipping_idr=0, notes="", invoice=None, ship_to_other=False, shipping_address="",
               payment_accounts=None) -> Invoice:
    """Create a DRAFT, or replace an existing DRAFT's lines/terms. No stock moves."""
    require_finance(actor)
    from core.services import same_farm

    same_farm(buyer, invoice, *(a for a in (payment_accounts or [])))
    lines = _normalize_lines(raw_lines)
    same_farm(buyer, *(ln[0] for ln in lines))  # products too
    if invoice is None:
        invoice = Invoice(created_by=actor)
    elif invoice.status != Invoice.Status.DRAFT:
        raise ValidationError(_("Hanya invoice draf yang dapat diubah."))
    invoice.buyer = buyer
    invoice.discount_type = discount_type
    # "No discount" stores no value, so a number typed before switching to it does not linger.
    invoice.discount_value = ZERO if discount_type == Invoice.DiscountType.NONE else Decimal(discount_value or 0)
    invoice.shipping_idr = q_money(shipping_idr or 0)
    invoice.notes = notes
    invoice.ship_to_other = bool(ship_to_other)
    invoice.shipping_address = (shipping_address or "").strip() if ship_to_other else ""
    if invoice.ship_to_other and not invoice.shipping_address:
        raise ValidationError(_("Isi alamat kirim, atau hapus centang Kirim ke alamat lain."))
    invoice.save()
    if payment_accounts is not None:
        invoice.payment_accounts.set([a for a in payment_accounts if a.is_active])
    invoice.lines.all().delete()
    saved = [
        InvoiceLine.objects.create(invoice=invoice, product=p, qty_kg=qty, unit_price_idr=price)
        for p, qty, price in lines
    ]
    _apply_totals(invoice, saved)  # validates discount/shipping
    return invoice


def delete_draft(actor, invoice):
    require_finance(actor)
    if invoice.status != Invoice.Status.DRAFT:
        raise ValidationError(_("Hanya invoice draf yang dapat dihapus; invoice terbit harus dibatalkan."))
    invoice.delete()


# ---------------------------------------------------------------------------
# Issue & void (rules 25, 29)
# ---------------------------------------------------------------------------


def invoice_number_prefix(day, farm=None) -> str:
    """INV-<farm code>-YYYYMM-; numbers issued before multiple farms keep INV-YYYYMM-."""
    return f"INV-{farm_code(farm)}-{day:%Y%m}-"


def next_invoice_number(day, farm=None) -> str:
    return next_in_series(Invoice, "number", invoice_number_prefix(day, farm),
                          limit_message=_("Batas nomor invoice bulanan (9999) telah tercapai."))


def _claim_invoice_number(invoice, day) -> str:
    """Write the number at once in a savepoint, so a concurrent issue that took it makes us retry (core.numbering)."""
    def attempt():
        number = next_invoice_number(day, invoice.farm)
        Invoice.all_farms.filter(pk=invoice.pk).update(number=number)
        return number

    return claim(attempt, failure_message=_("Gagal membuat nomor invoice, silakan coba lagi."))


@transaction.atomic
def issue_invoice(invoice, actor, *, issue_date=None, due_date=None, now=None) -> Invoice:
    require_finance(actor)
    invoice = Invoice.objects.select_for_update().select_related("buyer").get(pk=invoice.pk)
    if invoice.status != Invoice.Status.DRAFT:
        raise ValidationError(_("Invoice ini sudah terbit atau dibatalkan."))
    lines = list(invoice.lines.select_related("product__variety"))
    if not lines:
        raise ValidationError(_("Invoice harus memiliki minimal satu baris."))
    now = now or timezone.now()
    issue_date = issue_date or timezone.localdate(now)
    due_date = due_date or issue_date + timedelta(days=invoice.buyer.payment_terms_days)
    if due_date < issue_date:
        raise ValidationError(_("Jatuh tempo tidak boleh sebelum tanggal terbit."))

    # Lock, check and plan FIFO exactly like checkout (inventory.allocation).
    reservation = reserve([(ln.product, ln.qty_kg) for ln in lines])
    invoice.number = _claim_invoice_number(invoice, issue_date)
    for i, ln in enumerate(lines):
        InvoiceLineLotAllocation.objects.bulk_create(
            InvoiceLineLotAllocation(line=ln, lot=t.lot, qty_kg=t.qty_kg, unit_cogs_idr=t.lot.unit_cogs_idr)
            for t in reservation.takes[i]
        )
        ln.unit_cogs_idr = q_money(reservation.line_cost(i) / ln.qty_kg)
        ln.save(update_fields=["unit_cogs_idr"])
    reservation.commit(StockLedger.MovementType.INVOICE_SALE, invoice.number, now)
    total_cogs = reservation.total_cost

    _apply_totals(invoice, lines)
    invoice.status = Invoice.Status.ISSUED
    invoice.issue_date, invoice.due_date = issue_date, due_date
    invoice.issued_by, invoice.issued_at = actor, now
    invoice.billing_address_snapshot = (invoice.buyer.address or "").strip()
    invoice.shipping_address_snapshot = invoice.live_ship_to()
    invoice.payment_accounts_snapshot = [a.as_snapshot() for a in invoice.payment_accounts.all()]
    invoice.total_cogs_idr = q_money(total_cogs)
    invoice.save()
    return invoice


@transaction.atomic
def void_invoice(invoice, actor, *, reason: str = "", note: str = "", now=None) -> Invoice:
    """Restore exact kg to exact lots; released allocations become buyer credit. Needs a reason."""
    from pos.services import validate_void_reason

    require_finance(actor)
    reason, note = validate_void_reason(reason, note)
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status != Invoice.Status.ISSUED:
        raise ValidationError(_("Hanya invoice terbit yang dapat dibatalkan."))
    now = now or timezone.now()
    restore(InvoiceLineLotAllocation.objects.filter(line__invoice=invoice), StockLedger.MovementType.INVOICE_VOID,
            f"VOID {invoice.number}", now)
    invoice.allocations.all().delete()
    invoice.status = Invoice.Status.VOID
    invoice.voided_by, invoice.voided_at = actor, now
    invoice.void_reason, invoice.void_note = reason, note
    invoice.save(update_fields=["status", "voided_by", "voided_at", "void_reason", "void_note"])
    return invoice


# ---------------------------------------------------------------------------
# Payments, allocation, credit (rules 27–29)
# ---------------------------------------------------------------------------


def buyer_credit(buyer) -> Decimal:
    paid = InvoicePayment.objects.filter(buyer=buyer, voided_at__isnull=True).aggregate(s=Sum("amount_idr"))["s"] or ZERO
    allocated = PaymentAllocation.objects.filter(payment__buyer=buyer, payment__voided_at__isnull=True) \
        .aggregate(s=Sum("amount_idr"))["s"] or ZERO
    return paid - allocated


@transaction.atomic
def allocate_payment(actor, payment, invoice, amount) -> PaymentAllocation:
    require_finance(actor)
    amount = q_money(amount)
    if amount <= 0:
        raise ValidationError(_("Jumlah alokasi harus lebih dari 0."))
    payment = InvoicePayment.objects.select_for_update().get(pk=payment.pk)
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    from core.services import same_farm

    same_farm(payment, invoice)
    if invoice.status != Invoice.Status.ISSUED:
        raise ValidationError(_("%(invoice)s belum terbit atau sudah dibatalkan.") % {"invoice": invoice})
    if invoice.buyer_id != payment.buyer_id:
        raise ValidationError(_("Pembayaran dan invoice harus milik pembeli yang sama."))
    if payment.voided_at:
        raise ValidationError(_("Pembayaran ini sudah dibatalkan."))
    if amount > payment.unallocated_idr:
        raise ValidationError(_("%(invoice)s: %(amount)s lebih dari sisa pembayaran %(unallocated)s.") % {
            "invoice": invoice, "amount": _rp(amount), "unallocated": _rp(payment.unallocated_idr)})
    if amount > invoice.outstanding_idr:
        raise ValidationError(_("%(invoice)s hanya bersisa %(outstanding)s; yang diisi %(amount)s.") % {
            "invoice": invoice, "outstanding": _rp(invoice.outstanding_idr), "amount": _rp(amount)})
    return PaymentAllocation.objects.create(payment=payment, invoice=invoice, amount_idr=amount)


@transaction.atomic
def remove_allocation(actor, allocation, reason: str):
    """OWNER/MANAGER take a payment allocation off an invoice, with a reason.

 The money returns to the buyer's credit (it is still the same payment); the invoice's derived
 payment status follows. Logged in the audit log."""
    from core.audit import log_event

    require_finance(actor)
    if not (reason or "").strip():
        raise ValidationError(_("Alasan wajib diisi."))
    allocation = PaymentAllocation.objects.select_for_update().select_related("invoice", "payment").get(pk=allocation.pk)
    invoice = allocation.invoice
    summary = f"Lepas pembayaran {allocation.amount_idr} dari {invoice}"
    log_event(actor, "ALLOCATION_REMOVED", invoice, summary,
              before={"amount_idr": allocation.amount_idr, "payment_id": allocation.payment_id},
              after={"amount_idr": Decimal("0")}, reason=reason.strip())
    allocation.delete()
    return invoice


@transaction.atomic
def record_payment(actor, buyer, *, amount_idr, method, paid_on, reference="", proof=None,
                   allocations=(), into_drawer=False, withholding_slip_no="", apply_leftover=False) -> InvoicePayment:
    """Record money received; split over `allocations` [(invoice, amount)]; the rest is credit.
 `into_drawer` (CASH only): the cash goes into the open shift's drawer.
 `apply_leftover`: money left after `allocations` goes to the buyer's other open invoices, oldest due
 first, instead of staying as credit."""
    require_finance(actor)
    amount = q_money(amount_idr)
    if amount <= 0:
        raise ValidationError(_("Jumlah pembayaran harus lebih dari 0."))
    allocations = [(inv, q_money(a)) for inv, a in allocations if a and Decimal(a) > 0]
    applied = sum((a for _inv, a in allocations), ZERO)
    if applied > amount:
        raise ValidationError(_("Alokasi ke %(invoices)s berjumlah %(applied)s, lebih dari uang yang diterima %(amount)s.") % {
            "invoices": ", ".join(str(inv) for inv, _a in allocations), "applied": _rp(applied), "amount": _rp(amount)})
    if method == InvoicePaymentMethod.PPH_WITHHELD and not buyer.withholds_tax:
        raise ValidationError(_("%(buyer)s tidak ditandai memotong PPh.") % {"buyer": buyer})
    if method not in InvoicePaymentMethod.values:
        raise ValidationError(_("Metode pembayaran tidak dikenal."))
    slip = (withholding_slip_no or "").strip()
    if method == InvoicePaymentMethod.PPH_WITHHELD:
        if not slip:
            raise ValidationError(_("Potongan PPh 22 wajib disertai nomor bukti pungut."))
        if into_drawer:
            raise ValidationError(_("Potongan PPh 22 bukan uang tunai; tidak bisa masuk laci."))
    else:
        slip = ""
    payment = InvoicePayment.objects.create(buyer=buyer, amount_idr=amount, method=method, paid_on=paid_on,
                                            reference=reference, proof=proof or "", recorded_by=actor,
                                            withholding_slip_no=slip)
    if into_drawer:
        from pos.models import CashMovement, Shift

        if method != PaymentMethod.CASH:
            raise ValidationError(_("Hanya pembayaran tunai yang bisa masuk laci kasir."))
        shift = Shift.objects.select_for_update().filter(is_open=True).first()
        if shift is None:
            raise ValidationError(_('Tidak ada shift kasir yang terbuka; buka shift atau hilangkan centang "Masuk laci".'))
        CashMovement.objects.create(shift=shift, kind=CashMovement.Kind.INVOICE_PAYMENT, amount_idr=amount,
                                    payment=payment, note=f"{buyer}"[:255], created_by=actor)
    for invoice, alloc_amount in allocations:
        allocate_payment(actor, payment, invoice, alloc_amount)
    if apply_leftover:
        left = amount - applied
        for invoice in open_invoices(buyer):
            if left <= 0:
                break
            take = min(left, invoice.outstanding)
            allocate_payment(actor, payment, invoice, take)
            left -= take
    return payment


@transaction.atomic
def void_payment(actor, payment, reason: str):
    """OWNER voids a fully unallocated payment with a reason. The record is kept for the 10-year
 bookkeeping retention; it drops out of credit and reports. Cash that went into the drawer goes back
 out of the open shift."""
    from core.audit import log_event
    from pos.models import CashMovement, Shift

    if not user_has_role(actor, ROLE_OWNER):
        raise PermissionDenied(_("Hanya OWNER yang dapat membatalkan pembayaran."))
    if not (reason or "").strip():
        raise ValidationError(_("Alasan pembatalan wajib diisi."))
    payment = InvoicePayment.objects.select_for_update().get(pk=payment.pk)
    if payment.voided_at:
        raise ValidationError(_("Pembayaran ini sudah dibatalkan."))
    if payment.allocations.exists():
        raise ValidationError(_("Lepas dulu alokasinya dari invoice sebelum membatalkan pembayaran."))
    if payment.cash_movements.filter(kind=CashMovement.Kind.INVOICE_PAYMENT).exists():
        shift = Shift.objects.select_for_update().filter(is_open=True).first()
        if shift is None:
            raise ValidationError(_("Uang ini masuk laci kasir; buka shift agar pengembaliannya tercatat."))
        from pos.services import require_drawer_cash

        require_drawer_cash(shift, CashMovement.Kind.PAYMENT_VOID, payment.amount_idr)
        CashMovement.objects.create(shift=shift, kind=CashMovement.Kind.PAYMENT_VOID, amount_idr=payment.amount_idr,
                                    payment=payment, note=reason.strip()[:255], created_by=actor)
    payment.voided_at, payment.voided_by, payment.void_reason = timezone.now(), actor, reason.strip()
    payment.save(update_fields=["voided_at", "voided_by", "void_reason"])
    log_event(actor, "PAYMENT_VOID", payment, f"Batal {payment}", before={"amount_idr": payment.amount_idr},
              after={"amount_idr": Decimal("0")}, reason=payment.void_reason)
    return payment


def unpaid_invoices(qs=None):
    """ISSUED invoices with money still owed, each annotated `outstanding` (total − Σ allocations, rule 28).
    The one place the outstanding amount is computed for lists, totals, ageing and the bell."""
    from django.db.models import DecimalField, ExpressionWrapper, F, OuterRef, Subquery, Value
    from django.db.models.functions import Coalesce

    money = DecimalField(max_digits=16, decimal_places=2)
    paid = (PaymentAllocation.all_farms.filter(invoice=OuterRef("pk")).values("invoice")
            .annotate(s=Sum("amount_idr")).values("s"))
    qs = Invoice.objects.all() if qs is None else qs
    return (qs.filter(status=Invoice.Status.ISSUED)
            .annotate(paid_sum=Coalesce(Subquery(paid, output_field=money), Value(ZERO), output_field=money))
            .annotate(outstanding=ExpressionWrapper(F("total_idr") - F("paid_sum"), output_field=money))
            .filter(outstanding__gt=0))


def receivables_summary(today=None):
    """Outstanding and overdue totals over ISSUED invoices."""
    today = today or timezone.localdate()
    outstanding = overdue = ZERO
    for inv in unpaid_invoices():
        outstanding += inv.outstanding
        if inv.due_date and inv.due_date < today:
            overdue += inv.outstanding
    return {"outstanding": outstanding, "overdue": overdue}


AGEING_BUCKETS = [("current", _l("Belum jatuh tempo")), ("d1_30", _l("1–30 hari")), ("d31_60", _l("31–60 hari")),
                  ("d61_90", _l("61–90 hari")), ("d90p", _l("> 90 hari"))]


def _bucket(days_late: int) -> str:
    if days_late <= 0:
        return "current"
    if days_late <= 30:
        return "d1_30"
    if days_late <= 60:
        return "d31_60"
    return "d61_90" if days_late <= 90 else "d90p"


def receivables_ageing(today=None) -> dict:
    """Outstanding per buyer by days past due: 0 / 1–30 / 31–60 / 61–90 / > 90 (Asia/Jakarta)."""
    today = today or timezone.localdate()
    rows, totals = {}, {k: ZERO for k, _ in AGEING_BUCKETS}
    for inv in unpaid_invoices().select_related("buyer"):
        due = inv.outstanding
        key = _bucket((today - inv.due_date).days if inv.due_date else 0)
        row = rows.setdefault(inv.buyer_id, {"buyer": inv.buyer, **{k: ZERO for k, _ in AGEING_BUCKETS}, "total": ZERO})
        row[key] += due
        row["total"] += due
        totals[key] += due
    ordered = sorted(rows.values(), key=lambda r: (-r["d90p"], -r["d61_90"], -r["total"]))
    return {"buckets": AGEING_BUCKETS, "rows": ordered, "totals": {**totals, "total": sum(totals.values(), ZERO)}}


@transaction.atomic
def apply_credit(actor, buyer, invoice, amount) -> list:
    """Spend the buyer's credit on `invoice`: allocate older payments' unallocated remainders, oldest first."""
    require_finance(actor)
    amount = q_money(amount)
    if amount <= 0:
        raise ValidationError(_("Jumlah kredit harus lebih dari 0."))
    if amount > buyer_credit(buyer):
        raise ValidationError(_("Kredit pembeli hanya %(buyer_credit)s.") % {"buyer_credit": buyer_credit(buyer)})
    created = []
    remaining = amount
    for payment in InvoicePayment.objects.filter(buyer=buyer, voided_at__isnull=True).order_by("paid_on", "id"):
        if remaining <= 0:
            break
        take = min(remaining, payment.unallocated_idr)
        if take > 0:
            created.append(allocate_payment(actor, payment, invoice, take))
            remaining -= take
    return created


def update_buyer(actor, buyer, **fields) -> Buyer:
    require_finance(actor)
    for key, value in fields.items():
        setattr(buyer, key, value)
    buyer.full_clean()
    buyer.save()
    return buyer


def open_invoices(buyer):
    """ISSUED invoices of `buyer` with an outstanding balance, oldest due first."""
    return list(unpaid_invoices(Invoice.objects.filter(buyer=buyer)).order_by("due_date", "id"))


# ---------------------------------------------------------------------------
# Customer value
# ---------------------------------------------------------------------------


def with_customer_value(buyers):
    """Annotate a Buyer queryset with lifetime numbers over ISSUED invoices (draft and void never count):
    `ltgp` (lifetime gross profit = net revenue − COGS), `orders`, `first_order`, `last_order`."""
    from django.db.models import Count, DecimalField, Max, Min, OuterRef, Subquery, Value
    from django.db.models.functions import Coalesce

    from .models import InvoiceLine

    money = DecimalField(max_digits=16, decimal_places=2)
    issued = Invoice.objects.filter(buyer=OuterRef("pk"), status=Invoice.Status.ISSUED)
    revenue = (InvoiceLine.objects.filter(invoice__buyer=OuterRef("pk"), invoice__status=Invoice.Status.ISSUED)
               .order_by().values("invoice__buyer").annotate(s=Sum("net_revenue_idr")).values("s"))
    cogs = issued.order_by().values("buyer").annotate(s=Sum("total_cogs_idr")).values("s")
    return buyers.annotate(
        ltgp=Coalesce(Subquery(revenue, output_field=money), Value(ZERO), output_field=money)
        - Coalesce(Subquery(cogs, output_field=money), Value(ZERO), output_field=money),
        orders=Coalesce(Subquery(issued.order_by().values("buyer").annotate(c=Count("id")).values("c")), Value(0)),
        first_order=Subquery(issued.order_by().values("buyer").annotate(d=Min("issue_date")).values("d")),
        last_order=Subquery(issued.order_by().values("buyer").annotate(d=Max("issue_date")).values("d")),
    )


@dataclass
class Cadence:
    avg_gap_days: float | None  # average days between orders (needs two orders)
    days_since_last: int | None
    at_risk: bool  # no order for more than twice the usual gap


AT_RISK_FACTOR = 2


def customer_cadence(buyer, today=None) -> Cadence:
    """Buying rhythm from an annotated buyer (`with_customer_value`)."""
    today = today or timezone.localdate()
    last = getattr(buyer, "last_order", None)
    since = (today - last).days if last else None
    gap = None
    if getattr(buyer, "orders", 0) >= 2 and buyer.first_order and last:
        gap = (last - buyer.first_order).days / (buyer.orders - 1)
    at_risk = bool(gap and since is not None and since > AT_RISK_FACTOR * gap)
    return Cadence(avg_gap_days=gap, days_since_last=since, at_risk=at_risk)



# ---------------------------------------------------------------------------
# Payment accounts
# ---------------------------------------------------------------------------


def save_payment_account(actor, account=None, **fields):
    from core.audit import log_event
    from farm.bootstrap import ROLE_OWNER, user_has_role

    if not user_has_role(actor, ROLE_OWNER):
        raise PermissionDenied
    from .models import PaymentAccount

    if not (fields.get("label") or "").strip() or not (fields.get("provider") or "").strip():
        raise ValidationError(_("Isi label dan bank atau penyedia."))
    if not (fields.get("account_number") or "").strip() and not fields.get("qris") and not (account and account.qris):
        raise ValidationError(_("Isi nomor rekening atau unggah gambar QRIS."))
    is_new = account is None
    account = account or PaymentAccount()
    before = {} if is_new else account.as_snapshot()
    for k, v in fields.items():
        if k == "qris" and not v:
            continue  # keep the current image when no new file is uploaded
        setattr(account, k, v.strip() if isinstance(v, str) else v)
    account.save()
    if not is_new:
        log_event(actor, "PAYMENT_ACCOUNT_EDIT", account, _("Rekening %(label)s diubah") % {"label": account.label},
                  before=before, after=account.as_snapshot())
    return account


def set_payment_account_active(actor, account, is_active: bool):
    from farm.bootstrap import ROLE_OWNER, user_has_role

    if not user_has_role(actor, ROLE_OWNER):
        raise PermissionDenied
    account.is_active = is_active
    account.save(update_fields=["is_active"])
    return account


# ---------------------------------------------------------------------------
# Personal data (UU PDP): erase a buyer's contact details on request
# ---------------------------------------------------------------------------

BUYER_CONTACT_FIELDS = ("phone", "email", "address", "shipping_address", "notes")


@transaction.atomic
def erase_buyer_contact(actor, buyer):
    """Blank the buyer's contact fields. The name and every money record stay (10-year KUP retention);
    issued invoices keep their address snapshot."""
    from core.audit import log_event

    if not user_has_role(actor, ROLE_OWNER):
        raise PermissionDenied
    from .models import Buyer

    buyer = Buyer.objects.select_for_update().get(pk=buyer.pk)
    erased = [f for f in BUYER_CONTACT_FIELDS if getattr(buyer, f)]
    for f in BUYER_CONTACT_FIELDS:
        setattr(buyer, f, "")
    buyer.save(update_fields=list(BUYER_CONTACT_FIELDS))
    log_event(actor, "CONTACT_ERASED", buyer, _("Data kontak %(name)s dihapus") % {"name": buyer.name},
              before={"fields": erased}, after={})
    return buyer
