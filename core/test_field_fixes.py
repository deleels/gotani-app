"""Activity log with system entries, farm-scoped home staff list."""

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from core.audit import log_event
from core.models import Farm, Membership
from core.services import get_farm_profile
from farm.bootstrap import ROLE_CASHIER, ROLE_OWNER


class FieldFixTests(TestCase):
    def setUp(self):
        self.farm = get_farm_profile()
        self.owner = User.objects.create_user("own", password="x", first_name="Ola")
        Membership.objects.create(user=self.owner, farm=self.farm, role=ROLE_OWNER)
        self.owner.groups.add(Group.objects.get_or_create(name=ROLE_OWNER)[0])

    def test_activity_log_renders_entries_without_a_user(self):
        log_event(None, "STAGE_ADVANCE", None, "Tahap maju otomatis")
        self.client.force_login(self.owner)
        r = self.client.get(reverse("core:audit_log"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Tahap maju otomatis")
        self.assertContains(r, "Sistem")

    def test_home_staff_list_shows_only_this_farms_members(self):
        other = Farm.all_farms.create(name="Kebun Lain", code="KL")
        cashier = User.objects.create_user("kas", password="x", first_name="Kasir Lain")
        Membership.objects.create(user=cashier, farm=other, role=ROLE_CASHIER)
        self.client.force_login(self.owner)
        r = self.client.get(reverse("home"))
        self.assertContains(r, "Ola")
        self.assertNotContains(r, "Kasir Lain")
        self.assertEqual(r.context["staff_count"], 1)
