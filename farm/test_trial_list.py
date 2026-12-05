"""Percobaan page, sidebar entry and research home (trials made reachable from the shell)."""

from datetime import timedelta
from decimal import Decimal as D

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import i18n
from farm import trials
from farm.bootstrap import ROLE_MANAGER, ROLE_OWNER, ROLE_WORKER
from farm.models import CropCycle, FarmElement, ObservationVariable, Variety
from farm.testing import make_research


def user(name, role):
    u = User.objects.create_user(name, password="x")
    u.groups.add(Group.objects.get_or_create(name=role)[0])
    return u


class TrialListTests(TestCase):
    def setUp(self):
        make_research()  # trials exist only on a Riset farm
        self.owner = user("own", ROLE_OWNER)
        self.manager = user("mgr", ROLE_MANAGER)
        self.worker = user("wrk", ROLE_WORKER)
        trials.ensure_observation_variables()
        self.height = ObservationVariable.objects.get(name="Tinggi tanaman")
        el = FarmElement.objects.create(name="Petak Uji", element_type="OPEN_FIELD", area_m2=D("300"))
        variety = Variety.objects.create(name="Cabai Bonita", crop="Cabai")
        self.cycle = CropCycle.objects.create(element=el, variety=variety,
                                              planting_start_date=timezone.localdate() - timedelta(days=30))
        self.trial = trials.create_trial(self.cycle, self.manager, title="Uji paranet", design="RAK", replicates=3,
                                         samples_per_plot=1, variables=[self.height],
                                         factor_a=("Naungan", "N", [("25%", None), ("50%", None), ("75%", None)]))

    def fill(self, table):
        rnd = trials.start_round(self.trial, self.worker, observed_on=timezone.localdate(), variables=[self.height])
        for p in trials.plots_of(self.trial):
            trials.save_observations(rnd, p, 1, {self.height: D(str(table[p.treatment.order][p.replicate - 1]))}, self.worker)
        return rnd

    def test_overview_reports_fill_and_significant_effects(self):
        o = trials.overview(self.trial)
        self.assertEqual((o["plots"], o["treatments"], o["rounds"], o["last"]), (9, 3, 0, None))
        self.fill({1: [10, 12, 11], 2: [14, 15, 16], 3: [20, 19, 21]})
        o = trials.overview(self.trial)
        self.assertEqual(o["filled_pct"], 100)
        f = o["findings"][0]
        self.assertEqual(f["sig"], ["Perlakuan"])  # blocks never listed as a finding
        self.assertEqual([b["name"] for b in f["best"]], ["N3"])

    def test_partly_filled_round_offers_to_continue(self):
        rnd = trials.start_round(self.trial, self.worker, observed_on=timezone.localdate(), variables=[self.height])
        plot = trials.plots_of(self.trial)[0]
        trials.save_observations(rnd, plot, 1, {self.height: D("10")}, self.worker)
        self.client.force_login(self.worker)
        html = self.client.get(reverse("farm:trials")).content.decode()
        self.assertIn(reverse("farm:trial_entry", args=[self.trial.pk, rnd.pk]), html)
        self.assertIn("11% terisi", html)

    def test_list_tabs_split_running_and_closed(self):
        self.client.force_login(self.worker)
        self.assertContains(self.client.get(reverse("farm:trials")), "Uji paranet")
        self.assertNotContains(self.client.get(reverse("farm:trials") + "?tab=selesai"), "Uji paranet")
        CropCycle.objects.filter(pk=self.cycle.pk).update(is_active=False)
        self.assertContains(self.client.get(reverse("farm:trials") + "?tab=selesai"), "Uji paranet")

    def test_create_menu_lists_only_cycles_without_a_trial_for_finance_roles(self):
        other = CropCycle.objects.create(element=self.cycle.element, variety=self.cycle.variety, area_m2=D("100"),
                                         planting_start_date=timezone.localdate())
        self.cycle.area_m2 = D("100")
        self.cycle.save()
        self.client.force_login(self.manager)
        html = self.client.get(reverse("farm:trials")).content.decode()
        self.assertIn(reverse("farm:trial_create", args=[other.pk]), html)
        self.assertNotIn(reverse("farm:trial_create", args=[self.cycle.pk]), html)
        self.client.force_login(self.worker)
        self.assertNotContains(self.client.get(reverse("farm:trials")), "Buat percobaan")

    def test_sidebar_on_research_farm_has_trials_and_no_produce_stock(self):
        self.client.force_login(self.owner)
        html = self.client.get(reverse("home")).content.decode()
        self.assertIn(f'href="{reverse("farm:trials")}"', html)
        self.assertNotIn(f'href="{reverse("farm:produce")}"', html)
        self.assertIn("Percobaan berjalan", html)  # home card
        self.assertIn(f'{reverse("farm:activities")}?tab=pengukuran', html)  # observation tile

    def test_trial_summary_tab_shows_latest_findings(self):
        self.fill({1: [10, 12, 11], 2: [14, 15, 16], 3: [20, 19, 21]})
        self.client.force_login(self.worker)
        self.assertContains(self.client.get(reverse("farm:trial_detail", args=[self.trial.pk])), "Hasil pengukuran terakhir")


class PercentMsgidTests(TestCase):
    def test_template_lookup_key_with_doubled_percent_is_compiled(self):
        mo = i18n.compile_mo({"Taraf 5% saja": "Only 5%"})
        self.assertIn("Taraf 5%% saja".encode(), mo)
        self.assertIn("Only 5%%".encode(), mo)
