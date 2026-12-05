"""Trial setup, entry rules, ANOVA and DMRT against a hand-worked example."""

import codecs
from datetime import date, timedelta
from decimal import Decimal as D

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog
from core.services import set_user_language
from farm import trials
from farm.bootstrap import ROLE_MANAGER, ROLE_WORKER
from farm.models import CropCycle, FarmElement, Observation, ObservationVariable, Variety
from farm.testing import make_research


def user(name, role):
    u = User.objects.create_user(name, password="x")
    u.groups.add(Group.objects.get_or_create(name=role)[0])
    return u


class TrialTests(TestCase):
    def setUp(self):
        make_research()
        self.manager = user("mgr", ROLE_MANAGER)
        self.worker = user("wrk", ROLE_WORKER)
        self.other = user("wrk2", ROLE_WORKER)
        trials.ensure_observation_variables()
        self.height = ObservationVariable.objects.get(name="Tinggi tanaman")
        self.leaves = ObservationVariable.objects.get(name="Jumlah daun")
        el = FarmElement.objects.create(name="Blok A", element_type="OPEN_FIELD", area_m2=D("300"))
        self.variety = Variety.objects.create(name="Cabai Bonita", crop="Cabai")
        self.cycle = CropCycle.objects.create(element=el, variety=self.variety,
                                              planting_start_date=timezone.localdate() - timedelta(days=30))

    def one_factor(self, design="RAK", samples=1):
        return trials.create_trial(self.cycle, self.manager, title="Paranet", design=design, replicates=3,
                                   samples_per_plot=samples, variables=[self.height, self.leaves],
                                   factor_a=("Naungan", "N", [("25%", None), ("50%", None), ("75%", None)]))

    def fill(self, trial, rnd, table):
        """table = {treatment order: [plot mean per replicate]}"""
        for p in trials.plots_of(trial):
            v = table[p.treatment.order][p.replicate - 1]
            trials.save_observations(rnd, p, 1, {self.height: D(str(v))}, self.worker)

    def test_setup_two_factors_builds_plots_and_codes(self):
        t = trials.create_trial(self.cycle, self.manager, title="Varietas × naungan", design="RAK", replicates=3,
                                samples_per_plot=5, variables=[self.height],
                                factor_a=("Varietas", "V", trials.parse_levels("Bonita | Cabai Bonita\nLokal")),
                                factor_b=("Naungan", "N", trials.parse_levels("25%\n50%\n75%")))
        self.assertEqual(t.treatments.count(), 6)
        codes = sorted(p.code for p in trials.plots_of(t))
        self.assertEqual(len(codes), 18)
        self.assertIn("V2N3U1", codes)
        self.assertEqual(t.treatments.get(code="V1N1").level_a.variety, self.variety)
        with self.assertRaises(ValidationError):  # one trial per cycle
            self.one_factor()

    def test_anova_and_dmrt_match_the_hand_worked_example(self):
        t = self.one_factor()
        rnd = trials.start_round(t, self.worker, observed_on=timezone.localdate(), variables=[self.height])
        self.fill(t, rnd, {1: [10, 12, 11], 2: [14, 15, 16], 3: [20, 19, 21]})
        a = trials.analyse(t, rnd, self.height)
        rows = {r["source"]: r for r in a["anova"]}
        self.assertAlmostEqual(rows["Perlakuan"]["ss"], 122.0, places=6)
        self.assertAlmostEqual(rows["Kelompok"]["ss"], 2.6667, places=3)
        self.assertAlmostEqual(rows["Galat"]["ss"], 3.3333, places=3)
        self.assertEqual(rows["Galat"]["df"], 4)
        self.assertAlmostEqual(rows["Perlakuan"]["f"], 73.2, places=1)
        self.assertTrue(rows["Perlakuan"]["sig"])
        self.assertEqual([r["letter"] for r in a["rows"]], ["c", "b", "a"])
        self.assertEqual([round(r["mean"], 2) for r in a["rows"]], [11.0, 15.0, 20.0])

    def test_dmrt_groups_close_means(self):
        letters = trials.dmrt_letters({"A": 20.0, "B": 19.6, "C": 15.0}, mse=0.8333, df_error=4, reps=3)
        self.assertEqual(letters, {"A": "a", "B": "a", "C": "b"})

    def test_f_distribution(self):
        self.assertAlmostEqual(trials.f_pvalue(4.965, 1, 10), 0.05, places=3)
        self.assertAlmostEqual(trials.f_pvalue(3.493, 2, 20), 0.05, places=3)

    def test_blank_means_not_measured_and_anova_waits_for_all_plots(self):
        t = self.one_factor(samples=2)
        rnd = trials.start_round(t, self.worker, observed_on=timezone.localdate(), variables=[self.height, self.leaves])
        plot = trials.plots_of(t)[0]
        trials.save_observations(rnd, plot, 1, {self.height: "12,5", self.leaves: ""}, self.worker)
        trials.save_observations(rnd, plot, 2, {self.height: "13,5"}, self.worker)
        self.assertEqual(Observation.objects.filter(round=rnd, variable=self.leaves).count(), 0)
        self.assertEqual(trials.plot_means(rnd, self.height)[plot.pk], 13.0)
        self.assertIn("semua petak", trials.analyse(t, rnd, self.height)["note"])

    def test_correction_rules(self):
        t = self.one_factor()
        rnd = trials.start_round(t, self.worker, observed_on=timezone.localdate(), variables=[self.height])
        plot = trials.plots_of(t)[0]
        trials.save_observations(rnd, plot, 1, {self.height: "10"}, self.worker)
        trials.save_observations(rnd, plot, 1, {self.height: "11"}, self.worker)  # own entry, same day
        with self.assertRaises(PermissionDenied):
            trials.save_observations(rnd, plot, 1, {self.height: "12"}, self.other)
        with self.assertRaises(ValidationError):
            trials.save_observations(rnd, plot, 1, {self.height: "12"}, self.manager)  # needs a reason
        trials.save_observations(rnd, plot, 1, {self.height: "12"}, self.manager, reason="salah baca penggaris")
        self.assertEqual(Observation.objects.get(round=rnd, plot=plot).value, D("12"))
        self.assertEqual(AuditLog.objects.get(action="OBSERVATION_EDIT").reason, "salah baca penggaris")

    def test_pages_entry_and_csv(self):
        t = self.one_factor(samples=2)
        self.client.force_login(self.worker)
        resp = self.client.post(reverse("farm:trial_detail", args=[t.pk]),
                                {"observed_on": timezone.localdate().isoformat(), "variables": [self.height.pk]})
        rnd = t.rounds.get()
        self.assertRedirects(resp, reverse("farm:trial_entry", args=[t.pk, rnd.pk]))
        first = trials.plots_of(t)[0]
        resp = self.client.post(reverse("farm:trial_entry", args=[t.pk, rnd.pk]),
                                {"plot": first.pk, "sample": 1, f"v{self.height.pk}": "21,5", "go": "next"})
        self.assertIn(f"plot={first.pk}&sample=2", resp["Location"])
        body = self.client.get(reverse("farm:trial_csv", args=[t.pk])).content
        self.assertTrue(body.startswith(codecs.BOM_UTF8))
        csv = body.decode("utf-8-sig")
        self.assertIn("Tinggi tanaman", csv)
        self.assertIn(first.code, csv)
        # Machine format for R/SAS/SPSS even for an Indonesian user, and the button says so.
        self.assertTrue(csv.startswith("tanggal,hst,mst,petak,"))
        self.assertIn(",21.5", csv)
        set_user_language(self.worker, "en")
        self.assertEqual(self.client.get(reverse("farm:trial_csv", args=[t.pk])).content, body)  # same for English
        self.assertContains(self.client.get(reverse("farm:trial_detail", args=[t.pk])),
                            "For R, SAS and SPSS: comma separators, decimal point.")
        for tab in ("ringkasan", "data", "grafik", "foto"):
            self.assertEqual(self.client.get(reverse("farm:trial_detail", args=[t.pk]), {"tab": tab}).status_code, 200)
        self.assertContains(self.client.get(reverse("farm:activities"), {"tab": "pengukuran"}), "Paranet")


class TrialFigureTests(TestCase):
    """The figure and the letters follow the ANOVA: export file name."""

    def setUp(self):
        make_research()
        self.manager = user("mgr", ROLE_MANAGER)
        self.worker = user("wrk", ROLE_WORKER)
        trials.ensure_observation_variables()
        self.height = ObservationVariable.objects.get(name="Tinggi tanaman")
        el = FarmElement.objects.create(name="Blok A", element_type="OPEN_FIELD", area_m2=D("300"))
        variety = Variety.objects.create(name="Cabai Bonita", crop="Cabai")
        self.cycle = CropCycle.objects.create(element=el, variety=variety,
                                              planting_start_date=timezone.localdate() - timedelta(days=30))

    def two_factor(self, table):
        t = trials.create_trial(self.cycle, self.manager, title="Uji A: varietas x naungan", design="RAK", replicates=3,
                                samples_per_plot=1, variables=[self.height],
                                factor_a=("Varietas", "V", trials.parse_levels("Bonita\nLokal")),
                                factor_b=("Naungan", "N", trials.parse_levels("25%\n50%")))
        rnd = trials.start_round(t, self.worker, observed_on=timezone.localdate(), variables=[self.height])
        for p in trials.plots_of(t):
            trials.save_observations(rnd, p, 1, {self.height: D(str(table[p.treatment.code][p.replicate - 1]))},
                                     self.worker)
        return t, rnd

    def test_no_interaction_gives_main_effect_panels_with_own_letters(self):
        t, rnd = self.two_factor({"V1N1": [10, 12, 11], "V1N2": [15, 14, 16], "V2N1": [21, 20, 22], "V2N2": [24, 26, 25]})
        a = trials.analyse(t, rnd, self.height)
        self.assertFalse(a["combined"])
        self.assertFalse(a["treatment_letters"])
        self.assertTrue(all(r["letter"] == "" for r in a["rows"]))  # no letters on combinations
        varietas, naungan = a["main"]
        self.assertEqual([round(r["mean"], 2) for r in varietas["rows"]], [13.0, 23.0])
        self.assertEqual([r["letter"] for r in varietas["rows"]], ["b", "a"])
        self.assertEqual([r["letter"] for r in naungan["rows"]], ["b", "a"])
        fig = trials.figure(t, rnd, self.height)
        self.assertEqual(fig["layout"], "main")
        self.assertEqual([p["title"] for p in fig["panels"]], ["Varietas", "Naungan"])
        bonita = fig["panels"][0]["bars"][0]
        self.assertEqual((bonita["a"], bonita["b"], bonita["n"]), (0, None, 6))
        self.assertAlmostEqual(bonita["se"], bonita["sd"] / 6 ** 0.5, places=3)  # SE = SD / sqrt(n)
        self.assertEqual(fig["panels"][1]["bars"][1]["b"], 1)
        best = trials.overview(t)["findings"][0]["best"]
        self.assertEqual([b["name"] for b in best], ["Lokal", "50%"])

    def test_significant_interaction_gives_grouped_bars(self):
        t, rnd = self.two_factor({"V1N1": [10, 12, 11], "V1N2": [11, 10, 12], "V2N1": [10, 11, 12], "V2N2": [30, 32, 31]})
        a = trials.analyse(t, rnd, self.height)
        self.assertTrue(a["combined"])
        fig = trials.figure(t, rnd, self.height)
        self.assertEqual(fig["layout"], "grouped")
        panel = fig["panels"][0]
        self.assertEqual(panel["groups"], ["Bonita", "Lokal"])
        top = max(panel["bars"], key=lambda b: b["mean"])
        self.assertEqual((top["a"], top["b"], top["letter"]), (1, 1, "a"))
        self.assertEqual([b["name"] for b in trials.overview(t)["findings"][0]["best"]], ["V2N2"])

    def test_no_letters_without_a_significant_f(self):
        t = trials.create_trial(self.cycle, self.manager, title="Paranet", design="RAK", replicates=3, samples_per_plot=1,
                                variables=[self.height],
                                factor_a=("Naungan", "N", [("25%", None), ("50%", None), ("75%", None)]))
        rnd = trials.start_round(t, self.worker, observed_on=timezone.localdate(), variables=[self.height])
        table = {1: [10, 14, 12], 2: [13, 10, 12], 3: [11, 13, 12]}
        for p in trials.plots_of(t):
            trials.save_observations(rnd, p, 1, {self.height: D(str(table[p.treatment.order][p.replicate - 1]))},
                                     self.worker)
        a = trials.analyse(t, rnd, self.height)
        self.assertFalse(next(r for r in a["anova"] if r["source"] == "Perlakuan")["sig"])
        self.assertEqual([r["letter"] for r in a["rows"]], ["", "", ""])
        self.assertEqual(trials.figure(t, rnd, self.height)["layout"], "flat")
        self.assertEqual(trials.overview(t)["findings"][0]["best"], [])

    def test_series_and_file_name(self):
        t, rnd = self.two_factor({"V1N1": [10, 12, 11], "V1N2": [15, 14, 16], "V2N1": [21, 20, 22], "V2N2": [24, 26, 25]})
        s = trials.series(t, self.height)
        self.assertEqual(s["file"], f"{t.cycle.element.farm.code}-trialA-tinggi")
        self.assertEqual(s["axis"], "Tinggi tanaman (cm)")
        self.assertEqual([(d["label"], d["a"], d["b"]) for d in s["datasets"]],
                         [("V1N1", 0, 0), ("V1N2", 0, 1), ("V2N1", 1, 0), ("V2N2", 1, 1)])
        self.assertEqual(len(s["figures"]), 1)

    def test_grafik_and_data_pages_render(self):
        t, rnd = self.two_factor({"V1N1": [10, 12, 11], "V1N2": [15, 14, 16], "V2N1": [21, 20, 22], "V2N2": [24, 26, 25]})
        self.client.force_login(self.worker)
        html = self.client.get(reverse("farm:trial_detail", args=[t.pk]) + "?tab=grafik").content.decode()
        self.assertIn("trialfig.js", html)
        self.assertIn("Unduh gambar", html)
        html = self.client.get(reverse("farm:trial_detail", args=[t.pk]) + "?tab=data").content.decode()
        self.assertIn("rata-rata tiap faktor utama", html)
        self.assertIn("&lt; 0,0001", html)  # p below 0.0001 never prints as 0,0000


class PValueFilterTests(TestCase):
    def test_small_p_reads_less_than(self):
        from django.utils import translation

        from farm.templatetags.gotani import pvalue

        with translation.override("id"):
            self.assertEqual(pvalue(0.00000012), "< 0,0001")
            self.assertEqual(pvalue(0.1219), "0,1219")
            self.assertEqual(pvalue(None), "")
