"""Farms, memberships, per-user settings and the audit log."""

from django.utils.translation import gettext_lazy as _l
from django.conf import settings
from django.db import models
from django.utils import timezone

from .tenancy import FarmOwned


class Farm(models.Model):
    """One farm. The active farm comes from the session; `core.services.get_farm_profile` returns it."""

    class Kind(models.TextChoices):
        COMMERCIAL = "COMMERCIAL", _l("Komersial")
        RESEARCH = "RESEARCH", _l("Riset")

    name = models.CharField(_l("nama kebun"), max_length=120, default="GoTani Farm")
    address = models.CharField(_l("alamat"), max_length=255, blank=True)
    phone = models.CharField(_l("telepon"), max_length=40, blank=True)
    latitude = models.DecimalField(_l("lintang"), max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(_l("bujur"), max_digits=9, decimal_places=6, null=True, blank=True)
    logo = models.ImageField(_l("logo"), upload_to="farm/", blank=True)
    # Short code in order and invoice numbers (KBT-20261122-0001); fixed after creation.
    code = models.CharField(_l("kode"), max_length=6, unique=True)
    kind = models.CharField(_l("jenis kebun"), max_length=12, choices=Kind.choices, default=Kind.COMMERCIAL)
    is_active = models.BooleanField(_l("aktif"), default=True)
    # The farm's own Agromonitoring key (Pengaturan → Satelit); blank = AGRO_API_KEY from .env. Never sent to the browser.
    agro_api_key = models.CharField(_l("kunci Agromonitoring"), max_length=64, blank=True)
    created_at = models.DateTimeField(_l("dibuat pada"), default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    objects = models.Manager()
    all_farms = models.Manager()

    class Meta:
        ordering = ["name"]
        verbose_name = _l("kebun")
        verbose_name_plural = _l("kebun")

    def __str__(self):
        return self.name

    @property
    def has_location(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    @property
    def is_research(self) -> bool:
        """A Riset farm (no Kasir, Grosir, revenue or produce stock; trials only here)."""
        return self.kind == self.Kind.RESEARCH


FarmProfile = Farm  # the single-farm name, kept for older imports


class Membership(models.Model):
    """A user's role on one farm. Replaces the global role groups."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships",
                             verbose_name=_l("pengguna"))
    farm = models.ForeignKey(Farm, on_delete=models.CASCADE, related_name="memberships", verbose_name=_l("kebun"))
    role = models.CharField(_l("peran"), max_length=10)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["farm__name"]
        verbose_name = _l("keanggotaan")
        verbose_name_plural = _l("keanggotaan")
        constraints = [models.UniqueConstraint(fields=["user", "farm"], name="membership_unique_user_farm")]

    def __str__(self):
        return f"{self.user} @ {self.farm}: {self.role}"


class UserProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    must_change_password = models.BooleanField(default=False)
    notifications_seen_at = models.DateTimeField(null=True, blank=True)
    # UI language. Blank = the site default (LANGUAGE_CODE, Indonesian). New OWNER/MANAGER
    # accounts start in English, CASHIER/WORKER in Indonesian; everyone can switch in Profil.
    language = models.CharField(_l("bahasa"), max_length=5, blank=True, choices=settings.LANGUAGES)
    last_farm = models.ForeignKey(Farm, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        verbose_name = _l("profil pengguna")
        verbose_name_plural = _l("profil pengguna")

    def __str__(self):
        return f"Profil {self.user}"


class AuditLog(FarmOwned):
    """Append-only "Log aktivitas": who changed what, before → after, and why.

 Written only through `core.audit.log_event`; never updated or deleted (10-year trail)."""

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
                              related_name="audit_entries", verbose_name=_l("oleh"))
    action = models.CharField(_l("aksi"), max_length=40, db_index=True)
    target_type = models.CharField(_l("jenis objek"), max_length=40, db_index=True)
    target_id = models.PositiveIntegerField(_l("id objek"), null=True, blank=True)
    summary = models.CharField(_l("ringkasan"), max_length=255)
    before = models.JSONField(_l("sebelum"), null=True, blank=True)
    after = models.JSONField(_l("sesudah"), null=True, blank=True)
    reason = models.TextField(_l("alasan"), blank=True)
    created_at = models.DateTimeField(_l("waktu"), auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = _l("log aktivitas")
        verbose_name_plural = _l("log aktivitas")

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.action} {self.summary}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("AuditLog is append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("AuditLog is append-only.")


class ScaleCertificate(FarmOwned):
    """A trade scale's tera (verification) certificate; the bell reminds before it expires."""

    name = models.CharField(_l("timbangan"), max_length=80)
    tera_date = models.DateField(_l("tanggal tera"))
    valid_until = models.DateField(_l("berlaku sampai"))
    notes = models.CharField(_l("catatan"), max_length=200, blank=True)

    class Meta:
        ordering = ["valid_until", "name"]
        verbose_name = _l("sertifikat tera timbangan")
        verbose_name_plural = _l("sertifikat tera timbangan")

    def __str__(self):
        return self.name
