from decimal import Decimal as D

from django.contrib.auth.models import Group, User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from farm import services
from farm.bootstrap import ROLE_MANAGER, ROLE_WORKER
from farm.models import ExpenseCategory, InputItem, Supplier


class SupplierTests(TestCase):
    """One supplier list shared by input purchases and expense vendors."""

    @classmethod
    def setUpTestData(cls):
        cls.manager = User.objects.create_user("mgr", password="x")
        cls.manager.groups.add(Group.objects.get_or_create(name=ROLE_MANAGER)[0])
        cls.worker = User.objects.create_user("wrk", password="x")
        cls.worker.groups.add(Group.objects.get_or_create(name=ROLE_WORKER)[0])
        cls.npk = InputItem.objects.create(name="NPK", item_type="FERTILIZER", unit="KG")
        cls.cat = ExpenseCategory.objects.get_or_create(code="LAINNYA", defaults={"name": "Lainnya"})[0]

    def test_typed_name_reuses_or_creates(self):
        p1 = services.record_input_purchase(self.npk, 10, 5000, supplier="Toko Tani")
        p2 = services.record_input_purchase(self.npk, 5, 5000, supplier="  toko tani ")
        e = services.create_expense(self.cat, "GENERAL", D("1000"), vendor="TOKO TANI")
        self.assertEqual(Supplier.objects.count(), 1)
        self.assertEqual({p1.supplier_id, p2.supplier_id, e.vendor_id}, {Supplier.objects.get().pk})
        self.assertIsNone(services.record_input_purchase(self.npk, 1, 5000, supplier="").supplier)

    def test_rename_is_unique_and_logged(self):
        a = services.save_supplier(None, name="CV Agro")
        services.save_supplier(None, name="Toko B")
        with self.assertRaises(ValidationError):
            services.save_supplier(a, name="toko b")
        services.save_supplier(a, name="CV Agro Sentosa", phone="0812", user=self.manager)
        a.refresh_from_db()
        self.assertEqual((a.name, a.phone), ("CV Agro Sentosa", "0812"))
        from core.models import AuditLog
        self.assertTrue(AuditLog.objects.filter(action="SUPPLIER_EDIT").exists())

    def test_page_add_deactivate_and_suggestions(self):
        self.client.force_login(self.manager)
        url = reverse("farm:suppliers")
        self.client.post(url, {"name": "Toko Baru", "phone": "", "notes": ""})
        s = Supplier.objects.get(name="Toko Baru")
        self.assertContains(self.client.get(reverse("farm:inputs")), '<option value="Toko Baru">')
        self.client.post(reverse("farm:supplier_toggle", args=[s.pk]))
        s.refresh_from_db()
        self.assertFalse(s.is_active)
        self.assertNotContains(self.client.get(reverse("farm:inputs")), '<option value="Toko Baru">')
        self.client.force_login(self.worker)
        self.assertEqual(self.client.get(url).status_code, 403)
