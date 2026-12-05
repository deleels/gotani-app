"""Django admin for superusers and the active farm's OWNER only; the menu link follows the same rule."""

from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.models import Farm, Membership
from farm.bootstrap import ROLE_MANAGER, ROLE_OWNER
from farm.templatetags.gotani import pct


class AdminAccessTests(TestCase):
    def setUp(self):
        self.farm = Farm.all_farms.order_by("pk").first() or Farm.all_farms.create(name="Kebun", code="GT")
        self.owner = User.objects.create_user("own", password="x", is_staff=False)
        Membership.objects.create(user=self.owner, farm=self.farm, role=ROLE_OWNER)
        self.manager = User.objects.create_user("mgr", password="x", is_staff=True)  # staff flag alone is not enough
        Membership.objects.create(user=self.manager, farm=self.farm, role=ROLE_MANAGER)

    def test_owner_gets_farm_apps_not_users(self):
        self.client.force_login(self.owner)
        index = self.client.get(reverse("admin:index"))
        self.assertEqual(index.status_code, 200)
        self.assertContains(index, reverse("admin:farm_variety_changelist"))
        self.assertNotContains(index, reverse("admin:auth_user_changelist"))
        self.assertEqual(self.client.get(reverse("admin:farm_variety_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:auth_user_changelist")).status_code, 403)
        self.assertEqual(self.client.get(reverse("admin:core_farm_changelist")).status_code, 403)
        self.assertContains(self.client.get(reverse("core:profile")), f'href="{reverse("admin:index")}"')

    def test_manager_with_staff_flag_is_kept_out_and_sees_no_link(self):
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(reverse("admin:index"), follow=True).status_code, 403)
        self.assertNotContains(self.client.get(reverse("core:profile")), f'href="{reverse("admin:index")}"')

    def test_anonymous_goes_to_app_login(self):
        resp = self.client.get(reverse("admin:index"))
        self.assertEqual(resp.status_code, 302)
        resp = self.client.get(resp["Location"])
        self.assertRedirects(resp, reverse("login") + "?next=" + reverse("admin:index"), fetch_redirect_response=False)

    def test_superuser_sees_everything(self):
        root = User.objects.create_superuser("root", password="x")
        self.client.force_login(root)
        self.assertEqual(self.client.get(reverse("admin:auth_user_changelist")).status_code, 200)

    def test_discount_percent_keeps_its_decimals(self):
        self.assertEqual(pct(Decimal("2.50"), "auto").replace(".", ","), "2,5%")
        self.assertEqual(pct(Decimal("10.00"), "auto"), "10%")
