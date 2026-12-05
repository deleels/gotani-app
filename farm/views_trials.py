"""Percobaan screens: setup, trial page (Ringkasan · Data · Grafik · Foto), one-plant entry, CSV."""

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _, gettext_lazy as _l
from django.views import View

from core.csvexport import csv_response
from core.forms import DateInput

from . import trials
from .access import FARM_ROLES, FINANCE_ROLES, RoleRequiredMixin
from .forms import StyledForm
from .models import CropCycle, ObservationRound, ObservationVariable, PlotPhoto, Trial, TrialPlot
from .views_common import error_text


class TrialForm(StyledForm):
    title = forms.CharField(label=_l("Judul percobaan"), max_length=120)
    design = forms.ChoiceField(label=_l("Rancangan"), choices=Trial.Design.choices, initial=Trial.Design.RAK,
                               help_text=_l("RAK: ulangan menjadi kelompok (umum di lapangan). RAL: petak seragam, misalnya di rumah kaca."))
    replicates = forms.IntegerField(label=_l("Ulangan"), min_value=1, max_value=10, initial=3)
    samples_per_plot = forms.IntegerField(label=_l("Tanaman contoh per petak"), min_value=1, max_value=20, initial=5)
    factor_a_name = forms.CharField(label=_l("Faktor 1: nama"), max_length=60, initial=_l("Perlakuan"))
    factor_a_code = forms.CharField(label=_l("Faktor 1: kode"), max_length=3, initial="P",
                                    help_text=_l("1 sampai 3 huruf; taraf menjadi P1, P2 ..."))
    factor_a_levels = forms.CharField(label=_l("Faktor 1: taraf"), widget=forms.Textarea(attrs={"rows": 4}),
                                      help_text=_l("Satu taraf per baris. Tambahkan | nama varietas bila taraf adalah varietas."))
    factor_b_name = forms.CharField(label=_l("Faktor 2: nama (opsional)"), max_length=60, required=False)
    factor_b_code = forms.CharField(label=_l("Faktor 2: kode"), max_length=3, required=False)
    factor_b_levels = forms.CharField(label=_l("Faktor 2: taraf"), widget=forms.Textarea(attrs={"rows": 3}), required=False)
    variables = forms.ModelMultipleChoiceField(label=_l("Variabel pengukuran"), queryset=ObservationVariable.objects.filter(is_active=True),
                                               widget=forms.CheckboxSelectMultiple)


class RoundForm(forms.Form):
    observed_on = forms.DateField(label=_l("Tanggal pengukuran"), initial=timezone.localdate,
                                  widget=DateInput(attrs={"type": "date", "class": "app-field"}))

    def __init__(self, *args, trial=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["variables"] = forms.ModelMultipleChoiceField(
            label=_l("Variabel kali ini"), queryset=trial.variables.all(), widget=forms.CheckboxSelectMultiple,
            initial=list(trial.variables.values_list("pk", flat=True)))


class VariableForm(StyledForm):
    name = forms.CharField(label=_l("Nama variabel"), max_length=60)
    unit = forms.CharField(label=_l("Satuan"), max_length=20, required=False)
    kind = forms.ChoiceField(label=_l("Jenis"), choices=ObservationVariable.Kind.choices)


class TrialListView(RoleRequiredMixin, View):
    """Every trial of the farm: running ones first with their latest round and significant results."""

    allowed_roles = FARM_ROLES
    template_name = "farm/trials.html"
    TABS = [("berjalan", _l("Berjalan")), ("selesai", _l("Selesai"))]

    def get(self, request):
        tab = request.GET.get("tab", "berjalan")
        tab = tab if tab in dict(self.TABS) else "berjalan"
        qs = Trial.objects.select_related("cycle__element", "cycle__variety").filter(cycle__is_active=(tab == "berjalan"))
        cards = [trials.overview(t) for t in qs.order_by("-cycle__planting_start_date", "-id")]
        cycles = CropCycle.objects.filter(is_active=True, trial__isnull=True).select_related("element", "variety")
        return render(request, self.template_name, {"cards": cards, "tab": tab, "tabs": self.TABS,
                                                    "free_cycles": cycles.order_by("element__name", "id")})


class TrialCreateView(RoleRequiredMixin, View):
    allowed_roles = FINANCE_ROLES
    template_name = "farm/trial_form.html"

    def dispatch(self, request, *args, **kwargs):
        self.cycle = get_object_or_404(CropCycle.objects.select_related("element", "variety"), pk=kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, pk):
        trials.ensure_observation_variables()
        return render(request, self.template_name, {"form": TrialForm(), "cycle": self.cycle})

    def post(self, request, pk):
        form = TrialForm(request.POST)
        if form.is_valid():
            d = form.cleaned_data
            try:
                factor_a = (d["factor_a_name"], d["factor_a_code"], trials.parse_levels(d["factor_a_levels"]))
                factor_b = None
                if d["factor_b_name"] or d["factor_b_levels"]:
                    factor_b = (d["factor_b_name"], d["factor_b_code"], trials.parse_levels(d["factor_b_levels"]))
                trial = trials.create_trial(self.cycle, request.user, title=d["title"], design=d["design"],
                                            replicates=d["replicates"], samples_per_plot=d["samples_per_plot"],
                                            factor_a=factor_a, factor_b=factor_b, variables=d["variables"])
            except ValidationError as exc:
                form.add_error(None, error_text(exc))
            else:
                messages.success(request, _("Percobaan dibuat dengan %(n)s petak. Tulis kode petak di patok lapangan.") % {"n": trial.replicates * trial.treatments.count()})
                return redirect("farm:trial_detail", pk=trial.pk)
        return render(request, self.template_name, {"form": form, "cycle": self.cycle}, status=400)


class TrialDetailView(RoleRequiredMixin, View):
    allowed_roles = FARM_ROLES
    template_name = "farm/trial_detail.html"
    TABS = [("ringkasan", _l("Ringkasan")), ("data", _l("Data")), ("grafik", _l("Grafik")), ("foto", _l("Foto"))]

    def dispatch(self, request, *args, **kwargs):
        self.trial = get_object_or_404(Trial.objects.select_related("cycle__element", "cycle__variety"), pk=kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def context(self, request, round_form=None):
        trial = self.trial
        tab = request.GET.get("tab", "ringkasan")
        tab = tab if tab in dict(self.TABS) else "ringkasan"
        rounds = list(trial.rounds.prefetch_related("variables").order_by("-observed_on", "-id"))
        variables = list(trial.variables.all())
        ctx = {"trial": trial, "tab": tab, "tabs": self.TABS, "rounds": rounds, "variables": variables,
               "treatments": list(trial.treatments.select_related("level_a__variety", "level_b__variety")),
               "factors": list(trial.factors.prefetch_related("levels")), "plots": trials.plots_of(trial),
               "round_form": round_form or RoundForm(trial=trial)}
        if tab == "ringkasan":
            ctx["o"] = trials.overview(trial)
        if tab in ("data", "grafik"):
            var_id = request.GET.get("var")
            variable = next((v for v in variables if str(v.pk) == var_id), variables[0] if variables else None)
            ctx["variable"] = variable
        if tab == "data" and ctx.get("variable"):
            ctx["analyses"] = [{"round": r, "a": trials.analyse(trial, r, ctx["variable"])}
                               for r in rounds if ctx["variable"] in set(r.variables.all())]
        if tab == "grafik" and ctx.get("variable"):
            ctx["series"] = trials.series(trial, ctx["variable"])
        if tab == "foto":
            photos = {}
            for ph in PlotPhoto.objects.filter(round__trial=trial).select_related("plot__treatment", "round"):
                photos.setdefault(ph.round_id, {}).setdefault(ph.plot.treatment_id, []).append(ph)
            ctx["photo_rounds"] = [{"round": r, "by_t": [(t, photos.get(r.pk, {}).get(t.pk, [])) for t in ctx["treatments"]]}
                                   for r in rounds if photos.get(r.pk)]
        return ctx

    def get(self, request, pk):
        return render(request, self.template_name, self.context(request))

    def post(self, request, pk):
        form = RoundForm(request.POST, trial=self.trial)
        if form.is_valid():
            try:
                rnd = trials.start_round(self.trial, request.user, observed_on=form.cleaned_data["observed_on"],
                                         variables=form.cleaned_data["variables"])
            except ValidationError as exc:
                form.add_error(None, error_text(exc))
            else:
                return redirect("farm:trial_entry", pk=self.trial.pk, round_pk=rnd.pk)
        return render(request, self.template_name, self.context(request, form), status=400)


class TrialEntryView(RoleRequiredMixin, View):
    """One sample plant at a time, then "Tanaman berikutnya"; photos per plot (up to 3 per round)."""

    allowed_roles = FARM_ROLES
    template_name = "farm/trial_entry.html"

    def dispatch(self, request, *args, **kwargs):
        self.trial = get_object_or_404(Trial.objects.select_related("cycle__element", "cycle__variety"), pk=kwargs["pk"])
        self.round = get_object_or_404(ObservationRound, pk=kwargs["round_pk"], trial=self.trial)
        return super().dispatch(request, *args, **kwargs)

    def cell(self, request):
        plots = trials.plots_of(self.trial)
        plot = next((p for p in plots if str(p.pk) == (request.GET.get("plot") or request.POST.get("plot"))), plots[0])
        try:
            sample = max(1, min(int(request.GET.get("sample") or request.POST.get("sample") or 1), self.trial.samples_per_plot))
        except ValueError:
            sample = 1
        return plots, plot, sample

    def render_page(self, request, plots, plot, sample, errors=None, status=200):
        from .models import Observation

        variables = list(self.round.variables.all())
        values = {o.variable_id: o for o in Observation.objects.filter(round=self.round, plot=plot, sample=sample)}
        done = set(Observation.objects.filter(round=self.round).values_list("plot_id", "sample").distinct())
        filled, per = len(done), self.trial.samples_per_plot
        # Fill state per plot and per sample, so a skipped plant is easy to find; the first empty one is offered.
        for p in plots:
            n = sum(1 for s in range(1, per + 1) if (p.pk, s) in done)
            p.fill = "full" if n == per else ("part" if n else "empty")
        sample_cells = [{"n": s, "done": (plot.pk, s) in done} for s in range(1, per + 1)]
        next_empty = next(((p, s) for p in plots for s in range(1, per + 1) if (p.pk, s) not in done), None)
        return render(request, self.template_name, {
            "trial": self.trial, "round": self.round, "plot": plot, "plots": plots, "sample": sample,
            "fields": [(v, values.get(v.pk)) for v in variables], "errors": errors or [],
            "photos": PlotPhoto.objects.filter(round=self.round, plot=plot), "max_photos": trials.MAX_PHOTOS_PER_PLOT,
            "progress": {"done": filled, "all": len(plots) * per,
                         "pct": round(filled * 100 / (len(plots) * per)) if plots else 0},
            "samples": sample_cells, "next_empty": next_empty,
            "has_existing": bool(values),
        }, status=status)

    def get(self, request, pk, round_pk):
        plots, plot, sample = self.cell(request)
        return self.render_page(request, plots, plot, sample)

    def post(self, request, pk, round_pk):
        plots, plot, sample = self.cell(request)
        values = {v: request.POST.get(f"v{v.pk}", "") for v in self.round.variables.all()}
        try:
            trials.save_observations(self.round, plot, sample, values, request.user, reason=request.POST.get("reason", ""))
            for f in request.FILES.getlist("photos")[:trials.MAX_PHOTOS_PER_PLOT]:
                trials.add_photo(self.round, plot, f, request.user)
        except (ValidationError, PermissionDenied) as exc:
            msgs = exc.messages if isinstance(exc, ValidationError) else [str(exc) or _("Tidak diizinkan.")]
            return self.render_page(request, plots, plot, sample, errors=msgs, status=400)
        nxt = trials.next_cell(self.trial, plot, sample) if request.POST.get("go") != "stay" else (plot, sample)
        base = reverse("farm:trial_entry", args=[self.trial.pk, self.round.pk])
        if nxt is None:
            messages.success(request, _("Pengukuran selesai untuk semua petak."))
            return redirect(reverse("farm:trial_detail", args=[self.trial.pk]) + "?tab=data")
        return redirect(f"{base}?plot={nxt[0].pk}&sample={nxt[1]}")


class TrialCsvView(RoleRequiredMixin, View):
    allowed_roles = FARM_ROLES

    def get(self, request, pk):
        trial = get_object_or_404(Trial, pk=pk)
        # Machine format (`,` and `1.5`, long) for R, SAS and SPSS, whatever the user's language.
        return csv_response(f"pengukuran-percobaan-{trial.pk}.csv", [trials.CSV_HEADER] + trials.csv_rows(trial),
                            machine=True)


class VariablesView(RoleRequiredMixin, View):
    """The farm's observation variable library."""

    allowed_roles = FARM_ROLES
    post_roles = FINANCE_ROLES
    template_name = "farm/trial_variables.html"

    def get(self, request):
        trials.ensure_observation_variables()
        return render(request, self.template_name, {"variables": ObservationVariable.objects.all(), "form": VariableForm()})

    def post(self, request):
        form = VariableForm(request.POST)
        if form.is_valid():
            try:
                trials.add_variable(**form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, error_text(exc))
            else:
                messages.success(request, _("Variabel ditambahkan."))
                return redirect(request.POST.get("next") or "farm:trial_variables")
        return render(request, self.template_name, {"variables": ObservationVariable.objects.all(), "form": form}, status=400)
