"""Wholesale / B2B invoicing. Money math lives in `invoicing/services.py`."""

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q, Sum
from django.utils import timezone
from core.tenancy import FarmOwned, scoped

from farm.models import MONEY, QTY, PaymentMethod, VoidReason
from farm.templatetags.gotani import rupiah
from inventory.models import Product, StockLot

ZERO = Decimal("0.00")


class Buyer(FarmOwned):
    """Plain customer directory — no marketplace, no verification."""

    name = models.CharField(_l("nama"), max_length=120)
    company = models.CharField(_l("perusahaan"), max_length=120, blank=True)
    phone = models.CharField(_l("telepon"), max_length=40, blank=True)
    email = models.EmailField(_l("email"), blank=True)
    address = models.TextField(_l("alamat"), blank=True)
    shipping_address = models.TextField(_l("alamat kirim"), blank=True,
                                        help_text=_l("Kosongkan bila barang dikirim ke alamat di atas."))
    payment_terms_days = models.PositiveIntegerField(_l("termin (hari)"), default=0, help_text=_l("0 = jatuh tempo saat diterima"))
    notes = models.TextField(_l("catatan"), blank=True)
    is_active = models.BooleanField(_l("aktif"), default=True)
    document_language = models.CharField(_l("bahasa dokumen"), max_length=5, default="id", choices=settings.LANGUAGES,
                                         help_text=_l("Bahasa invoice yang dicetak untuk pembeli ini."))
    # Only buyers that collect PPh 22 when they pay get the "Potongan PPh 22" payment method.
    withholds_tax = models.BooleanField(
        _l("memungut PPh 22"), default=False,
        help_text=_l("Centang untuk pembeli yang memungut PPh 22 saat membayar (instansi pemerintah, BUMN tertentu, "
                     "industri atau eksportir pembeli hasil panen) dan memberi bukti pungut."))
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["name"]
        verbose_name = _l("pembeli")
        verbose_name_plural = _l("pembeli")

    def __str__(self):
        return f"{self.name} ({self.company})" if self.company else self.name


class PaymentAccount(FarmOwned):
    """A bank or e-wallet account printed under "Pembayaran ke". Display text only, no bank connection."""

    label = models.CharField(_l("label"), max_length=60, help_text=_l("Misalnya: Rekening utama"))
    provider = models.CharField(_l("bank / penyedia"), max_length=60)
    account_number = models.CharField(_l("nomor rekening"), max_length=40, blank=True)
    holder = models.CharField(_l("atas nama"), max_length=120, blank=True)
    qris = models.ImageField(_l("gambar QRIS (opsional)"), upload_to="qris/", blank=True)
    is_active = models.BooleanField(_l("aktif"), default=True)

    class Meta:
        ordering = ["label", "id"]
        verbose_name = _l("rekening pembayaran")
        verbose_name_plural = _l("rekening pembayaran")

    def __str__(self):
        return f"{self.label} · {self.provider}"

    def as_snapshot(self) -> dict:
        return {"label": self.label, "provider": self.provider, "account_number": self.account_number,
                "holder": self.holder, "qris": self.qris.name if self.qris else ""}


class Invoice(FarmOwned):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", _l("Draf")
        ISSUED = "ISSUED", _l("Terbit")
        VOID = "VOID", _l("Batal")

    class DiscountType(models.TextChoices):
        NONE = "NONE", _l("Tanpa diskon")
        PERCENT = "PERCENT", _l("Persen")
        AMOUNT = "AMOUNT", _l("Nominal")

    class PaymentStatus(models.TextChoices):  # derived, never stored
        UNPAID = "UNPAID", _l("Belum dibayar")
        PARTIALLY_PAID = "PARTIALLY_PAID", _l("Dibayar sebagian")
        PAID = "PAID", _l("Lunas")
        OVERDUE = "OVERDUE", _l("Jatuh tempo")

    number = models.CharField(_l("nomor"), max_length=30, unique=True, null=True, blank=True)
    buyer = models.ForeignKey(Buyer, on_delete=models.PROTECT, related_name="invoices", verbose_name=_l("pembeli"))
    status = models.CharField(_l("status"), max_length=10, choices=Status.choices, default=Status.DRAFT)
    issue_date = models.DateField(_l("tanggal terbit"), null=True, blank=True)
    due_date = models.DateField(_l("jatuh tempo"), null=True, blank=True)
    discount_type = models.CharField(_l("jenis diskon"), max_length=10, choices=DiscountType.choices, default=DiscountType.NONE)
    discount_value = models.DecimalField(_l("nilai diskon"), default=0, **MONEY)
    shipping_idr = models.DecimalField(_l("ongkos kirim"), default=0, **MONEY)
    subtotal_idr = models.DecimalField(_l("subtotal"), default=0, **MONEY)
    discount_idr = models.DecimalField(_l("diskon"), default=0, **MONEY)
    total_idr = models.DecimalField(_l("total"), default=0, **MONEY)
    total_cogs_idr = models.DecimalField(_l("total HPP"), default=0, **MONEY)
    notes = models.TextField(_l("catatan"), blank=True)
    # An optional per-invoice delivery address; both addresses are snapshotted at issue so later buyer
    # edits never change an issued invoice.
    ship_to_other = models.BooleanField(_l("kirim ke alamat lain"), default=False)
    shipping_address = models.TextField(_l("alamat kirim"), blank=True)
    billing_address_snapshot = models.TextField(blank=True)
    shipping_address_snapshot = models.TextField(blank=True)
    # Accounts ticked on the draft; frozen as text at issue.
    payment_accounts = models.ManyToManyField(PaymentAccount, blank=True, related_name="+",
                                              verbose_name=_l("pembayaran ke"))
    payment_accounts_snapshot = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    issued_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(_l("alasan batal"), max_length=20, choices=VoidReason.choices, blank=True)
    void_note = models.TextField(_l("catatan batal"), blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = _l("invoice")
        verbose_name_plural = _l("invoice")
        constraints = [
            models.CheckConstraint(condition=Q(shipping_idr__gte=0), name="invoice_shipping_nonneg"),
            models.CheckConstraint(condition=Q(discount_value__gte=0), name="invoice_discount_nonneg"),
            models.CheckConstraint(
                condition=Q(status="DRAFT") | (Q(number__isnull=False) & Q(issue_date__isnull=False)),
                name="invoice_issued_has_number",
            ),
        ]

    def __str__(self):
        return self.number or _("Draf #%(pk)s") % {"pk": self.pk}

    @property
    def paid_idr(self) -> Decimal:
        return self.allocations.aggregate(s=Sum("amount_idr"))["s"] or ZERO

    # (UU 10/2020 Pasal 3 ayat 2 huruf g): Rp10.000 duty applies to a document stating receipt of money or
    # payment of a debt above Rp5.000.000. A bill (tagihan) is not such a document; the printed invoice becomes
    # one only when it states an amount paid ("Dibayar") above the threshold.
    def live_ship_to(self) -> str:
        if self.ship_to_other and self.shipping_address.strip():
            return self.shipping_address.strip()
        return (self.buyer.shipping_address or self.buyer.address or "").strip()

    @property
    def bill_to_address(self) -> str:
        """The snapshot once issued; the buyer's current address while a draft."""
        if self.status != self.Status.DRAFT:
            return self.billing_address_snapshot
        return (self.buyer.address or "").strip()

    @property
    def ship_to_address(self) -> str:
        return self.shipping_address_snapshot if self.status != self.Status.DRAFT else self.live_ship_to()

    @property
    def pay_to(self) -> list:
        """What the print shows under "Pembayaran ke" (snapshot once issued)."""
        if self.status != self.Status.DRAFT:
            rows = list(self.payment_accounts_snapshot or [])
        else:
            rows = [a.as_snapshot() for a in self.payment_accounts.all()]
        from django.core.files.storage import default_storage

        for r in rows:
            r["qris_url"] = default_storage.url(r["qris"]) if r.get("qris") else ""
        return rows

    @property
    def ships_elsewhere(self) -> bool:
        """Print a separate "Dikirim ke" block only when it differs from the billing address."""
        return bool(self.ship_to_address) and self.ship_to_address != self.bill_to_address

    METERAI_THRESHOLD = Decimal("5000000")

    @property
    def needs_meterai(self) -> bool:
        return self.status == self.Status.ISSUED and self.paid_idr > self.METERAI_THRESHOLD

    @property
    def outstanding_idr(self) -> Decimal:
        if self.status != self.Status.ISSUED:
            return ZERO
        return self.total_idr - self.paid_idr

    def payment_status(self, today=None):
        """Rule 28. None for DRAFT/VOID."""
        if self.status != self.Status.ISSUED:
            return None
        paid = self.paid_idr
        if paid >= self.total_idr:
            return self.PaymentStatus.PAID
        today = today or timezone.localdate()
        if self.due_date and self.due_date < today:
            return self.PaymentStatus.OVERDUE
        return self.PaymentStatus.PARTIALLY_PAID if paid > 0 else self.PaymentStatus.UNPAID


class InvoiceLine(models.Model):
    objects, all_farms = scoped("invoice__farm")
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="+", verbose_name=_l("produk"))
    qty_kg = models.DecimalField(_l("kg"), **QTY)
    unit_price_idr = models.DecimalField(_l("harga per kg"), **MONEY)  # overridable
    line_subtotal_idr = models.DecimalField(_l("subtotal"), default=0, **MONEY)
    discount_share_idr = models.DecimalField(_l("bagian diskon"), default=0, **MONEY)
    net_revenue_idr = models.DecimalField(_l("pendapatan bersih"), default=0, **MONEY)
    unit_cogs_idr = models.DecimalField(_l("HPP per kg"), default=0, **MONEY)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(condition=Q(qty_kg__gt=0), name="invoiceline_qty_positive"),
            models.CheckConstraint(condition=Q(unit_price_idr__gt=0), name="invoiceline_price_positive"),
        ]

    def __str__(self):
        return f"{self.product} {self.qty_kg} kg"


class InvoiceLineLotAllocation(models.Model):
    objects, all_farms = scoped("line__invoice__farm")
    line = models.ForeignKey(InvoiceLine, on_delete=models.CASCADE, related_name="allocations")
    lot = models.ForeignKey(StockLot, on_delete=models.PROTECT, related_name="invoice_allocations")
    qty_kg = models.DecimalField(_l("kg"), **QTY)
    unit_cogs_idr = models.DecimalField(_l("HPP per kg"), **MONEY)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(qty_kg__gt=0), name="invoicealloc_qty_positive")]


class InvoicePaymentMethod(models.TextChoices):
    """Invoice settlement methods: the POS methods plus PPh withheld by the buyer — not money received."""

    CASH = "CASH", _l("Tunai")
    QRIS = "QRIS", _l("QRIS")
    TRANSFER = "TRANSFER", _l("Transfer")
    PPH_WITHHELD = "PPH_WITHHELD", _l("Potongan PPh 22")


class InvoicePayment(FarmOwned):
    """Money received, recorded by hand — no gateway. Never deleted: voided with a reason."""

    buyer = models.ForeignKey(Buyer, on_delete=models.PROTECT, related_name="payments", verbose_name=_l("pembeli"))
    amount_idr = models.DecimalField(_l("jumlah"), **MONEY)
    method = models.CharField(_l("metode"), max_length=20, choices=InvoicePaymentMethod.choices)
    withholding_slip_no = models.CharField(_l("nomor bukti potong"), max_length=60, blank=True)
    voided_at = models.DateTimeField(_l("dibatalkan pada"), null=True, blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
                                  related_name="+", verbose_name=_l("dibatalkan oleh"))
    void_reason = models.TextField(_l("alasan batal"), blank=True)
    paid_on = models.DateField(_l("tanggal bayar"))
    reference = models.CharField(_l("referensi"), max_length=120, blank=True)
    proof = models.FileField(_l("bukti"), upload_to="payments/%Y/%m/", blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-paid_on", "-id"]
        verbose_name = _l("pembayaran")
        verbose_name_plural = _l("pembayaran")
        constraints = [models.CheckConstraint(condition=Q(amount_idr__gt=0), name="payment_amount_positive")]

    def __str__(self):
        return _("Bayar %(buyer)s %(amount)s") % {"buyer": self.buyer, "amount": rupiah(self.amount_idr)}

    @property
    def allocated_idr(self) -> Decimal:
        return self.allocations.aggregate(s=Sum("amount_idr"))["s"] or ZERO

    @property
    def unallocated_idr(self) -> Decimal:
        return ZERO if self.voided_at else self.amount_idr - self.allocated_idr


class PaymentAllocation(models.Model):
    objects, all_farms = scoped("payment__farm")
    payment = models.ForeignKey(InvoicePayment, on_delete=models.CASCADE, related_name="allocations")
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="allocations")
    amount_idr = models.DecimalField(_l("jumlah"), **MONEY)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(amount_idr__gt=0), name="allocation_amount_positive")]
