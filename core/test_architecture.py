"""Architecture pass (2026-11-23): bugs found in review, and the shared modules that replaced copies."""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from farm import services
from farm.bootstrap import ROLE_MANAGER, ROLE_WORKER, ensure_expense_categories
from farm.models import ActivityLog, CropCycle, ExpenseCategory, FarmElement, Variety

D = Decimal


def user(name, role):
    u = User.objects.create_user(name, password="x")
    u.groups.add(Group.objects.get_or_create(name=role)[0])
    return u


class ElementPageSecondCropTests(TestCase):
    """Starting a second crop from the lingkungan page passes the planted area and Perlakuan."""

    def setUp(self):
        self.mgr = user("mgr", ROLE_MANAGER)
        self.gh = FarmElement.objects.create(name="GH", element_type="GREENHOUSE", area_m2=D("300"))
        self.v = Variety.objects.create(name="Pakcoy", crop="Pakcoy")
        services.start_cycle(self.gh, self.v, date(2026, 10, 1))
        self.client.force_login(self.mgr)

    def test_second_crop_with_area(self):
        resp = self.client.post(reverse("farm:element_detail", args=[self.gh.pk]), {
            "element": self.gh.pk, "variety": self.v.pk, "planting_start_date": "2026-10-08",
            "area_m2": "100", "treatment": "NPK", "planted_unit": "PLANT",
        })
        self.assertEqual(resp.status_code, 302, resp.content[:500])
        new = CropCycle.objects.filter(element=self.gh).order_by("-pk").first()
        self.assertEqual((new.area_m2, new.treatment), (D("100"), "NPK"))


class ActivityKindTests(TestCase):
    def setUp(self):
        ensure_expense_categories(ExpenseCategory)
        self.gh = FarmElement.objects.create(name="GH", element_type="GREENHOUSE", area_m2=D("100"))
        self.cycle = services.start_cycle(self.gh, Variety.objects.create(name="Melon", crop="Melon"), date(2026, 10, 1))

    def test_home_strip_counts_lainnya(self):
        from core.home import weekly_work

        services.log_activity(self.cycle, ActivityLog.ActivityType.OTHER, task_name="Penyiangan")
        rows = {r["key"]: r["count"] for r in weekly_work()}
        self.assertEqual(rows["lainnya"], 1)

    def test_every_activity_type_has_a_kind(self):
        from farm import activity_kinds

        self.assertEqual({k.type for k in activity_kinds.KINDS}, set(ActivityLog.ActivityType.values))

    def test_unknown_type_rejected(self):
        with self.assertRaises(ValidationError):
            services.log_activity(self.cycle, "BOGUS")


class WindowTests(TestCase):
    def test_correction_days_are_calendar_days(self):
        from core.windows import jakarta_today, within_correction_days

        today = jakarta_today()
        late_evening = timezone.now() - timedelta(days=3)
        self.assertTrue(within_correction_days(late_evening, today))
        self.assertFalse(within_correction_days(timezone.now() - timedelta(days=4, hours=1), today))

    def test_same_day(self):
        from core.windows import same_day

        self.assertTrue(same_day(timezone.now()))
        self.assertFalse(same_day(timezone.now() - timedelta(days=1, hours=1)))

    def test_work_window_is_seven_calendar_days(self):
        from datetime import datetime

        from core.windows import JAKARTA, work_window_start

        now = datetime(2026, 11, 23, 8, 0, tzinfo=JAKARTA)  # Monday 08:00
        start = work_window_start(now)
        self.assertEqual(start, datetime(2026, 11, 17, 0, 0, tzinfo=JAKARTA))
        # The whole of 17 November counts (a rolling 168 h window would start at 08:00); 16 November does not.
        self.assertLess(datetime(2026, 11, 16, 23, 59, tzinfo=JAKARTA), start)


class ServiceRoleTests(TestCase):
    """Rules once guarded only by the view now hold at the service too."""

    def setUp(self):
        self.worker = user("w", ROLE_WORKER)
        self.mgr = user("m", ROLE_MANAGER)
        self.gh = FarmElement.objects.create(name="GH", element_type="GREENHOUSE", area_m2=D("100"))

    def test_worker_refused_mgr_allowed(self):
        with self.assertRaises(PermissionDenied):
            services.set_element_active(self.gh, False, actor=self.worker)
        with self.assertRaises(PermissionDenied):
            services.create_element(name="GH 2", area_m2="10", element_type="GREENHOUSE", user=self.worker)
        services.set_element_active(self.gh, False, actor=self.mgr)
        self.assertEqual(services.create_element(name="GH 2", area_m2="10", element_type="GREENHOUSE",
                                                 user=self.mgr).name, "GH 2")

    def test_element_name_unique_at_service(self):
        with self.assertRaises(ValidationError):
            services.create_element(name="gh", area_m2="10", element_type="GREENHOUSE", user=self.mgr)


class TenancyTests(TestCase):
    def test_farm_of_child_follows_declared_path(self):
        from core.services import same_farm
        from core.tenancy import farm_id_of
        from farm.models import InputItem

        gh = FarmElement.objects.create(name="GH", element_type="GREENHOUSE", area_m2=D("100"))
        cycle = services.start_cycle(gh, Variety.objects.create(name="Melon", crop="Melon"), date(2026, 10, 1))
        self.assertEqual(farm_id_of(cycle), gh.farm_id)
        item = InputItem.objects.create(name="NPK", item_type="FERTILIZER", unit="KG")
        same_farm(cycle, item)  # same farm: fine
        item.farm_id = gh.farm_id + 999
        with self.assertRaises(ValidationError):
            same_farm(cycle, item)

    def test_delete_farm_covers_every_farm_model(self):
        """delete_farm lists its rows by hand (FK order matters); it must not miss a model with a farm path."""
        import inspect

        from core import services as core_services
        from core.tenancy import farm_owned_models

        import re

        src = inspect.getsource(core_services.delete_farm)
        # A farm with sales or payments is never deleted (farm_money_records); trial children cascade from Trial.
        exempt = {"SaleOrder", "OrderLineItem", "LineLotAllocation", "InvoiceLineLotAllocation", "InvoicePayment",
                  "PaymentAllocation", "TrialFactor", "TrialLevel", "TrialTreatment", "TrialPlot", "ObservationRound",
                  "Observation", "PlotPhoto"}
        missing = [m.__name__ for m in farm_owned_models()
                   if m.__name__ not in exempt and not re.search(r"\b" + m.__name__ + r"\b", src)]
        self.assertEqual(missing, [])

    def test_delete_research_farm_with_a_trial(self):
        from django.contrib.auth import get_user_model

        from core import services as core_services
        from core.models import Farm, Membership
        from core.tenancy import active_farm
        from farm.bootstrap import ROLE_OWNER
        from farm.models import Trial

        a = Farm.all_farms.order_by("pk").first() or Farm.objects.create(name="A", code="GT")
        owner = get_user_model().objects.create_user("own", password="x")
        Membership.objects.create(user=owner, farm=a, role=ROLE_OWNER)
        r = core_services.create_farm(owner, name="Riset", code="KBR", kind="RESEARCH")
        with active_farm(r):
            gh = FarmElement.objects.create(name="Petak", element_type="OPEN_FIELD", area_m2=D("100"))
            cycle = services.start_cycle(gh, Variety.objects.create(name="Cabai", crop="Cabai"), date(2026, 10, 1))
            Trial.objects.create(cycle=cycle, title="Varietas", design="RAK", replicates=3, samples_per_plot=5)
        core_services.delete_farm(owner, r, typed_name="Riset")
        self.assertFalse(Trial.all_farms.exists())
