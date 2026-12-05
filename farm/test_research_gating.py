"""Research features exist only on Riset farms and carry a Beta pill; commercial farms never see or reach them."""

import re
from datetime import timedelta
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import services as core_services
from core.models import Farm, Membership
from core.tenancy import active_farm
from farm import trials
from farm.bootstrap import ROLE_OWNER
from farm.models import CropCycle, FarmElement, ObservationVariable, Trial, Variety
from farm.testing import make_research, set_farm_kind

BETA = "app-beta"


def link_with_beta(html, url):
    """The <a> pointing at `url` carries the Beta pill."""
    return re.search(rf'<a href="{re.escape(url)}"[^>]*>(?:(?!</a>).)*{BETA}', html, re.S) is not None


class ResearchGatingTests(TestCase):
    def setUp(self):
        self.a = Farm.all_farms.order_by("pk").first() or Farm.objects.create(name="A", code="GT")
        self.owner = get_user_model().objects.create_user("own", password="x")
        Membership.objects.create(user=self.owner, farm=self.a, role=ROLE_OWNER)
        self.client.force_login(self.owner)
        with active_farm(self.a):
            trials.ensure_observation_variables()
            self.height = ObservationVariable.objects.get(name="Tinggi tanaman")
            el = FarmElement.objects.create(name="Petak Uji", element_type="OPEN_FIELD", area_m2=D("300"))
            v = Variety.objects.create(name="Cabai Bonita", crop="Cabai")
            self.cycle = CropCycle.objects.create(element=el, variety=v,
                                                  planting_start_date=timezone.localdate() - timedelta(days=30))
            # A trial made while the farm was Riset, then the farm became commercial: kept, hidden.
            make_research(self.a)
            self.trial = trials.create_trial(self.cycle, self.owner, title="Uji paranet", design="RAL", replicates=2,
                                             samples_per_plot=1, variables=[self.height],
                                             factor_a=("Naungan", "N", [("25%", None), ("50%", None)]))
            self.round = trials.start_round(self.trial, self.owner, observed_on=timezone.localdate(), variables=[self.height])
            set_farm_kind("COMMERCIAL", self.a)

    def trial_urls(self):
        t, r = self.trial.pk, self.round.pk
        return [reverse("farm:trials"), reverse("farm:trial_variables"), reverse("farm:trial_detail", args=[t]),
                reverse("farm:trial_csv", args=[t]), reverse("farm:trial_entry", args=[t, r]),
                reverse("farm:trial_create", args=[self.cycle.pk])]

    # --- commercial farm --------------------------------------------------------------------------------------
    def test_commercial_work_log_has_no_measurement_tab_or_counter(self):
        html = self.client.get(reverse("farm:activities")).content.decode()
        self.assertNotIn("?tab=pengukuran", html)
        self.assertNotIn("Pengukuran", html)
        page = self.client.get(reverse("farm:activities"), {"tab": "pengukuran"})  # falls back to the first tab
        self.assertEqual(page.context["report_tab"], "pemupukan")
        self.assertNotIn("pengukuran", page.context["week_counts"])

    def test_commercial_sidebar_and_home_have_no_trials_even_with_a_trial(self):
        self.assertTrue(Trial.all_farms.filter(pk=self.trial.pk).exists())  # kept in the database
        html = self.client.get(reverse("home")).content.decode()
        self.assertNotIn(f'href="{reverse("farm:trials")}"', html)
        self.assertNotIn("?tab=pengukuran", html)
        self.assertNotIn("Percobaan berjalan", html)
        cycle = self.client.get(reverse("farm:cycle_detail", args=[self.cycle.pk])).content.decode()
        self.assertNotIn(reverse("farm:trial_create", args=[self.cycle.pk]), cycle)
        self.assertNotIn(reverse("farm:trial_detail", args=[self.trial.pk]), cycle)

    def test_commercial_trial_urls_return_404(self):
        for url in self.trial_urls():
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertEqual(self.client.post(reverse("farm:trial_create", args=[self.cycle.pk]), {"title": "X"}).status_code, 404)

    def test_commercial_trial_creation_refused_by_the_service(self):
        with active_farm(self.a):
            el = FarmElement.objects.get(pk=self.cycle.element_id)  # fresh: the farm is commercial now
            other = CropCycle.objects.create(element=el, variety=self.cycle.variety, area_m2=D("100"),
                                             planting_start_date=timezone.localdate())
            with self.assertRaises(ValidationError):
                trials.create_trial(other, self.owner, title="Baru", design="RAL", replicates=2, samples_per_plot=1,
                                    variables=[self.height], factor_a=("Naungan", "N", [("25%", None), ("50%", None)]))
        self.assertEqual(Trial.all_farms.count(), 1)

    def test_commercial_farm_alone_shows_no_beta_anywhere(self):
        self.assertNotContains(self.client.get(reverse("home")), BETA)

    # --- Riset farm ----------------------------------------------------------------------------------------------
    def test_research_farm_has_every_trial_feature(self):
        make_research(self.a)
        for url in self.trial_urls():
            self.assertEqual(self.client.get(url).status_code, 200, url)
        html = self.client.get(reverse("farm:activities")).content.decode()
        self.assertIn("?tab=pengukuran", html)
        self.assertContains(self.client.get(reverse("farm:activities"), {"tab": "pengukuran"}), "Uji paranet")

    def test_research_beta_pill_on_nav_and_trial_titles(self):
        make_research(self.a)
        html = self.client.get(reverse("home")).content.decode()
        self.assertTrue(link_with_beta(html, reverse("farm:trials")))
        for url in (reverse("farm:trials"), reverse("farm:trial_detail", args=[self.trial.pk]),
                    reverse("farm:trial_variables"), reverse("farm:trial_entry", args=[self.trial.pk, self.round.pk])):
            page = self.client.get(url).content.decode()
            self.assertRegex(page, rf"<h1[^>]*>(?:(?!</h1>).)*{BETA}", url)

    def test_beta_pill_on_the_riset_choice_in_both_kind_pickers(self):
        for url in (reverse("core:farm_create"), reverse("core:settings")):
            html = self.client.get(url).content.decode()
            self.assertRegex(html, rf'value="RESEARCH"(?:(?!</label>).)*{BETA}', url)
            self.assertNotRegex(html, rf'value="COMMERCIAL"(?:(?!</label>).)*{BETA}', url)

    def test_beta_pill_on_riset_farms_in_switcher_and_chip(self):
        r = core_services.create_farm(self.owner, name="Kebun Percobaan", code="KBC", kind="RESEARCH")
        self.client.post(reverse("core:farm_pick"), {"farm": self.a.pk})
        html = self.client.get(reverse("home")).content.decode()
        blocks = re.findall(r'(<input type="hidden" name="farm" value="(\d+)">(?:(?!</form>).)*)', html, re.S)
        self.assertEqual(len(blocks), 4)  # sidebar switcher + top-bar chip menu, two farms each
        for block, pk in blocks:
            self.assertEqual(BETA in block, int(pk) == r.pk, pk)
        # The top-bar chip names the farm only, no kind and no Beta pill.
        self.client.post(reverse("core:farm_pick"), {"farm": r.pk})
        html = self.client.get(reverse("home")).content.decode()
        chip = re.search(r'(?s)class="app-farmchip".*?</button>', html).group(0)
        self.assertIn("Kebun Percobaan", chip)
        self.assertNotIn(BETA, chip)
        self.assertNotIn("Riset", chip)

    def test_beta_pill_on_riset_farms_in_the_farm_picker_page(self):
        r = core_services.create_farm(self.owner, name="Kebun Percobaan", code="KBC", kind=Farm.Kind.RESEARCH)
        html = self.client.get(reverse("core:farm_pick")).content.decode()
        blocks = re.findall(r'(<input type="hidden" name="farm" value="(\d+)">(?:(?!</form>).)*)', html, re.S)
        self.assertEqual(len(blocks), 2)
        for block, pk in blocks:
            self.assertEqual(BETA in block, int(pk) == r.pk, pk)

    # --- review fixes ----------------------------------------------------------------------------------------------
    def test_every_trial_url_name_is_listed_as_research_only(self):
        """A new trial view cannot slip past the gate: every farm URL served by views_trials is listed by name."""
        from django.urls import get_resolver

        from farm import access, views_trials

        names = {f"farm:{p.name}" for p in get_resolver("farm.urls").url_patterns
                 if getattr(p.callback, "__module__", None) == views_trials.__name__}
        self.assertTrue(names)
        self.assertEqual(names - set(access.RESEARCH_ONLY_URLS), set())

    def test_farm_is_research_follows_its_kind(self):
        self.assertFalse(self.a.is_research)
        make_research(self.a)
        self.assertTrue(self.a.is_research)

    def test_trials_flag_is_a_real_bool(self):
        from farm.access import UserRoles

        self.assertIs(UserRoles(self.owner).trials, False)
        self.assertIs(UserRoles(None).trials, False)
        make_research(self.a)
        self.assertIs(UserRoles(self.owner).trials, True)

    def test_cycle_page_trial_card_flag(self):
        page = self.client.get(reverse("farm:cycle_detail", args=[self.cycle.pk]))
        self.assertIs(page.context["show_trial_card"], False)
        self.assertIsNone(page.context["trial"])  # not even looked up on a commercial farm
        make_research(self.a)
        page = self.client.get(reverse("farm:cycle_detail", args=[self.cycle.pk]))
        self.assertIs(page.context["show_trial_card"], True)
        self.assertEqual(page.context["trial"], self.trial)