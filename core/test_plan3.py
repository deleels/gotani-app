"""Field-feedback fixes."""

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from farm.bootstrap import ROLE_MANAGER


def manager():
    u = User.objects.create_user("mgr3", password="x")
    u.groups.add(Group.objects.get_or_create(name=ROLE_MANAGER)[0])
    return u


class SmallFixesTests(TestCase):
    """"""

    def setUp(self):
        self.client.force_login(manager())

    def test_catat_kerja_opens_the_report_picker_not_pemupukan(self):
        home = self.client.get(reverse("home"))
        self.assertContains(home, reverse("farm:activities") + "?pick=1")
        page = self.client.get(reverse("farm:activities"), {"pick": "1"})
        self.assertContains(page, "picker: true")
        self.assertContains(page, "sheet: false")

    def test_gauge_leaves_room_for_its_round_caps(self):
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, 'viewBox="0 0 200 116"')


class MobileShellTests(TestCase):
    """The parts the server renders (the behaviour lives in shell.js and select.js)."""

    def setUp(self):
        self.client.force_login(manager())

    def test_shell_script_rail_dividers_and_swipe_hook(self):
        page = self.client.get(reverse("home"))
        self.assertContains(page, "core/shell.js")
        self.assertContains(page, 'class="app-rail__sep"')
        self.assertContains(page, '@gt-nav.window="mobile = $event.detail"')


class MapTests(TestCase):
    """"""

    def test_map_has_touch_guide_and_ndvi_control_for_eligible_polygons(self):
        self.client.force_login(manager())
        page = self.client.get(reverse("geo:map"))
        self.assertContains(page, "Ketuk peta untuk menaruh titik sudut")
        self.assertContains(page, "setelah bentuknya tertutup")
        self.assertContains(page, 'class="app-ndvibar"')
        self.assertContains(page, "selected.satellite_ok")


class TimeUnitTests(TestCase):
    """Menit/jam for durations, hari/minggu for harvest age; stored as minutes / days."""

    def test_conversions_and_rejections(self):
        from django import forms as djforms

        from farm.forms import to_days, to_minutes
        from farm.templatetags.gotani import duration_text

        self.assertEqual(to_minutes("1.5", "h"), 90)
        self.assertEqual(to_minutes("45", "min"), 45)
        self.assertIsNone(to_minutes("", "h"))
        for bad in (("0", "min"), ("1.5", "min"), ("0.01", "h")):
            with self.assertRaises(djforms.ValidationError):
                to_minutes(*bad)
        self.assertEqual(to_days(10, "w"), 70)
        self.assertEqual(to_days(65, "d"), 65)
        self.assertEqual([duration_text(m) for m in (45, 120, 90)], ["45 mnt", "2 jam", "1 jam 30 mnt"])

    def test_forms_convert_and_variety_shows_clean_unit(self):
        from farm.forms import ActivityForm, VarietyForm
        from farm.models import ActivityLog

        f = ActivityForm(data={"duration_minutes": "2", "duration_unit": "h"}, activity_type=ActivityLog.ActivityType.OTHER)
        f.is_valid()
        self.assertEqual(f.cleaned_data.get("duration_minutes"), 120)
        v = VarietyForm(data={"name": "Melon", "crop": "Melon", "days_to_harvest": "10", "age_unit": "w"})
        self.assertTrue(v.is_valid(), v.errors)
        self.assertEqual(v.cleaned_data["days_to_harvest"], 70)
        shown = VarietyForm(initial={"days_to_harvest": 70})
        self.assertEqual((shown.initial["days_to_harvest"], shown.initial["age_unit"]), (10, "w"))
        self.assertEqual(VarietyForm(initial={"days_to_harvest": 65}).initial["days_to_harvest"], 65)


class WordingTests(TestCase):
    """Saprodi and Lingkungan tumbuh replace Input and Elemen in the UI (code names stay)."""

    def test_sidebar_and_pages_use_the_new_words(self):
        from django.utils import translation

        self.client.force_login(manager())
        home = self.client.get(reverse("home"))
        self.assertContains(home, "Lingkungan &amp; Siklus")
        self.assertContains(home, "Inventaris Saprodi")
        for old in ("Elemen &amp; Siklus", "Inventaris Input"):
            self.assertNotContains(home, old)
        page = self.client.get(reverse("farm:cycles"))
        self.assertNotContains(page, ">Elemen<")
        with translation.override("en"):
            from django.utils.translation import gettext

            self.assertEqual(gettext("Lingkungan & Siklus"), "Environments & Cycles")
            self.assertEqual(gettext("Inventaris Saprodi"), "Farm inputs")


class ElementLifecycleTests(TestCase):
    """"""

    def setUp(self):
        from datetime import date
        from decimal import Decimal

        from farm.models import CropCycle, FarmElement, Variety

        self.user = manager()
        self.client.force_login(self.user)
        self.empty = FarmElement.objects.create(name="Bedeng Baru", element_type="OPEN_FIELD", area_m2=Decimal("50"))
        self.used = FarmElement.objects.create(name="GH Lama", element_type="OPEN_FIELD", area_m2=Decimal("20000"))
        v = Variety.objects.create(name="Selada", crop="Selada")
        self.cycle = CropCycle.objects.create(element=self.used, variety=v, planting_start_date=date(2026, 9, 1))

    def test_crop_card_and_no_stage_button_on_the_list(self):
        page = self.client.get(reverse("farm:cycles"))
        self.assertContains(page, 'class="app-cropcard"')
        self.assertContains(page, reverse("farm:cycle_detail", args=[self.cycle.pk]))
        self.assertNotContains(page, reverse("farm:cycle_stage", args=[self.cycle.pk]))
        self.assertContains(self.client.get(reverse("farm:cycle_detail", args=[self.cycle.pk])),
                            reverse("farm:cycle_stage", args=[self.cycle.pk]))

    def test_delete_only_without_history(self):
        from farm.models import FarmElement

        self.client.post(reverse("farm:element_delete", args=[self.empty.pk]))
        self.assertFalse(FarmElement.objects.filter(pk=self.empty.pk).exists())
        self.client.post(reverse("farm:element_delete", args=[self.used.pk]))
        self.assertTrue(FarmElement.objects.filter(pk=self.used.pk).exists())

    def test_archive_hides_from_list_pickers_map_and_satellite_then_restores(self):
        from django.core.exceptions import ValidationError

        from farm import services
        from farm.forms import ExpenseForm
        from geo import services as geo
        from geo.models import FieldPolygon

        with self.assertRaises(ValidationError):  # rule 12: not with an active cycle
            services.set_element_active(self.used, False)
        type(self.cycle).objects.filter(pk=self.cycle.pk).update(is_active=False)  # closed cycle
        poly = FieldPolygon.objects.create(name="Batas GH", geojson={}, area_ha="2", element=self.used)
        services.set_element_active(self.used, False)
        card = reverse("farm:element_detail", args=[self.used.pk])
        self.assertNotContains(self.client.get(reverse("farm:cycles")), card)
        self.assertContains(self.client.get(reverse("farm:cycles"), {"arsip": "1"}), card)
        self.assertNotIn(self.used, list(ExpenseForm().fields["element"].queryset))
        poly.refresh_from_db()
        self.assertFalse(geo.satellite_ok(poly))
        self.assertEqual(geo.satellite_block_reason(poly), geo.SAT_ARCHIVED)
        self.assertNotIn('"Batas GH"', self.client.get(reverse("geo:map")).content.decode())
        self.client.post(reverse("farm:element_toggle", args=[self.used.pk]))
        self.used.refresh_from_db()
        self.assertTrue(self.used.is_active)


class SeveralCropsTests(TestCase):
    """Several crops in one lingkungan, shared costs split by area, per-crop numbers."""

    def setUp(self):
        from datetime import date
        from decimal import Decimal

        from farm import services
        from farm.bootstrap import ensure_expense_categories
        from farm.models import ExpenseCategory, FarmElement, Variety

        ensure_expense_categories(ExpenseCategory)
        self.D, self.services = Decimal, services
        self.user = manager()
        self.gh = FarmElement.objects.create(name="GH Sayur", element_type="GREENHOUSE", area_m2=Decimal("300"))
        self.selada = Variety.objects.create(name="Selada", crop="Selada", kc=Decimal("1.0"))
        self.pakcoy = Variety.objects.create(name="Pakcoy", crop="Pakcoy", kc=Decimal("1.05"))
        self.first = services.start_cycle(self.gh, self.selada, date(2026, 10, 1))  # alone: area optional
        self.day = date(2026, 10, 8)

    def test_second_crop_needs_area_and_areas_fit(self):
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            self.services.start_cycle(self.gh, self.pakcoy, self.day)  # no area
        with self.assertRaises(ValidationError):
            self.services.start_cycle(self.gh, self.pakcoy, self.day, area_m2="300")  # leaves the first nothing
        second = self.services.start_cycle(self.gh, self.pakcoy, self.day, area_m2="100")
        third = self.services.start_cycle(self.gh, self.selada, self.day, area_m2="50")  # same variety, staggered
        self.assertEqual([c.effective_area_m2 for c in (self.first, second, third)], [self.D("150"), self.D("100"), self.D("50")])
        with self.assertRaises(ValidationError):
            self.services.update_element(self.gh, name="GH Sayur", area_m2="120", element_type="GREENHOUSE", user=self.user)

    def test_shared_expense_splits_by_area_and_merges_back(self):
        from farm.models import Expense, ExpenseCategory

        second = self.services.start_cycle(self.gh, self.pakcoy, self.day, area_m2="100")
        exp = Expense.objects.create(category=ExpenseCategory.objects.get(code="UTILITAS"), scope="ELEMENT",
                                     element=self.gh, amount_idr=self.D("100000"))
        self.services.approve_expense(exp, self.user)
        parts = list(Expense.objects.filter(element=self.gh).order_by("pk"))
        self.assertEqual([(p.cycle_id, p.amount_idr) for p in parts],
                         [(self.first.pk, self.D("66666.67")), (second.pk, self.D("33333.33"))])
        self.assertEqual(sum(p.amount_idr for p in parts), self.D("100000"))
        self.services.revert_expense_to_pending(parts[1], self.user)
        merged = Expense.objects.get(element=self.gh)
        self.assertEqual((merged.amount_idr, merged.cycle_id, merged.status), (self.D("100000"), None, "PENDING"))

    def test_absorbed_part_blocks_merge(self):
        from django.core.exceptions import ValidationError

        from farm.models import Expense, ExpenseCategory, HarvestBatch

        self.services.start_cycle(self.gh, self.pakcoy, self.day, area_m2="100")
        exp = Expense.objects.create(category=ExpenseCategory.objects.get(code="UTILITAS"), scope="ELEMENT",
                                     element=self.gh, amount_idr=self.D("90000"))
        self.services.approve_expense(exp, self.user)
        part = Expense.objects.get(split_from=exp)
        batch = HarvestBatch.objects.create(cycle=part.cycle, high_quality_kg=1, low_quality_kg=0, harvest_loss_kg=0)
        Expense.objects.filter(pk=part.pk).update(absorbed_by=batch)
        with self.assertRaises(ValidationError):
            self.services.revert_expense_to_pending(exp, self.user)

    def test_water_need_and_list_per_crop(self):
        from geo.services import water_needs

        self.services.start_cycle(self.gh, self.pakcoy, self.day, area_m2="100")
        rows = water_needs({"days": [{"et0_mm": 4, "rain_mm": 0}]})["rows"]
        self.assertEqual(sorted((r["variety"], r["area_m2"], r["litres"]) for r in rows),
                         [("Pakcoy", self.D("100"), self.D("420")), ("Selada", self.D("200"), self.D("800"))])
        self.client.force_login(self.user)
        page = self.client.get(reverse("farm:cycles"))
        self.assertContains(page, 'class="app-cropcard"', count=2)
