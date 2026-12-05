from django.utils.translation import gettext as _
"""Read-only reporting services: traceability and analytics KPIs.

All money math stays in Decimal; whole-Rupiah rounding happens only in templates.
Date ranges are Asia/Jakarta calendar days, inclusive on both ends.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Prefetch, Sum
from django.utils import timezone

from farm.bootstrap import builtin_label
from farm.models import ActivityLog, CropCycle, Expense, HarvestBatch, InputPurchase
from inventory.models import SpoilageRecord, StockLot
from invoicing.models import InvoiceLineLotAllocation
from pos.models import LineLotAllocation, OrderLineItem, SaleOrder
from pos.services import JAKARTA, jakarta_date

ZERO = Decimal("0")
MONEY_STEP = Decimal("0.01")


def _money(value) -> Decimal:
    return Decimal(value or 0).quantize(MONEY_STEP, rounding=ROUND_HALF_UP)


def _local(dt):
    return timezone.localtime(dt, JAKARTA) if dt else None


# ---------------------------------------------------------------------------
# Forward traceability: cycle → activities → expenses → batches → lots → spoilage → sales
# ---------------------------------------------------------------------------


@dataclass
class LotTrace:
    lot: StockLot
    spoilages: list
    allocations: list  # LineLotAllocation with line.order
    invoice_allocations: list = field(default_factory=list)  # InvoiceLineLotAllocation with line.invoice
    sold_kg: Decimal = ZERO
    voided_kg: Decimal = ZERO
    spoiled_kg: Decimal = ZERO


@dataclass
class BatchTrace:
    batch: HarvestBatch
    expenses: list
    lots: list[LotTrace]


@dataclass
class ForwardTrace:
    cycle: CropCycle
    activities: list
    batches: list[BatchTrace]
    unabsorbed_expenses: list
    totals: dict = field(default_factory=dict)


def forward_trace(cycle: CropCycle) -> ForwardTrace:
    cycle = CropCycle.objects.select_related("element", "variety").get(pk=cycle.pk)
    activities = list(
        ActivityLog.objects.filter(cycle=cycle)
        .select_related("input_item", "recorded_by")
        .prefetch_related("usage_expenses")
        .order_by("logged_at", "id")
    )
    batches = (
        HarvestBatch.objects.filter(cycle=cycle)
        .order_by("harvested_at", "id")
        .prefetch_related(
            Prefetch("absorbed_expenses", queryset=Expense.objects.select_related("category", "vendor").order_by("date_incurred", "id")),
            Prefetch(
                "lots",
                queryset=StockLot.objects.select_related("product__variety").prefetch_related(
                    Prefetch("spoilages", queryset=SpoilageRecord.objects.order_by("recorded_at", "id")),
                    Prefetch(
                        "allocations",
                        queryset=LineLotAllocation.objects.select_related("line__order", "line__product").order_by(
                            "line__order__created_at", "id"
                        ),
                    ),
                    Prefetch(
                        "invoice_allocations",
                        queryset=InvoiceLineLotAllocation.objects.select_related("line__invoice__buyer").order_by(
                            "line__invoice__issued_at", "id"
                        ),
                    ),
                ).order_by("product__grade"),
            ),
        )
    )

    totals = defaultdict(Decimal)
    batch_traces = []
    for batch in batches:
        lot_traces = []
        for lot in batch.lots.all():
            allocations = list(lot.allocations.all())
            spoilages = list(lot.spoilages.all())
            inv_allocs = list(lot.invoice_allocations.all())
            lt = LotTrace(lot=lot, spoilages=spoilages, allocations=allocations, invoice_allocations=inv_allocs)
            for a in inv_allocs:
                if a.line.invoice.status == "ISSUED":
                    lt.sold_kg += a.qty_kg
                    totals["revenue"] += a.line.net_revenue_idr * a.qty_kg / a.line.qty_kg
                    totals["cogs"] += a.qty_kg * a.unit_cogs_idr
                else:
                    lt.voided_kg += a.qty_kg
            for a in allocations:
                if a.line.order.status == SaleOrder.Status.COMPLETED:
                    lt.sold_kg += a.qty_kg
                    totals["revenue"] += a.line.net_revenue_idr * a.qty_kg / a.line.qty_kg
                    totals["cogs"] += a.qty_kg * a.unit_cogs_idr
                else:
                    lt.voided_kg += a.qty_kg
            lt.spoiled_kg = sum((s.qty_kg for s in spoilages if not s.reversed_at), ZERO)
            totals["sold_kg"] += lt.sold_kg
            totals["spoiled_kg"] += lt.spoiled_kg
            totals["spoilage_loss"] += sum((s.loss_idr for s in spoilages if not s.reversed_at), ZERO)
            totals["remaining_kg"] += lot.qty_remaining_kg
            lot_traces.append(lt)
        totals["harvested_kg"] += batch.high_quality_kg + batch.low_quality_kg
        totals["absorbed_cost"] += batch.absorbed_cost_idr
        batch_traces.append(BatchTrace(batch=batch, expenses=list(batch.absorbed_expenses.all()), lots=lot_traces))

    unabsorbed = list(
        Expense.objects.filter(cycle=cycle, status=Expense.Status.APPROVED, absorbed_by__isnull=True)
        .select_related("category", "vendor")
        .order_by("date_incurred", "id")
    )
    totals["unabsorbed_cost"] = sum((e.amount_idr for e in unabsorbed), ZERO)
    totals["revenue"] = _money(totals["revenue"])
    totals["cogs"] = _money(totals["cogs"])
    totals["gross_margin"] = totals["revenue"] - totals["cogs"]
    return ForwardTrace(cycle, activities, batch_traces, unabsorbed, dict(totals))


# The cycle trace downloads as a ZIP of one CSV per table; the IDs (CYC-, ACT-, EXP-, HB-, LOT-, SUS-)
# link the tables. Sales stay on the order trace (one table).
SIKLUS_HEADER = ["Siklus", "Varietas", "Lingkungan", "Jenis lingkungan", "Tahap", "Tanggal tanam",
                 "Perkiraan panen", "Ditutup", "Kg panen", "Biaya terserap (Rp)", "Biaya tak terserap (Rp)"]
KEGIATAN_HEADER = ["Kegiatan", "Siklus", "Waktu", "Jenis", "Tahap", "Saprodi", "Jumlah", "Satuan", "Biaya (Rp)",
                   "Catatan"]
BIAYA_HEADER = ["Biaya", "Siklus", "Kegiatan", "Batch panen", "Tanggal", "Kategori", "Keterangan", "Nilai (Rp)"]
PANEN_HEADER = ["Batch panen", "Siklus", "Waktu panen", "Kg HIGH", "Kg LOW", "Kg susut panen", "Biaya terserap (Rp)",
                "HPP/kg HIGH", "HPP/kg LOW"]
LOT_HEADER = ["Lot", "Batch panen", "Siklus", "Produk", "Grade", "Tanggal panen", "Kg awal", "HPP/kg", "Kg terjual",
              "Kg susut", "Kg sisa"]
SUSUT_HEADER = ["Susut", "Lot", "Batch panen", "Siklus", "Waktu", "Alasan", "Kg", "Kerugian (Rp)", "Catatan",
                "Dibatalkan pada", "Alasan pembatalan"]


def _when(dt):
    return _local(dt).isoformat(timespec="minutes") if dt else ""


def _expense_row(e, cyc: str, batch_ref: str):
    act = f"ACT-{e.source_activity_id}" if e.source_activity_id else ""
    return [f"EXP-{e.pk}", cyc, act, batch_ref, e.date_incurred.isoformat(), str(e.category),
            e.narration or (str(e.vendor) if e.vendor_id else e.get_source_display()), e.amount_idr]


def forward_csv_tables(trace: ForwardTrace) -> dict:
    """{file name: rows} for the cycle trace ZIP, each table with its own header."""
    c = trace.cycle
    cyc = f"CYC-{c.pk}"
    t = trace.totals
    siklus = [SIKLUS_HEADER, [
        cyc, c.variety.name, c.element.name, c.element.get_element_type_display(), c.get_stage_display(),
        c.planting_start_date.isoformat(), c.expected_harvest_date.isoformat() if c.expected_harvest_date else "",
        _when(c.closed_at), t.get("harvested_kg", ZERO), t.get("absorbed_cost", ZERO), t.get("unabsorbed_cost", ZERO),
    ]]
    kegiatan = [KEGIATAN_HEADER]
    for a in trace.activities:
        cost = sum((e.amount_idr for e in a.usage_expenses.all()), ZERO)
        kegiatan.append([
            f"ACT-{a.pk}", cyc, _when(a.logged_at), a.get_activity_type_display(), a.get_stage_at_activity_display(),
            a.input_item.name if a.input_item else "", a.quantity if a.input_item else "",
            a.unit if a.input_item else "", cost or "", " · ".join(x for x in (a.task_name, a.notes) if x),
        ])
    biaya, panen, lots, susut = [BIAYA_HEADER], [PANEN_HEADER], [LOT_HEADER], [SUSUT_HEADER]
    for bt in trace.batches:
        b = bt.batch
        hb = f"HB-{b.pk}"
        biaya.extend(_expense_row(e, cyc, hb) for e in bt.expenses)
        panen.append([hb, cyc, _when(b.harvested_at), b.high_quality_kg, b.low_quality_kg, b.harvest_loss_kg,
                      b.absorbed_cost_idr, b.unit_cogs_high_idr, b.unit_cogs_low_idr])
        for lt in bt.lots:
            lot = lt.lot
            ref = f"LOT-{lot.pk}"
            lots.append([ref, hb, cyc, lot.product.variety.name, lot.product.get_grade_display(),
                         _local(lot.harvested_at).date().isoformat(), lot.qty_initial_kg, lot.unit_cogs_idr,
                         lt.sold_kg, lt.spoiled_kg, lot.qty_remaining_kg])
            for sp in lt.spoilages:
                susut.append([f"SUS-{sp.pk}", ref, hb, cyc, _when(sp.recorded_at), sp.get_reason_display(), sp.qty_kg,
                              sp.loss_idr, sp.notes, _when(sp.reversed_at), sp.reversal_reason])
    biaya.extend(_expense_row(e, cyc, "") for e in trace.unabsorbed_expenses)
    return {"siklus.csv": siklus, "kegiatan.csv": kegiatan, "biaya.csv": biaya, "panen.csv": panen,
            "lot.csv": lots, "susut.csv": susut}


# ---------------------------------------------------------------------------
# Backward traceability: receipt line → lots → batch → cycle → element
# ---------------------------------------------------------------------------


def backward_trace(order: SaleOrder) -> SaleOrder:
    """The order with lines → allocations → lot → batch → cycle → element prefetched."""
    return (
        SaleOrder.objects.select_related("cashier", "voided_by")
        .prefetch_related(
            Prefetch(
                "lines",
                queryset=OrderLineItem.objects.select_related("product__variety").prefetch_related(
                    Prefetch(
                        "allocations",
                        queryset=LineLotAllocation.objects.select_related(
                            "lot__product", "lot__harvest_batch__cycle__element", "lot__harvest_batch__cycle__variety"
                        ).order_by("lot__harvested_at", "lot_id"),
                    )
                ),
            )
        )
        .get(pk=order.pk)
    )


BACKWARD_CSV_HEADER = [
    "Nomor order", "Tanggal order", "Status", "Produk", "Kg baris", "Harga/kg", "Lot", "Kg dari lot",
    "HPP/kg lot", "Batch panen", "Tanggal panen", "Siklus", "Varietas", "Tahap siklus", "Elemen", "Jenis elemen",
]


def backward_csv_rows(order: SaleOrder):
    yield BACKWARD_CSV_HEADER
    for line in order.lines.all():
        for a in line.allocations.all():
            batch = a.lot.harvest_batch
            cycle = batch.cycle
            yield [
                order.order_number, _local(order.created_at).isoformat(timespec="minutes"), order.get_status_display(),
                str(line.product), line.qty_kg, line.unit_price_idr, f"LOT-{a.lot_id}", a.qty_kg, a.unit_cogs_idr,
                f"HB-{batch.pk}", _local(batch.harvested_at).date().isoformat(), f"CYC-{cycle.pk}", cycle.variety.name,
                cycle.get_stage_display(), cycle.element.name, cycle.element.get_element_type_display(),
            ]


# ---------------------------------------------------------------------------
# Analytics
# ---------------------------------------------------------------------------


def day_bounds(start, end):
    """[start 00:00, end+1 00:00) in Asia/Jakarta as aware datetimes."""
    lo = datetime.combine(start, time.min, tzinfo=JAKARTA)
    hi = datetime.combine(end + timedelta(days=1), time.min, tzinfo=JAKARTA)
    return lo, hi


def _sum(qs, field_name) -> Decimal:
    return qs.aggregate(s=Sum(field_name))["s"] or ZERO


def payment_split(start, end) -> list:
    """Money received per method: POS sales by sale date (completed orders, what the customer paid)
 plus invoice payments by paid date. Cash basis — it answers "how much came in as QRIS this week"."""
    from farm.models import PaymentMethod
    from invoicing.models import InvoicePayment

    lo, hi = day_bounds(start, end)
    pos_rows = dict(SaleOrder.objects.filter(status=SaleOrder.Status.COMPLETED, created_at__gte=lo, created_at__lt=hi)
                    .values_list("payment_method").annotate(s=Sum("total_gross_idr")))
    inv_rows = dict(InvoicePayment.objects.filter(paid_on__gte=start, paid_on__lte=end, voided_at__isnull=True)
                    .values_list("method").annotate(s=Sum("amount_idr")))
    rows = []
    from invoicing.models import InvoicePaymentMethod

    for value, label in InvoicePaymentMethod.choices:  # includes "Potongan PPh" (invoice only)
        p, i = pos_rows.get(value) or ZERO, inv_rows.get(value) or ZERO
        if p or i:
            rows.append({"method": label, "pos": p, "invoice": i, "total": p + i})
    return rows


def dashboard_metrics(start, end) -> dict:
    """Rule 30: revenue/margin net of invoice discount; invoices accrue on `issue_date`."""
    from invoicing.models import Invoice, InvoiceLine
    from invoicing.services import receivables_summary

    lo, hi = day_bounds(start, end)
    orders = SaleOrder.objects.filter(status=SaleOrder.Status.COMPLETED, created_at__gte=lo, created_at__lt=hi)
    invoices = Invoice.objects.filter(status=Invoice.Status.ISSUED, issue_date__gte=start, issue_date__lte=end)
    inv_lines = InvoiceLine.objects.filter(invoice__in=invoices)

    pos_revenue = _sum(orders, "total_revenue_idr")
    inv_revenue = _sum(inv_lines, "net_revenue_idr")
    revenue = pos_revenue + inv_revenue
    cogs = _sum(orders, "total_cogs_idr") + _sum(invoices, "total_cogs_idr")
    gross = revenue - cogs
    other_income = _sum(invoices, "shipping_idr")  # Shipping is outside gross margin
    spoilage = _sum(SpoilageRecord.objects.filter(recorded_at__gte=lo, recorded_at__lt=hi, reversed_at__isnull=True),
                    "loss_idr")
    approved = Expense.objects.filter(status=Expense.Status.APPROVED)
    # Rule 8: leftovers of cycles closed in the period are written off.
    unabsorbed = _sum(
        approved.filter(absorbed_by__isnull=True, cycle__is_active=False, cycle__closed_at__gte=lo, cycle__closed_at__lt=hi),
        "amount_idr",
    )
    # Rule 7: GENERAL expenses and ELEMENT expenses with no cycle are operating overhead.
    overhead_qs = approved.filter(cycle__isnull=True, date_incurred__gte=start, date_incurred__lte=end)
    overhead = _sum(overhead_qs, "amount_idr")
    net = gross + other_income - spoilage - unabsorbed - overhead
    purchases = sum(
        (p.qty * p.cost_per_unit_idr for p in InputPurchase.objects.filter(purchased_at__gte=lo, purchased_at__lt=hi)),
        ZERO,
    )
    receivables = receivables_summary()

    kpis = {
        "revenue": revenue,
        "cogs": cogs,
        "gross_margin": gross,
        "gross_margin_pct": (gross / revenue * 100) if revenue else None,
        "spoilage_loss": spoilage,
        "unabsorbed_cost": unabsorbed,
        "overhead": overhead,
        "overhead_general": _sum(overhead_qs.filter(scope=Expense.Scope.GENERAL), "amount_idr"),
        "other_income": other_income,
        "net_profit": net,
        "orders": orders.count(),
        "invoices": invoices.count(),
        "transactions": orders.count() + invoices.count(),
        "input_purchases": _money(purchases),
        "revenue_pos": pos_revenue,
        "revenue_invoice": inv_revenue,
        "receivables_outstanding": receivables["outstanding"],
        "receivables_overdue": receivables["overdue"],
    }

    # Daily revenue / COGS series (POS by sale time, invoices by issue date).
    daily = {start + timedelta(days=i): [ZERO, ZERO] for i in range((end - start).days + 1)}
    for created_at, rev, cost in orders.values_list("created_at", "total_revenue_idr", "total_cogs_idr"):
        bucket = daily.setdefault(jakarta_date(created_at), [ZERO, ZERO])
        bucket[0] += rev
        bucket[1] += cost
    for inv in invoices.prefetch_related("lines"):
        bucket = daily.setdefault(inv.issue_date, [ZERO, ZERO])
        bucket[0] += sum((ln.net_revenue_idr for ln in inv.lines.all()), ZERO)
        bucket[1] += inv.total_cogs_idr

    # Margin by variety × grade, from the exact lot allocations of both channels.
    by_product: dict[tuple, dict] = {}
    pos_lines = OrderLineItem.objects.filter(order__in=orders).select_related("product__variety").prefetch_related("allocations")
    b2b_lines = inv_lines.select_related("product__variety").prefetch_related("allocations")
    for line in list(pos_lines) + list(b2b_lines):
        key = (line.product.variety.name, line.product.grade)
        row = by_product.setdefault(key, {"variety": key[0], "grade": key[1], "kg": ZERO, "revenue": ZERO, "cogs": ZERO})
        row["kg"] += line.qty_kg
        row["revenue"] += line.net_revenue_idr
        row["cogs"] += sum((a.qty_kg * a.unit_cogs_idr for a in line.allocations.all()), ZERO)
    from farm.models import Variety
    from farm.services import first_harvest_skewed_varieties

    skewed = {str(v) for v in Variety.objects.filter(pk__in=first_harvest_skewed_varieties())}
    margin_rows = []
    for row in sorted(by_product.values(), key=lambda r: (r["variety"], r["grade"])):
        row["first_harvest_skew"] = str(row["variety"]) in skewed
        row["revenue"], row["cogs"] = _money(row["revenue"]), _money(row["cogs"])
        row["margin"] = row["revenue"] - row["cogs"]
        row["margin_pct"] = (row["margin"] / row["revenue"] * 100) if row["revenue"] else None
        margin_rows.append(row)
    top_products = sorted(margin_rows, key=lambda r: r["revenue"], reverse=True)[:5]

    # Sellable (graded) kg per m² by element type, over elements that harvested in range.
    yield_by_type: dict[str, dict] = {}
    batches = HarvestBatch.objects.filter(harvested_at__gte=lo, harvested_at__lt=hi).select_related("cycle__element")
    for b in batches:
        element = b.cycle.element
        row = yield_by_type.setdefault(
            element.element_type,
            {"type": element.get_element_type_display(), "kg": ZERO, "elements": {}},
        )
        row["kg"] += b.high_quality_kg + b.low_quality_kg
        row["elements"][element.pk] = element.area_m2
    yield_rows = []
    for row in yield_by_type.values():
        area = sum(row["elements"].values(), ZERO)
        yield_rows.append({
            "type": row["type"], "kg": row["kg"], "area_m2": area,
            "kg_per_m2": (row["kg"] / area).quantize(Decimal("0.001")) if area else ZERO,
        })
    yield_rows.sort(key=lambda r: r["kg_per_m2"], reverse=True)

    expense_rows = [
        {"category": builtin_label(r["category__name"]), "amount": r["s"]}
        for r in approved.filter(date_incurred__gte=start, date_incurred__lte=end)
        .values("category__name")
        .annotate(s=Sum("amount_idr"))
        .order_by("-s")
    ]

    # Average order value over both channels — what one sale is worth.
    kpis["aov"] = _money(revenue / kpis["transactions"]) if kpis["transactions"] else None

    return {
        "start": start,
        "end": end,
        "kpis": kpis,
        "payment_split": payment_split(start, end),
        "daily": [{"date": d, "revenue": v[0], "cogs": v[1]} for d, v in sorted(daily.items())],
        "margin_by_product": margin_rows,
        "top_products": top_products,
        "yield_by_type": yield_rows,
        "expenses_by_category": expense_rows,
    }


def research_metrics(start, end) -> dict:
    """A Riset farm's analytics. Approved cost per element in the range; per cycle with a harvest in the
 range: kg, kg/ha, absorbed cost and cost per kg; cycles of the same crop side by side with their treatment."""
    from farm.models import CropCycle, FarmElement, HarvestBatch

    lo, hi = day_bounds(start, end)
    approved = Expense.objects.filter(status=Expense.Status.APPROVED, date_incurred__gte=start, date_incurred__lte=end)
    by_element = {row["element"]: row["s"] for row in approved.values("element").annotate(s=Sum("amount_idr"))}
    names = dict(FarmElement.objects.values_list("pk", "name"))
    cost_rows = sorted(({"element": names.get(pk, "") if pk else _("Umum"), "cost": v} for pk, v in by_element.items()),
                       key=lambda r: -r["cost"])

    batches = HarvestBatch.objects.filter(harvested_at__gte=lo, harvested_at__lt=hi)
    cycle_ids = set(batches.values_list("cycle_id", flat=True))
    cycles = []
    for c in CropCycle.objects.filter(pk__in=cycle_ids).select_related("element", "variety"):
        agg = c.harvests.aggregate(kg=Sum("high_quality_kg"), lo=Sum("low_quality_kg"), cost=Sum("absorbed_cost_idr"))
        kg = (agg["kg"] or ZERO) + (agg["lo"] or ZERO)
        cost = agg["cost"] or ZERO
        ha = (c.effective_area_m2 or ZERO) / Decimal("10000")
        cycles.append({
            "cycle": c, "crop": c.variety.crop, "variety": c.variety.name, "element": c.element.name,
            "treatment": c.treatment, "kg": kg, "kg_ha": (kg / ha).quantize(Decimal("0.1")) if ha else None,
            "cost": cost, "cost_per_kg": (cost / kg).quantize(Decimal("1")) if kg else None,
        })
    cycles.sort(key=lambda r: (r["crop"], r["variety"], r["element"]))
    by_crop = {}
    for r in cycles:
        by_crop.setdefault(r["crop"], []).append(r)
    comparisons = [{"crop": crop, "rows": rows} for crop, rows in by_crop.items() if len(rows) > 1]
    return {"cost_by_element": cost_rows, "total_cost": sum((r["cost"] for r in cost_rows), ZERO),
            "cycles": cycles, "comparisons": comparisons, "harvest_kg": sum((r["kg"] for r in cycles), ZERO)}
