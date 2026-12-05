"""Field-feedback batch, tested through the test client."""

from datetime import date
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from core.services import get_user_profile
from farm import services
from farm.bootstrap import ROLE_OWNER
from farm.models import CropCycle, FarmElement, Variety

D = Decimal


def user(name, role, language="id"):
    u = User.objects.create_user(name, password="x")
    u.groups.add(Group.objects.get_or_create(name=role)[0])
    profile = get_user_profile(u)
    profile.language = language
    profile.save(update_fields=["language"])
    return u


class WordingTests(TestCase):
    """Pengamatan is scouting, AKUN holds the account pages, Telusuri sits in KEBUN, the menu says Admin."""

    def setUp(self):
        self.owner = user("owner", ROLE_OWNER)
        self.client.force_login(self.owner)

    def test_sidebar_groups(self):
        html = self.client.get(reverse("farm:cycles")).content.decode()
        self.assertIn("AKUN", html)
        self.assertNotIn(">ALAT<", html)
        nav = html[html.index("KEBUN"):]
        self.assertLess(nav.index("Stok Hasil Panen"), nav.index("Telusuri"))
        self.assertLess(nav.index("Telusuri"), nav.index("PENJUALAN"))

    def test_account_menu_says_admin(self):
        html = self.client.get(reverse("farm:cycles")).content.decode()
        self.assertNotIn("Admin Django", html)
        self.assertIn(f'href="{reverse("admin:index")}"', html)

    def test_scouting_is_pengamatan_in_indonesian_and_scouting_in_english(self):
        url = reverse("farm:activities") + "?tab=scouting"
        self.assertContains(self.client.get(url), ">Pengamatan<")
        self.client.force_login(user("ann", ROLE_OWNER, language="en"))
        resp = self.client.get(url)
        self.assertContains(resp, ">Scouting<")
        self.assertNotContains(resp, "Pengamatan")


class PlantedUnitTests(TestCase):
    """An orchard planted years ago is a cycle counted in pohon with its real start date."""

    def setUp(self):
        self.client.force_login(user("owner", ROLE_OWNER))
        self.orchard = FarmElement.objects.create(name="Kebun Jambu", element_type="OPEN_FIELD", area_m2=D("5000"))
        self.v = Variety.objects.create(name="Jambu Kristal", crop="Jambu")

    def test_each_new_unit_and_a_past_start_date(self):
        for i, unit in enumerate(("TREE", "CLUMP", "POT", "BED", "SEED")):
            el = FarmElement.objects.create(name=f"L{i}", element_type="OPEN_FIELD", area_m2=D("100"))
            resp = self.client.post(reverse("farm:element_detail", args=[el.pk]), {
                "element": el.pk, "variety": self.v.pk, "planting_start_date": "2019-03-01",
                "planted_qty": "120", "planted_unit": unit})
            self.assertEqual(resp.status_code, 302, (unit, resp.content[:300]))
            cycle = CropCycle.objects.get(element=el)
            self.assertEqual((cycle.planted_unit, cycle.planted_qty, cycle.planting_start_date), (unit, 120, date(2019, 3, 1)))

    def test_unit_labels(self):
        cycle = services.start_cycle(self.orchard, self.v, date(2019, 3, 1), planted_qty=120, planted_unit="TREE")
        self.assertContains(self.client.get(reverse("farm:cycle_detail", args=[cycle.pk])), "pohon")
