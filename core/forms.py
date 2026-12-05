from django.utils.translation import gettext as _, gettext_lazy as _l
from django import forms
from django.conf import settings

from farm.bootstrap import ROLES

from .models import FarmProfile

INPUT = "app-field"  # Design-system field (gotani.css)
ROLE_CHOICES = [(r, r) for r in ROLES]


class DateInput(forms.DateInput):
    """A native date input always gets an ISO value: the Indonesian DATE_INPUT_FORMATS[0] is d-m-Y, which the browser
    and the date picker cannot read, so a prefilled "today" fell back to 1 January."""
    input_type = "date"

    def __init__(self, attrs=None, format=None):
        attrs = {k: v for k, v in (attrs or {}).items() if k != "type"}
        super().__init__(attrs=attrs, format="%Y-%m-%d")


def select_prompts():
    """Prompt for an empty required select, by field name; anything else reads "Pilih…"."""
    return {
        "cycle": _("Pilih siklus…"), "element": _("Pilih lingkungan…"), "variety": _("Pilih varietas…"),
        "input_item": _("Pilih saprodi…"), "item": _("Pilih saprodi…"), "category": _("Pilih kategori…"),
        "lot": _("Pilih lot…"), "buyer": _("Pilih pembeli…"), "invoice": _("Pilih invoice…"),
        "product": _("Pilih produk…"), "role": _("Pilih peran…"),
    }


def apply_select_prompts(form):
    """(supersedes the blank first option): a required select starts on a prompt that names what to
 pick ("Pilih siklus…"); an optional one offers "Tidak ada" as a real choice."""
    prompts = None
    for name, field in form.fields.items():
        if isinstance(field.widget, (forms.RadioSelect, forms.CheckboxSelectMultiple, forms.HiddenInput)):
            continue
        if isinstance(field, forms.ModelChoiceField) and not isinstance(field, forms.ModelMultipleChoiceField):
            if field.empty_label is None:
                continue
            if getattr(field, "prompt_auto", False) or field.empty_label in ("", "---------", "- Select an option -"):
                prompts = prompts or select_prompts()
                field.empty_label = prompts.get(name, _("Pilih…")) if field.required else _("Tidak ada")
                field.prompt_auto = True  # a later call (after `required` changed) may rewrite it
        elif isinstance(field, forms.ChoiceField) and not isinstance(field, forms.MultipleChoiceField):
            choices = list(field.choices)
            if choices and choices[0][0] == "" and (getattr(field, "prompt_auto", False) or str(choices[0][1]) in ("", "-", "---------")):
                prompts = prompts or select_prompts()
                label = prompts.get(name, _("Pilih…")) if field.required else _("Tidak ada")
                field.choices = [("", label)] + choices[1:]
                field.prompt_auto = True


class StyledMixin:
    """`show_when = {"field": "other=A|B"}`: the field's row shows only while `other` has one of the values
    (forms.js hides and disables it otherwise, so it is not submitted)."""

    show_when: dict = {}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, cond in self.show_when.items():
            if name in self.fields:
                self.fields[name].show_when = cond
        apply_select_prompts(self)
        for field in self.fields.values():
            if not isinstance(field.widget, (forms.CheckboxInput, forms.ClearableFileInput, forms.RadioSelect, forms.CheckboxSelectMultiple)):
                field.widget.attrs.setdefault("class", INPUT)


class StaffCreateForm(StyledMixin, forms.Form):
    username = forms.CharField(label=_l("Nama pengguna"), max_length=150)
    full_name = forms.CharField(label=_l("Nama lengkap"), max_length=150, required=False)
    role = forms.ChoiceField(label=_l("Peran"), choices=ROLE_CHOICES,
                             help_text=_l("Akun baru memakai sandi sementara bersama dan wajib menggantinya saat pertama masuk."))


class FarmKindBetaMixin:
    """The Riset choice of a form's `kind` radio carries the Beta pill (_form_fields.html reads beta_choice)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kind"].beta_choice = FarmProfile.Kind.RESEARCH


class FarmProfileForm(FarmKindBetaMixin, StyledMixin, forms.ModelForm):
    class Meta:
        model = FarmProfile
        fields = ["name", "address", "phone", "latitude", "longitude", "logo", "kind"]
        widgets = {"kind": forms.RadioSelect}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kind"].required = False  # Left out = unchanged

    def clean_kind(self):
        return self.cleaned_data.get("kind") or self.instance.kind


class OwnProfileForm(StyledMixin, forms.Form):
    first_name = forms.CharField(label=_l("Nama depan"), max_length=150)
    last_name = forms.CharField(label=_l("Nama belakang"), max_length=150, required=False)
    language = forms.ChoiceField(label=_l("Bahasa"), choices=settings.LANGUAGES, widget=forms.RadioSelect)


class ScaleCertificateForm(forms.Form):
    name = forms.CharField(label=_l("Timbangan"), max_length=80)
    tera_date = forms.DateField(label=_l("Tanggal tera"), widget=DateInput(attrs={"type": "date", "class": "app-field"}))
    valid_until = forms.DateField(label=_l("Berlaku sampai"), widget=DateInput(attrs={"type": "date", "class": "app-field"}))
    notes = forms.CharField(label=_l("Catatan (opsional)"), max_length=200, required=False)


class FarmCreateForm(FarmKindBetaMixin, forms.Form):
    name = forms.CharField(label=_l("Nama kebun"), max_length=120)
    code = forms.CharField(label=_l("Kode"), max_length=6, help_text=_l("2 sampai 6 huruf besar atau angka; muncul di nomor order dan invoice (KBT-20261122-0001). Tidak bisa diubah."))
    kind = forms.ChoiceField(label=_l("Jenis kebun"), choices=[("COMMERCIAL", _l("Komersial")), ("RESEARCH", _l("Riset"))],
                             help_text=_l("Kebun riset tidak memakai Kasir, Grosir dan angka pendapatan."),
                             widget=forms.RadioSelect, initial="COMMERCIAL")
    address = forms.CharField(label=_l("Alamat (opsional)"), max_length=255, required=False)
    latitude = forms.DecimalField(label=_l("Lintang (opsional)"), max_digits=9, decimal_places=6, required=False)
    longitude = forms.DecimalField(label=_l("Bujur (opsional)"), max_digits=9, decimal_places=6, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for f in self.fields.values():
            if not isinstance(f.widget, forms.RadioSelect):
                f.widget.attrs.setdefault("class", "app-field")
