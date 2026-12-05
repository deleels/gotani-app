"""Upstream production models: elements, cycles, inputs, expenses, harvests.

Business rules live in `farm/services.py`; models only carry structure and
DB-level invariants (constraints) that must hold regardless of code path.
"""

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from datetime import timedelta

from django.db import models
from django.db.models.functions import Lower
from django.db.models import Q
from django.utils import timezone
from core.tenancy import FarmOwned, scoped

# Shared precisions.
QTY = {"max_digits": 10, "decimal_places": 3}
MONEY = {"max_digits": 14, "decimal_places": 2}


class Unit(models.TextChoices):
    L = "L", _l("Liter")
    ML = "mL", _l("Mililiter")
    KG = "KG", _l("Kilogram")
    G = "G", _l("Gram")


class PaymentMethod(models.TextChoices):
    CASH = "CASH", _l("Tunai")
    QRIS = "QRIS", _l("QRIS")
    TRANSFER = "TRANSFER", _l("Transfer")


class VoidReason(models.TextChoices):
    """Why a POS order or an invoice was voided. OTHER needs a note."""

    WRONG_ENTRY = "WRONG_ENTRY", _l("Salah input")
    WRONG_PRICE = "WRONG_PRICE", _l("Salah harga / produk")
    CUSTOMER_CANCELLED = "CUSTOMER_CANCELLED", _l("Pembeli batal")
    PAYMENT_FAILED = "PAYMENT_FAILED", _l("Pembayaran gagal")
    OTHER = "OTHER", _l("Lainnya")


class Variety(FarmOwned):
    name = models.CharField(_l("nama"), max_length=100)
    crop = models.CharField(_l("tanaman"), max_length=100)
    # Optional FAO crop coefficient; water need = ET₀ × Kc. Empty → only ET₀ is shown.
    kc = models.DecimalField(_l("koefisien tanaman (Kc)"), max_digits=4, decimal_places=2, null=True, blank=True,
                             validators=[MinValueValidator(Decimal("0.1")), MaxValueValidator(Decimal("2"))],
                             help_text=_l("Contoh: cabai 1,05 · melon 1,0 · kakao 1,0 (FAO-56, fase tengah)."))
    days_to_harvest = models.PositiveIntegerField(_l("umur panen (hari)"), null=True, blank=True)
    notes = models.TextField(_l("catatan budidaya"), blank=True)  # Shown on the cycle page

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["farm", "name"], name="variety_unique_farm_name")]
        verbose_name = _l("varietas")
        verbose_name_plural = _l("varietas")

    def __str__(self):
        return self.name


class FarmElement(FarmOwned):
    class ElementType(models.TextChoices):
        GREENHOUSE = "GREENHOUSE", _l("Greenhouse")
        OPEN_FIELD = "OPEN_FIELD", _l("Lahan Terbuka")
        HYDROPONIC = "HYDROPONIC", _l("Hidroponik")
        SCREEN_HOUSE = "SCREEN_HOUSE", _l("Screen House")
        SHADENET = "SHADENET", _l("Shadenet")

    name = models.CharField(_l("nama"), max_length=100)
    element_type = models.CharField(_l("jenis"), max_length=20, choices=ElementType.choices)
    area_m2 = models.DecimalField(_l("luas (m²)"), max_digits=10, decimal_places=2)
    is_active = models.BooleanField(_l("aktif"), default=True)

    class Meta:
        ordering = ["name"]
        verbose_name = _l("lingkungan tumbuh")
        verbose_name_plural = _l("lingkungan tumbuh")
        constraints = [
            models.UniqueConstraint(fields=["farm", "name"], name="element_unique_farm_name"),
            models.CheckConstraint(condition=Q(area_m2__gt=0), name="farmelement_area_positive"),
        ]

    def __str__(self):
        return self.name


class CropCycle(models.Model):
    objects, all_farms = scoped("element__farm")
    class Stage(models.TextChoices):
        PLANTING = "PLANTING", _l("Penanaman")
        SPROUTING = "SPROUTING", _l("Perkecambahan")
        TRANSPLANTING = "TRANSPLANTING", _l("Pindah Tanam")
        VEGETATIVE = "VEGETATIVE", _l("Vegetatif")
        FLOWERING = "FLOWERING", _l("Pembungaan")
        FRUITING = "FRUITING", _l("Pembuahan")
        HARVESTING = "HARVESTING", _l("Panen")
        CLEARING = "CLEARING", _l("Pembersihan")

    # Forward-only order used by stage transition rules (rule 1).
    STAGE_ORDER = [s.value for s in Stage]

    element = models.ForeignKey(
        FarmElement, on_delete=models.PROTECT, related_name="cycles", verbose_name=_l("lingkungan")
    )
    variety = models.ForeignKey(
        Variety, on_delete=models.PROTECT, related_name="cycles", verbose_name=_l("varietas")
    )
    stage = models.CharField(_l("tahap"), max_length=20, choices=Stage.choices, default=Stage.PLANTING)
    planting_start_date = models.DateField(_l("tanggal mulai tanam"))
    # Plant count — the one deliberate non-kg quantity.
    planted_qty = models.PositiveIntegerField(_l("jumlah tanaman"), null=True, blank=True)

    class PlantedUnit(models.TextChoices):  # A label for the count; no conversion
        PLANT = "PLANT", _l("batang")
        TRAY = "TRAY", _l("tray")
        POLYBAG = "POLYBAG", _l("polybag")
        HOLE = "HOLE", _l("lubang")
        # An orchard planted years ago is a cycle in pohon with its real start date.
        TREE = "TREE", _l("pohon")
        CLUMP = "CLUMP", _l("rumpun")
        POT = "POT", _l("pot")
        BED = "BED", _l("bedengan")
        SEED = "SEED", _l("biji")

    planted_unit = models.CharField(_l("satuan tanam"), max_length=10, choices=PlantedUnit.choices,
                                    default=PlantedUnit.PLANT)
    expected_harvest_date = models.DateField(_l("perkiraan panen"), null=True, blank=True)
    # The treatment on this plot ("Perlakuan"), compared across cycles of the same crop on a Riset farm.
    treatment = models.CharField(_l("perlakuan"), max_length=120, blank=True)
    expected_yield_kg = models.DecimalField(_l("perkiraan hasil (kg)"), null=True, blank=True, **QTY)
    # The crop's share of a lingkungan that holds several crops; blank = the rest of the lingkungan.
    area_m2 = models.DecimalField(_l("luas tanam (m²)"), max_digits=12, decimal_places=2, null=True, blank=True)
    is_active = models.BooleanField(_l("aktif"), default=True)
    closed_at = models.DateTimeField(_l("ditutup pada"), null=True, blank=True)

    class Meta:
        ordering = ["-planting_start_date", "-id"]
        verbose_name = _l("siklus tanam")
        verbose_name_plural = _l("siklus tanam")
        constraints = [
            models.CheckConstraint(condition=Q(area_m2__isnull=True) | Q(area_m2__gt=0), name="cropcycle_area_positive"),
            models.CheckConstraint(
                condition=Q(expected_yield_kg__isnull=True) | Q(expected_yield_kg__gte=0),
                name="cropcycle_expected_yield_nonneg",
            ),
        ]

    def __str__(self):
        return f"{self.variety} @ {self.element} ({self.planting_start_date:%Y-%m-%d})"

    @property
    def effective_area_m2(self):
        """Own area, else the rest of the lingkungan beside the other active crops (all of it once closed)."""
        if self.area_m2:
            return self.area_m2
        el = self.element
        if not self.is_active:
            return el.area_m2
        taken = (el.cycles.filter(is_active=True, area_m2__isnull=False).exclude(pk=self.pk)
                 .aggregate(s=models.Sum("area_m2"))["s"] or Decimal("0"))
        return max(el.area_m2 - taken, Decimal("0"))

    @property
    def stage_index(self) -> int:
        return self.STAGE_ORDER.index(self.stage)

    def days_growing(self, today=None) -> int:
        """Rule 13: max(0, today − start); closed cycles stop at `closed_at`."""
        if not self.is_active and self.closed_at:
            end = timezone.localdate(self.closed_at)
        else:
            end = today or timezone.localdate()
        return max(0, (end - self.planting_start_date).days)

    def is_harvest_overdue(self, today=None) -> bool:
        """Past `expected_harvest_date` without reaching HARVESTING (rule 32)."""
        today = today or timezone.localdate()
        return bool(
            self.is_active and self.expected_harvest_date and self.expected_harvest_date < today
            and self.stage_index < self.STAGE_ORDER.index(self.Stage.HARVESTING)
        )


class InputItem(FarmOwned):
    class ItemType(models.TextChoices):
        FERTILIZER = "FERTILIZER", _l("Pupuk")
        PESTICIDE = "PESTICIDE", _l("Pestisida")
        SEED = "SEED", _l("Benih")

    name = models.CharField(_l("nama"), max_length=100)
    item_type = models.CharField(_l("jenis"), max_length=20, choices=ItemType.choices)
    unit = models.CharField(_l("satuan"), max_length=4, choices=Unit.choices)
    stock_qty = models.DecimalField(_l("stok"), default=0, **QTY)
    avg_cost_per_unit_idr = models.DecimalField(_l("biaya rata-rata per satuan"), default=0, **MONEY)
    min_alert_qty = models.DecimalField(_l("batas peringatan stok"), default=0, **QTY)
    # Pre-harvest interval from the pesticide label (Permentan 43/2019); warning only.
    phi_days = models.PositiveSmallIntegerField(_l("masa henti (hari)"), null=True, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = _l("saprodi")
        verbose_name_plural = _l("saprodi")
        constraints = [
            models.UniqueConstraint(fields=["farm", "name"], name="inputitem_unique_farm_name"),
            models.CheckConstraint(condition=Q(stock_qty__gte=0), name="inputitem_stock_nonnegative"),
            models.CheckConstraint(
                condition=Q(avg_cost_per_unit_idr__gte=0), name="inputitem_avg_cost_nonnegative"
            ),
            models.CheckConstraint(
                condition=Q(min_alert_qty__gte=0), name="inputitem_min_alert_nonnegative"
            ),
        ]

    @property
    def unit_label(self):
        """kg, g, L, mL as written (the stored codes are KG / G)."""
        from farm.templatetags.gotani import unitlabel

        return unitlabel(self.unit)

    def __str__(self):
        return f"{self.name} ({self.unit})"

    @property
    def is_low_stock(self) -> bool:
        return self.stock_qty <= self.min_alert_qty


class Supplier(FarmOwned):
    """One list of suppliers shared by input purchases and expense vendors. No ledger, no payables."""

    name = models.CharField(_l("nama"), max_length=150)
    phone = models.CharField(_l("telepon"), max_length=30, blank=True)
    notes = models.TextField(_l("catatan"), blank=True)
    is_active = models.BooleanField(_l("aktif"), default=True)
    created_at = models.DateTimeField(_l("dibuat pada"), auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = _l("pemasok")
        verbose_name_plural = _l("pemasok")
        constraints = [models.UniqueConstraint("farm", Lower("name"), name="uniq_supplier_farm_name_ci")]

    def __str__(self):
        return self.name


class InputPurchase(models.Model):
    """Inventory asset purchase — cash-out report only, never P&L."""
    objects, all_farms = scoped("item__farm")

    item = models.ForeignKey(
        InputItem, on_delete=models.PROTECT, related_name="purchases", verbose_name=_l("saprodi")
    )
    qty = models.DecimalField(_l("jumlah"), **QTY)
    cost_per_unit_idr = models.DecimalField(_l("harga per satuan"), **MONEY)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, null=True, blank=True,
                                 related_name="purchases", verbose_name=_l("pemasok"))
    # How it was paid and the receipt, like Biaya. Not linked to the cash drawer.
    payment_method = models.CharField(_l("metode pembayaran"), max_length=10, choices=PaymentMethod.choices,
                                      default=PaymentMethod.CASH)
    receipt = models.FileField(_l("bukti"), upload_to="receipts/%Y/%m/", blank=True)
    purchased_at = models.DateTimeField(_l("dibeli pada"), default=timezone.now)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_l("dicatat oleh"),
    )

    class Meta:
        ordering = ["-purchased_at", "-id"]
        verbose_name = _l("pembelian saprodi")
        verbose_name_plural = _l("pembelian saprodi")
        constraints = [
            models.CheckConstraint(condition=Q(qty__gt=0), name="inputpurchase_qty_positive"),
            models.CheckConstraint(
                condition=Q(cost_per_unit_idr__gt=0), name="inputpurchase_cost_positive"
            ),
        ]

    def __str__(self):
        from farm.templatetags.gotani import kg, rupiah

        return f"{self.item.name} +{kg(self.qty)} {self.item.unit} @ {rupiah(self.cost_per_unit_idr)}"

    @property
    def total_cost_idr(self):
        return self.qty * self.cost_per_unit_idr


class AppendOnlyModel(models.Model):
    """Ledger rows may be inserted, never updated or deleted individually.

    Queryset-level cascades (e.g. an allowed HarvestBatch delete) bypass
    `Model.delete()` and are therefore still possible, by design.
    """

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError(f"{type(self).__name__} is append-only; rows cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError(f"{type(self).__name__} is append-only; rows cannot be deleted.")


class InputLedger(AppendOnlyModel):
    objects, all_farms = scoped("item__farm")
    class MovementType(models.TextChoices):
        PURCHASE = "PURCHASE", _l("Pembelian")
        USAGE = "USAGE", _l("Pemakaian")
        USAGE_REVERSAL = "USAGE_REVERSAL", _l("Pembatalan Pemakaian")

    item = models.ForeignKey(
        InputItem, on_delete=models.PROTECT, related_name="ledger", verbose_name=_l("saprodi")
    )
    movement_type = models.CharField(_l("jenis mutasi"), max_length=20, choices=MovementType.choices)
    qty = models.DecimalField(_l("jumlah (bertanda)"), **QTY)
    reference = models.CharField(_l("referensi"), max_length=100, blank=True)
    timestamp = models.DateTimeField(_l("waktu"), default=timezone.now)

    class Meta:
        ordering = ["timestamp", "id"]
        verbose_name = _l("buku besar saprodi")
        verbose_name_plural = _l("buku besar saprodi")
        constraints = [
            models.CheckConstraint(condition=~Q(qty=0), name="inputledger_qty_nonzero"),
        ]

    def __str__(self):
        return f"{self.item.name} {self.movement_type} {self.qty}"


class ActivityLog(models.Model):
    objects, all_farms = scoped("cycle__element__farm")
    class ActivityType(models.TextChoices):
        IRRIGATION = "IRRIGATION", _l("Irigasi")
        FERTILIZER = "FERTILIZER", _l("Pemupukan")
        PESTICIDE = "PESTICIDE", _l("Penyemprotan Pestisida")
        # Consumes a SEED input item → BIBIT usage expense (rule 11).
        SEEDING = "SEEDING", _l("Penanaman Benih")
        SCOUTING = "SCOUTING", _l("Pengamatan")
        # Any other field work (weeding, pruning, trellising ...); never uses an input item.
        OTHER = "OTHER", _l("Lainnya")

    class Finding(models.TextChoices):  # Structured scouting
        NORMAL = "NORMAL", _l("Normal")
        PEST = "PEST", _l("Hama")
        DISEASE = "DISEASE", _l("Penyakit")
        WEED = "WEED", _l("Gulma")
        NUTRIENT = "NUTRIENT", _l("Kekurangan hara")
        OTHER = "OTHER", _l("Lainnya")

    class Severity(models.TextChoices):
        LIGHT = "LIGHT", _l("Ringan")
        MEDIUM = "MEDIUM", _l("Sedang")
        SEVERE = "SEVERE", _l("Berat")

    cycle = models.ForeignKey(
        CropCycle, on_delete=models.PROTECT, related_name="activities", verbose_name=_l("siklus")
    )
    activity_type = models.CharField(_l("jenis kegiatan"), max_length=20, choices=ActivityType.choices)
    stage_at_activity = models.CharField(
        _l("tahap saat kegiatan"), max_length=20, choices=CropCycle.Stage.choices
    )
    input_item = models.ForeignKey(
        InputItem,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="activities",
        verbose_name=_l("saprodi"),
    )
    quantity = models.DecimalField(_l("jumlah"), default=0, **QTY)
    unit = models.CharField(_l("satuan"), max_length=4, choices=Unit.choices, blank=True)
    application_method = models.CharField(_l("metode aplikasi"), max_length=100, blank=True)
    duration_minutes = models.PositiveIntegerField(_l("durasi (menit)"), null=True, blank=True)  # IRRIGATION only
    photo = models.ImageField(_l("foto"), upload_to="scouting/%Y/%m/", blank=True)  # SCOUTING only
    notes = models.TextField(_l("catatan"), blank=True)
    task_name = models.CharField(_l("pekerjaan"), max_length=80, blank=True)  # OTHER only
    finding = models.CharField(_l("temuan"), max_length=10, choices=Finding.choices, blank=True)  # SCOUTING
    severity = models.CharField(_l("tingkat"), max_length=10, choices=Severity.choices, blank=True)  # SCOUTING
    worker_count = models.PositiveIntegerField(_l("jumlah pekerja"), null=True, blank=True)  # OTHER only
    # Logged_at = when the work was done (up to 3 days back); created_at = when it was recorded.
    logged_at = models.DateTimeField(_l("waktu"), default=timezone.now)
    created_at = models.DateTimeField(_l("dicatat pada"), default=timezone.now, editable=False)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_l("dicatat oleh"),
    )

    @property
    def is_backdated(self) -> bool:
        return self.created_at - self.logged_at > timedelta(minutes=10)

    class Meta:
        ordering = ["-logged_at", "-id"]
        verbose_name = _l("log kegiatan")
        verbose_name_plural = _l("log kegiatan")
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gte=0), name="activitylog_quantity_nonnegative"
            ),
        ]

    def __str__(self):
        return f"{self.get_activity_type_display()} · {self.cycle} ({self.logged_at:%Y-%m-%d})"


class PreHarvestChecklistItem(FarmOwned):
    """Admin-editable pre-harvest checklist line."""

    text = models.CharField(_l("butir"), max_length=200)
    order = models.PositiveIntegerField(_l("urutan"), default=0)
    is_active = models.BooleanField(_l("aktif"), default=True)

    class Meta:
        ordering = ["order", "id"]
        verbose_name = _l("butir cek pra-panen")
        verbose_name_plural = _l("butir cek pra-panen")

    def __str__(self):
        from farm.bootstrap import builtin_label

        return builtin_label(self.text)


class PreHarvestCheck(models.Model):
    """One checklist pass; several per cycle allowed, the latest counts (rule 14)."""
    objects, all_farms = scoped("cycle__element__farm")

    cycle = models.ForeignKey(CropCycle, on_delete=models.PROTECT, related_name="preharvest_checks",
                              verbose_name=_l("siklus"))
    checked_items = models.ManyToManyField(PreHarvestChecklistItem, blank=True, related_name="+",
                                           verbose_name=_l("butir tercentang"))
    # Every active line is answered; checked_items = "Ya", failed_items = "Tidak".
    failed_items = models.ManyToManyField(PreHarvestChecklistItem, blank=True, related_name="+",
                                          verbose_name=_l("butir dijawab tidak"))
    completed_pct = models.DecimalField(_l("persen selesai"), max_digits=5, decimal_places=2, default=0)
    notes = models.TextField(_l("catatan"), blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="+", verbose_name=_l("dicatat oleh"))
    recorded_at = models.DateTimeField(_l("waktu"), default=timezone.now)

    class Meta:
        ordering = ["-recorded_at", "-id"]
        verbose_name = _l("cek pra-panen")
        verbose_name_plural = _l("cek pra-panen")
        constraints = [
            models.CheckConstraint(condition=Q(completed_pct__gte=0, completed_pct__lte=100),
                                   name="preharvestcheck_pct_range"),
        ]

    def __str__(self):
        return _("Cek pra-panen %(cycle)s %(pct)s%%") % {"cycle": self.cycle, "pct": self.completed_pct}


class ExpenseCategory(FarmOwned):
    code = models.CharField(_l("kode"), max_length=30)
    name = models.CharField(_l("nama"), max_length=100)

    class Meta:
        ordering = ["code"]
        constraints = [models.UniqueConstraint(fields=["farm", "code"], name="category_unique_farm_code")]
        verbose_name = _l("kategori biaya")
        verbose_name_plural = _l("kategori biaya")

    def __str__(self):
        from farm.bootstrap import builtin_label

        return builtin_label(self.name)


class Expense(FarmOwned):
    class Scope(models.TextChoices):
        ELEMENT = "ELEMENT", _l("Lingkungan")
        GENERAL = "GENERAL", _l("Umum")

    class Status(models.TextChoices):
        PENDING = "PENDING", _l("Menunggu")
        APPROVED = "APPROVED", _l("Disetujui")
        REJECTED = "REJECTED", _l("Ditolak")

    class Source(models.TextChoices):
        MANUAL = "MANUAL", _l("Manual")
        INPUT_USAGE = "INPUT_USAGE", _l("Pemakaian Saprodi")

    category = models.ForeignKey(
        ExpenseCategory, on_delete=models.PROTECT, related_name="expenses", verbose_name=_l("kategori")
    )
    scope = models.CharField(_l("cakupan"), max_length=10, choices=Scope.choices)
    element = models.ForeignKey(
        FarmElement,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="expenses",
        verbose_name=_l("lingkungan"),
    )
    cycle = models.ForeignKey(
        CropCycle,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="expenses",
        verbose_name=_l("siklus"),
    )
    amount_idr = models.DecimalField(_l("jumlah (Rp)"), **MONEY)
    vendor = models.ForeignKey(Supplier, on_delete=models.PROTECT, null=True, blank=True,
                               related_name="expenses", verbose_name=_l("vendor"))
    narration = models.CharField(_l("keterangan"), max_length=255, blank=True)
    date_incurred = models.DateField(_l("tanggal biaya"), default=timezone.localdate)
    payment_method = models.CharField(
        _l("metode pembayaran"), max_length=10, choices=PaymentMethod.choices, default=PaymentMethod.CASH
    )
    receipt = models.FileField(_l("bukti"), upload_to="receipts/%Y/%m/", blank=True)
    # A shared lingkungan cost split by area at approval; the parts point to the original.
    split_from = models.ForeignKey("self", on_delete=models.CASCADE, null=True, blank=True, related_name="split_parts",
                                   verbose_name=_l("bagian dari"))
    status = models.CharField(_l("status"), max_length=10, choices=Status.choices, default=Status.PENDING)
    source = models.CharField(_l("sumber"), max_length=15, choices=Source.choices, default=Source.MANUAL)
    source_activity = models.ForeignKey(
        ActivityLog,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="usage_expenses",
        verbose_name=_l("kegiatan sumber"),
    )
    # SET_NULL: deleting an (allowed) batch un-absorbs its expenses (rule 10).
    absorbed_by = models.ForeignKey(
        "HarvestBatch",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="absorbed_expenses",
        verbose_name=_l("diserap oleh panen"),
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_l("disetujui oleh"),
    )
    approved_at = models.DateTimeField(_l("disetujui pada"), null=True, blank=True)
    created_at = models.DateTimeField(_l("dibuat pada"), default=timezone.now)

    class Meta:
        ordering = ["-date_incurred", "-id"]
        verbose_name = _l("biaya")
        verbose_name_plural = _l("biaya")
        constraints = [
            models.CheckConstraint(condition=Q(amount_idr__gt=0), name="expense_amount_positive"),
            # ELEMENT expenses name an element; GENERAL expenses are farm-wide overhead.
            models.CheckConstraint(
                condition=(
                    Q(scope="ELEMENT", element__isnull=False)
                    | Q(scope="GENERAL", element__isnull=True, cycle__isnull=True)
                ),
                name="expense_scope_consistent",
            ),
            # Only APPROVED expenses can be absorbed into a harvest batch.
            models.CheckConstraint(
                condition=Q(absorbed_by__isnull=True) | Q(status="APPROVED"),
                name="expense_absorbed_only_if_approved",
            ),
            models.CheckConstraint(
                condition=Q(source="MANUAL", source_activity__isnull=True)
                | Q(source="INPUT_USAGE", source_activity__isnull=False),
                name="expense_source_consistent",
            ),
        ]
        indexes = [models.Index(fields=["cycle", "status", "absorbed_by"])]

    def __str__(self):
        from farm.templatetags.gotani import rupiah

        return f"{self.category.code} {rupiah(self.amount_idr)} ({self.get_status_display()})"


class HarvestBatch(models.Model):
    objects, all_farms = scoped("cycle__element__farm")
    cycle = models.ForeignKey(
        CropCycle, on_delete=models.PROTECT, related_name="harvests", verbose_name=_l("siklus")
    )
    high_quality_kg = models.DecimalField(_l("grade HIGH (kg)"), **QTY)
    low_quality_kg = models.DecimalField(_l("grade LOW (kg)"), default=0, **QTY)
    harvest_loss_kg = models.DecimalField(_l("susut panen (kg)"), default=0, **QTY)
    number_of_bags = models.PositiveIntegerField(_l("jumlah karung"), null=True, blank=True)
    weight_per_bag_kg = models.DecimalField(_l("berat per karung (kg)"), null=True, blank=True, **QTY)
    absorbed_cost_idr = models.DecimalField(_l("biaya terserap"), default=0, **MONEY)
    unit_cogs_high_idr = models.DecimalField(_l("HPP/kg HIGH"), default=0, **MONEY)
    unit_cogs_low_idr = models.DecimalField(_l("HPP/kg LOW"), default=0, **MONEY)
    harvested_at = models.DateTimeField(_l("dipanen pada"), default=timezone.now)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_l("dicatat oleh"),
    )

    class Meta:
        ordering = ["-harvested_at", "-id"]
        verbose_name = _l("batch panen")
        verbose_name_plural = _l("batch panen")
        constraints = [
            # Rule 2's strict `high > 0` is a service validation; the DB only forbids negatives
            # so that the zero-yield path (rule 5) stays representable.
            models.CheckConstraint(
                condition=Q(high_quality_kg__gte=0, low_quality_kg__gte=0, harvest_loss_kg__gte=0),
                name="harvestbatch_kg_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(absorbed_cost_idr__gte=0, unit_cogs_high_idr__gte=0, unit_cogs_low_idr__gte=0),
                name="harvestbatch_cost_nonnegative",
            ),
        ]

    def __str__(self):
        return _("Panen #%(pk)s · %(cycle)s (%(date)s)") % {"pk": self.pk, "cycle": self.cycle, "date": f"{self.harvested_at:%Y-%m-%d}"}

    @property
    def sellable_kg(self):
        return self.high_quality_kg + self.low_quality_kg


# --- Percobaan: research trials -------------------------------------------------------------


class ObservationVariable(FarmOwned):
    """A measured trait in the farm's library (numbers only)."""

    class Kind(models.TextChoices):
        MEASURE = "MEASURE", _l("Ukur")
        COUNT = "COUNT", _l("Hitung")
        SCORE = "SCORE", _l("Skor")

    name = models.CharField(_l("nama"), max_length=60)
    unit = models.CharField(_l("satuan"), max_length=20, blank=True)
    kind = models.CharField(_l("jenis"), max_length=8, choices=Kind.choices, default=Kind.MEASURE)
    is_active = models.BooleanField(_l("aktif"), default=True)

    class Meta:
        ordering = ["name"]
        verbose_name = _l("variabel pengukuran")
        verbose_name_plural = _l("variabel pengukuran")
        constraints = [models.UniqueConstraint(fields=["farm", "name"], name="obsvar_unique_farm_name")]

    def __str__(self):
        return f"{self.name} ({self.unit})" if self.unit else self.name


class Trial(models.Model):
    """One trial inside a crop cycle: 1 or 2 factors, RAK (replicates as blocks) or RAL."""

    objects, all_farms = scoped("cycle__element__farm")

    class Design(models.TextChoices):
        RAK = "RAK", _l("RAK (acak kelompok)")
        RAL = "RAL", _l("RAL (acak lengkap)")

    cycle = models.OneToOneField(CropCycle, on_delete=models.CASCADE, related_name="trial", verbose_name=_l("siklus"))
    title = models.CharField(_l("judul"), max_length=120)
    design = models.CharField(_l("rancangan"), max_length=3, choices=Design.choices, default=Design.RAK)
    replicates = models.PositiveSmallIntegerField(_l("ulangan"), validators=[MinValueValidator(1), MaxValueValidator(10)])
    samples_per_plot = models.PositiveSmallIntegerField(_l("tanaman contoh per petak"),
                                                        validators=[MinValueValidator(1), MaxValueValidator(20)])
    variables = models.ManyToManyField(ObservationVariable, related_name="+", verbose_name=_l("variabel"))
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = _l("percobaan")
        verbose_name_plural = _l("percobaan")

    def __str__(self):
        return self.title


class TrialFactor(models.Model):
    objects, all_farms = scoped("trial__cycle__element__farm")
    trial = models.ForeignKey(Trial, on_delete=models.CASCADE, related_name="factors")
    order = models.PositiveSmallIntegerField(default=1)
    name = models.CharField(_l("faktor"), max_length=60)
    code = models.CharField(_l("kode"), max_length=3)

    class Meta:
        ordering = ["order"]


class TrialLevel(models.Model):
    objects, all_farms = scoped("factor__trial__cycle__element__farm")
    factor = models.ForeignKey(TrialFactor, on_delete=models.CASCADE, related_name="levels")
    order = models.PositiveSmallIntegerField(default=1)
    label = models.CharField(_l("taraf"), max_length=60)
    variety = models.ForeignKey(Variety, on_delete=models.PROTECT, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["order"]

    @property
    def code(self):
        return f"{self.factor.code}{self.order}"


class TrialTreatment(models.Model):
    objects, all_farms = scoped("trial__cycle__element__farm")
    trial = models.ForeignKey(Trial, on_delete=models.CASCADE, related_name="treatments")
    order = models.PositiveSmallIntegerField(default=1)
    level_a = models.ForeignKey(TrialLevel, on_delete=models.CASCADE, related_name="+")
    level_b = models.ForeignKey(TrialLevel, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    code = models.CharField(_l("kode"), max_length=12)
    label = models.CharField(_l("perlakuan"), max_length=130)

    class Meta:
        ordering = ["order"]

    def __str__(self):
        return f"{self.code} · {self.label}"


class TrialPlot(models.Model):
    objects, all_farms = scoped("treatment__trial__cycle__element__farm")
    treatment = models.ForeignKey(TrialTreatment, on_delete=models.CASCADE, related_name="plots")
    replicate = models.PositiveSmallIntegerField(_l("ulangan"))
    code = models.CharField(_l("kode petak"), max_length=16)

    class Meta:
        ordering = ["treatment__order", "replicate"]

    def __str__(self):
        return self.code


class ObservationRound(models.Model):
    objects, all_farms = scoped("trial__cycle__element__farm")
    trial = models.ForeignKey(Trial, on_delete=models.CASCADE, related_name="rounds")
    observed_on = models.DateField(_l("tanggal pengukuran"))
    variables = models.ManyToManyField(ObservationVariable, related_name="+")
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["observed_on", "id"]

    @property
    def hst(self):
        return (self.observed_on - self.trial.cycle.planting_start_date).days

    @property
    def mst(self):
        return max(0, self.hst) // 7


class Observation(models.Model):
    objects, all_farms = scoped("round__trial__cycle__element__farm")
    round = models.ForeignKey(ObservationRound, on_delete=models.CASCADE, related_name="observations")
    plot = models.ForeignKey(TrialPlot, on_delete=models.CASCADE, related_name="observations")
    sample = models.PositiveSmallIntegerField(_l("tanaman contoh"))
    variable = models.ForeignKey(ObservationVariable, on_delete=models.PROTECT, related_name="+")
    value = models.DecimalField(_l("nilai"), max_digits=12, decimal_places=3)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["round", "plot", "sample", "variable"], name="observation_unique_cell")]


class PlotPhoto(models.Model):
    objects, all_farms = scoped("round__trial__cycle__element__farm")
    round = models.ForeignKey(ObservationRound, on_delete=models.CASCADE, related_name="photos")
    plot = models.ForeignKey(TrialPlot, on_delete=models.CASCADE, related_name="photos")
    image = models.ImageField(_l("foto"), upload_to="trials/%Y/%m/")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
