"""Two farms in one installation; rows, choices and roles stay on the active farm."""

from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.test import TestCase

from core.models import Farm, Membership
from core.tenancy import active_farm, current_farm_id
from farm.access import UserRoles
from farm.bootstrap import ROLE_OWNER, ROLE_WORKER, user_has_role
from farm.models import ExpenseCategory, FarmElement, Variety
from inventory.models import Product


class TwoFarmTests(TestCase):
    def setUp(self):
        self.a = Farm.all_farms.order_by("pk").first() or Farm.objects.create(name="A", code="GT")
        self.b = Farm.objects.create(name="Kebun B", code="KBB")
        self.user = get_user_model().objects.create_user("u", password="x")
        Membership.objects.create(user=self.user, farm=self.a, role=ROLE_OWNER)
        Membership.objects.create(user=self.user, farm=self.b, role=ROLE_WORKER)

    def test_rows_default_to_and_stay_in_the_active_farm(self):
        with active_farm(self.a):
            FarmElement.objects.create(name="GH-1", element_type="GREENHOUSE", area_m2=D("100"))
            melon = Variety.objects.create(name="Melon", crop="Melon")
            Product.objects.create(variety=melon, grade="HIGH")
        with active_farm(self.b):
            self.assertEqual(current_farm_id(), self.b.pk)
            self.assertFalse(FarmElement.objects.exists())
            self.assertFalse(Product.objects.exists())  # child scoped through its variety
            FarmElement.objects.create(name="GH-1", element_type="GREENHOUSE", area_m2=D("50"))  # same name, other farm
            Variety.objects.create(name="Melon", crop="Melon")
        with active_farm(self.a):
            self.assertEqual(FarmElement.objects.get().area_m2, D("100"))
            self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(FarmElement.all_farms.count(), 2)

    def test_roles_follow_the_active_farm(self):
        with active_farm(self.a):
            self.assertTrue(user_has_role(self.user, ROLE_OWNER))
            self.assertTrue(UserRoles(self.user).finance)
        with active_farm(self.b):
            self.assertFalse(user_has_role(self.user, ROLE_OWNER))
            self.assertTrue(UserRoles(self.user).farm)
            self.assertFalse(UserRoles(self.user).finance)

    def test_form_choices_resolve_the_farm_when_they_run(self):
        from farm.forms import StartCycleForm

        with active_farm(self.a):
            FarmElement.objects.create(name="Lahan A", element_type="OPEN_FIELD", area_m2=D("10"))
        # the field querysets are built at import, outside any farm; each form copy resolves the farm when it runs
        with active_farm(self.b):
            self.assertEqual(list(StartCycleForm().fields["element"].queryset), [])
        with active_farm(self.a):
            self.assertEqual([e.name for e in StartCycleForm().fields["element"].queryset], ["Lahan A"])

    def test_categories_per_farm(self):
        with active_farm(self.a):
            n_a = ExpenseCategory.objects.count()
        with active_farm(self.b):
            self.assertEqual(ExpenseCategory.objects.count(), 0)
            ExpenseCategory.objects.create(code="BIBIT", name="Bibit")  # same code, other farm
        with active_farm(self.a):
            self.assertEqual(ExpenseCategory.objects.count(), n_a)


class FarmRequestTests(TestCase):
    """Session farm, picker, switching and the stale-tab guard."""

    def setUp(self):
        from django.urls import reverse

        self.reverse = reverse
        self.a = Farm.all_farms.order_by("pk").first() or Farm.objects.create(name="A", code="GT")
        self.b = Farm.objects.create(name="Kebun B", code="KBB")
        self.user = get_user_model().objects.create_user("multi", password="x")
        Membership.objects.create(user=self.user, farm=self.a, role=ROLE_OWNER)
        Membership.objects.create(user=self.user, farm=self.b, role=ROLE_OWNER)
        self.client.force_login(self.user)

    def test_several_farms_must_pick_then_switch(self):
        resp = self.client.get(self.reverse("farm:cycles"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(self.reverse("core:farm_pick"), resp["Location"])
        page = self.client.get(self.reverse("core:farm_pick"))
        self.assertContains(page, "Kebun B")
        self.client.post(self.reverse("core:farm_pick"), {"farm": self.b.pk})
        with active_farm(self.b):
            FarmElement.objects.create(name="Blok B", element_type="OPEN_FIELD", area_m2=D("10"))
        self.assertContains(self.client.get(self.reverse("farm:cycles")), "Blok B")
        self.client.post(self.reverse("core:farm_pick"), {"farm": self.a.pk})
        self.assertNotContains(self.client.get(self.reverse("farm:cycles")), "Blok B")
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.last_farm_id, self.a.pk)

    def test_stale_tab_post_is_refused(self):
        self.client.post(self.reverse("core:farm_pick"), {"farm": self.a.pk})
        resp = self.client.post(self.reverse("farm:suppliers"), {"name": "Toko X", "_farm": str(self.b.pk)})
        self.assertEqual(resp.status_code, 302)
        from farm.models import Supplier

        self.assertFalse(Supplier.all_farms.filter(name="Toko X").exists())
        self.client.post(self.reverse("farm:suppliers"), {"name": "Toko X", "_farm": str(self.a.pk)})
        self.assertTrue(Supplier.all_farms.filter(name="Toko X", farm=self.a).exists())

    def test_cannot_enter_a_farm_without_membership(self):
        c = Farm.objects.create(name="Kebun C", code="KBC")
        resp = self.client.post(self.reverse("core:farm_pick"), {"farm": c.pk})
        self.assertEqual(resp.status_code, 403)


class CrossFarmServiceTests(TestCase):
    def test_start_cycle_refuses_a_variety_from_another_farm(self):
        from django.core.exceptions import ValidationError

        from farm import services as farm

        a = Farm.all_farms.order_by("pk").first() or Farm.objects.create(name="A", code="GT")
        b = Farm.objects.create(name="Kebun B", code="KBB")
        with active_farm(a):
            element = FarmElement.objects.create(name="GH", element_type="GREENHOUSE", area_m2=D("10"))
        with active_farm(b):
            variety = Variety.objects.create(name="Melon", crop="Melon")
        with active_farm(a), self.assertRaises(ValidationError):
            farm.start_cycle(element, variety, "2026-11-01")


class FarmLifecycleTests(TestCase):
    """Create, number, deactivate and delete farms."""

    def setUp(self):
        self.a = Farm.all_farms.order_by("pk").first() or Farm.objects.create(name="A", code="GT")
        self.owner = get_user_model().objects.create_user("own", password="x")
        Membership.objects.create(user=self.owner, farm=self.a, role=ROLE_OWNER)
        self.worker = get_user_model().objects.create_user("wrk", password="x")
        Membership.objects.create(user=self.worker, farm=self.a, role=ROLE_WORKER)

    def test_create_farm_seeds_defaults_and_owner(self):
        from django.core.exceptions import PermissionDenied, ValidationError

        from core import services
        from farm.models import PreHarvestChecklistItem

        with self.assertRaises(PermissionDenied):
            services.create_farm(self.worker, name="X", code="XX")
        with self.assertRaises(ValidationError):
            services.create_farm(self.owner, name="X", code="x-1")
        b = services.create_farm(self.owner, name="ATP IPB", code="atp", kind="COMMERCIAL")
        self.assertEqual(b.code, "ATP")
        self.assertTrue(Membership.objects.filter(user=self.owner, farm=b, role=ROLE_OWNER).exists())
        with active_farm(b):
            self.assertEqual(ExpenseCategory.objects.count(), 7)
            self.assertEqual(PreHarvestChecklistItem.objects.count(), 9)
        with self.assertRaises(ValidationError):
            services.create_farm(self.owner, name="Lagi", code="ATP")

    def test_numbers_carry_the_farm_code(self):
        from datetime import date

        from core import services
        from invoicing.services import invoice_number_prefix
        from pos.services import order_number_prefix

        b = services.create_farm(self.owner, name="Kebun Percobaan", code="KBC")
        day = date(2026, 11, 22)
        with active_farm(b):
            self.assertEqual(order_number_prefix(day), "KBC-20261122-")
            self.assertEqual(invoice_number_prefix(day), "INV-KBC-202611-")
        with active_farm(self.a):
            self.assertEqual(order_number_prefix(day), "GT-20261122-")

    def test_deactivate_and_delete_rules(self):
        from django.core.exceptions import ValidationError

        from core import services
        from farm import services as farm
        from farm.models import CropCycle, HarvestBatch

        with self.assertRaises(ValidationError):  # the only active farm
            services.set_farm_active(self.owner, self.a, False)
        b = services.create_farm(self.owner, name="Kebun B", code="KBB")
        with active_farm(b):
            el = FarmElement.objects.create(name="GH", element_type="GREENHOUSE", area_m2=D("10"))
            v = Variety.objects.create(name="Melon", crop="Melon")
            cycle = farm.start_cycle(el, v, "2026-10-01")
            CropCycle.objects.filter(pk=cycle.pk).update(stage="HARVESTING")
            cycle.refresh_from_db()
            farm.record_harvest(cycle, 10, 2)
        with self.assertRaises(ValidationError):
            services.delete_farm(self.owner, b, typed_name="kebun b")  # name must match exactly
        services.delete_farm(self.owner, b, typed_name="Kebun B")
        self.assertFalse(Farm.all_farms.filter(pk=b.pk).exists())
        self.assertFalse(HarvestBatch.all_farms.filter(cycle_id=cycle.pk).exists())
        c = services.create_farm(self.owner, name="Kebun C", code="KBC")
        services.set_farm_active(self.owner, c, False)
        self.assertNotIn(c, list(services.user_farms(self.owner)))
        services.set_farm_active(self.owner, c, True)
        self.assertIn(c, list(services.user_farms(self.owner)))

    def test_delete_refused_with_money_records(self):
        from django.core.exceptions import ValidationError

        from core import services
        from invoicing import services as inv

        b = services.create_farm(self.owner, name="Kebun B", code="KBB")
        with active_farm(b):
            buyer = inv.create_buyer(self.owner, name="Resto")
            inv.record_payment(self.owner, buyer, amount_idr=D("1000"), method="TRANSFER", paid_on="2026-11-22")
        with self.assertRaises(ValidationError):
            services.delete_farm(self.owner, b, typed_name="Kebun B")


class ResearchFarmTests(TestCase):
    """A Riset farm hides Kasir/Grosir, harvests make no stock, Analitik compares treatments."""

    def setUp(self):
        from core import services

        self.a = Farm.all_farms.order_by("pk").first() or Farm.objects.create(name="A", code="GT")
        self.owner = get_user_model().objects.create_user("own", password="x")
        Membership.objects.create(user=self.owner, farm=self.a, role=ROLE_OWNER)
        self.r = services.create_farm(self.owner, name="Kebun Percobaan", code="KBC", kind="RESEARCH")
        self.client.force_login(self.owner)
        self.client.post("/kebun/pilih/", {"farm": self.r.pk})

    def test_stock_and_price_pages_unreachable_by_url(self):
        """Hidden in the sidebar means unreachable: Harga, Stok, Susut, Opname answer 404 on a Riset farm."""
        from django.urls import reverse

        for name in ("farm:prices", "farm:produce", "farm:spoilage", "farm:opname"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 404, name)

    def test_sales_hidden_and_harvest_without_lots(self):
        from django.urls import reverse

        from farm import services as farm
        from farm.models import CropCycle
        from inventory.models import StockLot
        from inventory.services import check_mass_balance

        self.assertEqual(self.client.get(reverse("pos:register")).status_code, 404)
        self.assertEqual(self.client.get(reverse("invoicing:invoices")).status_code, 404)
        self.assertNotContains(self.client.get(reverse("home")), reverse("pos:register"))
        with active_farm(self.r):
            cat = ExpenseCategory.objects.get(code="BIBIT")
            v = Variety.objects.create(name="Kangkung Walet", crop="Kangkung")
            rows = []
            for i, (name, treat, kg) in enumerate((("Blok C1", "AB Mix", 30), ("Blok C2", "NPK 15-15-15", 24))):
                el = FarmElement.objects.create(name=name, element_type="OPEN_FIELD", area_m2=D("100"))
                c = farm.start_cycle(el, v, "2026-10-01", treatment=treat)
                e = farm.create_expense(cat, "ELEMENT", D("60000"), element=el, cycle=c)
                farm.approve_expense(e, self.owner)
                CropCycle.objects.filter(pk=c.pk).update(stage="HARVESTING")
                c.refresh_from_db()
                rows.append(farm.record_harvest(c, kg, 0))
            self.assertFalse(StockLot.objects.exists())
            self.assertEqual(check_mass_balance(), [])
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "AB Mix")
        self.assertContains(page, "NPK 15-15-15")
        self.assertContains(page, "3000")  # 30 kg on 100 m² = 3.000 kg/ha
