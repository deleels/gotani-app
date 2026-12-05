"""Step 6b: PPh 22 wording, erasing contact data, scale tera reminders, pesticide masa henti."""

from datetime import date, timedelta
from decimal import Decimal as D

from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from core import services as core_services
from core.models import AuditLog, ScaleCertificate
from core.notifications import build_notifications
from farm import services as farm
from farm.access import UserRoles
from farm.models import ActivityLog, InputItem
from invoicing import services as inv
from invoicing.models import InvoicePaymentMethod
from pos.tests import PosFixtures


class LegalFixTests(PosFixtures):
    def test_pph22_label(self):
        self.assertEqual(str(InvoicePaymentMethod.PPH_WITHHELD.label), "Potongan PPh 22")

    def test_erase_buyer_contact_owner_only(self):
        buyer = inv.create_buyer(self.manager, name="Resto", phone="0812", email="a@b.id", address="Jl. A")
        with self.assertRaises(PermissionDenied):
            inv.erase_buyer_contact(self.manager, buyer)
        inv.erase_buyer_contact(self.owner, buyer)
        buyer.refresh_from_db()
        self.assertEqual((buyer.name, buyer.phone, buyer.email, buyer.address), ("Resto", "", "", ""))
        self.assertEqual(AuditLog.objects.get(action="CONTACT_ERASED").before, {"fields": ["phone", "email", "address"]})
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(reverse("invoicing:buyer_detail", args=[buyer.pk])), "Hapus data kontak")

    def test_erase_staff_contact_needs_inactive(self):
        self.worker.email = "w@kebun.id"
        self.worker.save()
        with self.assertRaises(ValidationError):
            core_services.erase_staff_contact(self.owner, self.worker)
        core_services.set_staff_active(self.owner, self.worker, False)
        core_services.erase_staff_contact(self.owner, self.worker)
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.email, "")

    def test_scale_reminder_and_expiry(self):
        today = date(2026, 11, 22)
        core_services.add_scale_certificate(self.owner, name="Timbangan kasir", tera_date=date(2025, 12, 10),
                                            valid_until=date(2026, 12, 10))
        core_services.add_scale_certificate(self.owner, name="Timbangan gudang", tera_date=date(2025, 1, 1),
                                            valid_until=date(2026, 1, 1))
        core_services.add_scale_certificate(self.owner, name="Timbangan baru", tera_date=date(2026, 11, 1),
                                            valid_until=date(2027, 11, 1))
        with self.assertRaises(ValidationError):
            core_services.add_scale_certificate(self.owner, name="X", tera_date=today, valid_until=today - timedelta(days=1))
        titles = [n["title"] for n in build_notifications(UserRoles(self.owner), today) if n["kind"] == "scale_tera"]
        self.assertEqual(sorted(titles), ["Tera timbangan kedaluwarsa: Timbangan gudang",
                                          "Tera timbangan segera habis: Timbangan kasir"])
        self.assertFalse([n for n in build_notifications(UserRoles(self.worker), today) if n["kind"] == "scale_tera"])

    def test_masa_henti_warning_on_harvest_review(self):
        item = InputItem.objects.create(name="Profenofos", item_type="PESTICIDE", unit="ML", phi_days=7)
        ActivityLog.objects.create(cycle=self.cycle, activity_type="PESTICIDE", stage_at_activity=self.cycle.stage,
                                   input_item=item, quantity=D("50"), unit="ML",
                                   logged_at=timezone.now() - timedelta(days=3))
        warnings = farm.preview_harvest(self.cycle, 10)["warnings"]
        self.assertTrue(any("Profenofos" in w and "7 hari" in w for w in warnings))
        farm.set_input_phi(item, 2)
        self.assertFalse(any("Profenofos" in w for w in farm.preview_harvest(self.cycle, 10)["warnings"]))
        npk = InputItem.objects.create(name="NPK", item_type="FERTILIZER", unit="KG")
        with self.assertRaises(ValidationError):
            farm.set_input_phi(npk, 5)
