import re
from django.utils.translation import gettext_lazy as _l
from django.utils.translation import gettext as _
from django.conf import settings
from django.utils.http import url_has_allowed_host_and_scheme
from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views import View

from farm.access import RoleRequiredMixin, get_roles
from farm.bootstrap import ROLE_MANAGER, ROLE_OWNER, ROLES
from farm.views_common import error_text

from . import services
from .models import AuditLog
from .forms import FarmProfileForm, OwnProfileForm, StaffCreateForm
from .notifications import mark_seen, notifications_payload
from .pagination import paginate


class StaffView(RoleRequiredMixin, View):
    allowed_roles = (ROLE_OWNER,)
    template_name = "core/staff.html"

    def get_context(self, request, form=None):
        User = get_user_model()
        tab = request.GET.get("tab", "active")
        qs = services.farm_members(User.objects.prefetch_related("groups")).order_by("username")
        qs = qs.filter(is_active=(tab != "inactive"))
        q = request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(Q(username__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q))
        page = paginate(request, qs)
        for u in page.object_list:
            u.role = services.user_role(u)
        all_users = services.farm_members(User.objects.all())
        return {
            "page": page, "tab": tab, "q": q, "roles_list": ROLES,
            "form": form or StaffCreateForm(), "sheet_open": form is not None and form.errors,
            "stats": {
                "active": all_users.filter(is_active=True).count(),
                "inactive": all_users.filter(is_active=False).count(),
                "pending": all_users.filter(profile__must_change_password=True, is_active=True).count(),
            },
        }

    def get(self, request):
        return render(request, self.template_name, self.get_context(request))

    def post(self, request):
        form = StaffCreateForm(request.POST)
        if form.is_valid():
            try:
                user = services.create_staff_user(request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, error_text(exc))
            else:
                messages.success(request, _("Akun %(username)s dibuat. Berikan kata sandi sementara kepadanya.") % {"username": user.username},
                                 extra_tags="temp-pw")
                return redirect("core:staff")
        return render(request, self.template_name, self.get_context(request, form), status=400)


class StaffActionView(RoleRequiredMixin, View):
    allowed_roles = (ROLE_OWNER,)
    http_method_names = ["post"]

    def post(self, request, pk, action):
        user = get_object_or_404(get_user_model(), pk=pk)
        tags = ""
        try:
            if action == "role":
                services.set_staff_role(request.user, user, request.POST.get("role"))
                msg = _("Peran %(user)s diperbarui.") % {"user": user.username}
            elif action in ("activate", "deactivate"):
                services.set_staff_active(request.user, user, action == "activate")
                msg = (_("Akun %(user)s diaktifkan.") if action == "activate" else _("Akun %(user)s dinonaktifkan.")) % {"user": user.username}
            elif action == "erase":
                services.erase_staff_contact(request.user, user)
                msg = _("Data kontak %(user)s dihapus.") % {"user": user.username}
            elif action == "password":
                services.reset_staff_password(request.user, user)
                msg = _("Kata sandi sementara %(user)s diatur ulang.") % {"user": user.username}
                tags = "temp-pw"
            else:
                raise ValidationError(_("Aksi tidak dikenal."))
        except ValidationError as exc:
            messages.error(request, error_text(exc))
        else:
            messages.success(request, msg, extra_tags=tags)
        return redirect(request.POST.get("next") or reverse("core:staff"))


class SettingsView(RoleRequiredMixin, View):
    allowed_roles = (ROLE_OWNER,)
    template_name = "core/settings.html"

    TABS = (("profil", _l("Profil kebun")), ("varietas", _l("Varietas")), ("rekening", _l("Rekening pembayaran")),
            ("tera", _l("Tera timbangan")), ("satelit", _l("Satelit")), ("kebun", _l("Status kebun")))

    def get(self, request):
        tab = request.GET.get("tab")
        tab = tab if tab in dict(self.TABS) else "profil"
        return render(request, self.template_name, self.context(FarmProfileForm(instance=services.get_farm_profile()), tab))

    def context(self, form, tab="profil"):
        from farm.models import Variety
        from invoicing.models import PaymentAccount

        from .forms import ScaleCertificateForm
        from .models import ScaleCertificate

        return {"form": form, "tab": tab, "tabs": self.TABS, "varieties": Variety.objects.all(),
                "payment_accounts": PaymentAccount.objects.filter(is_active=True),
                "scales": ScaleCertificate.objects.all(), "scale_form": ScaleCertificateForm(),
                "today": timezone.localdate(), "agro": self.agro_status(), "money_records": services.farm_money_records(services.get_farm_profile()),
                "inactive_farms": [f for f in services.user_farms(self.request.user, include_inactive=True) if not f.is_active]}

    @staticmethod
    def agro_status():
        own = services.get_farm_profile().agro_api_key
        return {"own": own, "masked": "••••" + own[-4:] if own else "", "server": bool(settings.AGRO_API_KEY)}

    def post(self, request):
        profile = services.get_farm_profile()
        form = FarmProfileForm(request.POST, request.FILES, instance=profile)
        if form.is_valid():
            try:
                services.update_farm_profile(request.user, **{f: form.cleaned_data[f] for f in form.Meta.fields})
            except ValidationError as exc:
                form.add_error(None, error_text(exc))
            else:
                messages.success(request, _("Profil kebun disimpan."))
                return redirect("core:settings")
        return render(request, self.template_name, self.context(form), status=400)


class AgroKeyView(RoleRequiredMixin, View):
    """Pengaturan → Satelit: save or remove the farm's Agromonitoring key, then one test call."""

    allowed_roles = (ROLE_OWNER,)
    http_method_names = ["post"]

    def post(self, request):
        from geo import services as geo

        key = "" if "remove" in request.POST else request.POST.get("agro_api_key", "")
        try:
            services.set_agro_key(request.user, key)
        except ValidationError as exc:
            messages.error(request, error_text(exc))
        else:
            if not key.strip():
                messages.success(request, _("Kunci Agromonitoring dihapus."))
            else:
                result = geo.check_agro_key(key.strip())
                if result == geo.AGRO_KEY_OK:
                    messages.success(request, _("Kunci disimpan dan diterima Agromonitoring."))
                elif result == geo.AGRO_KEY_REJECTED:
                    messages.warning(request, _("Kunci disimpan, tetapi Agromonitoring menolaknya. Kunci baru bisa butuh "
                                                "beberapa jam sampai aktif; periksa lagi nanti."))
                else:
                    messages.warning(request, _("Kunci disimpan. Agromonitoring tidak bisa dihubungi untuk mengeceknya sekarang."))
        return redirect(reverse("core:settings") + "?tab=satelit")


class FarmPickView(View):
    """Switch the active farm (sidebar switcher and the "Pilih kebun" page)."""

    def get(self, request):
        from django.contrib.auth.views import redirect_to_login

        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        farms = list(services.user_farms(request.user))
        q = request.GET.get("q", "").strip()
        if q:
            farms = [f for f in farms if q.lower() in f.name.lower() or q.lower() in f.code.lower()]
        roles = dict(request.user.memberships.values_list("farm_id", "role"))
        for f in farms:
            f.my_role = "OWNER" if request.user.is_superuser else roles.get(f.pk, services.user_role(request.user))
        last = getattr(services.get_user_profile(request.user), "last_farm_id", None)
        return render(request, "core/farm_pick.html", {"farms": farms, "q": q, "last_farm_id": last,
                                                       "next": request.GET.get("next", "")})

    def post(self, request):
        from .models import Farm

        if not request.user.is_authenticated:
            return redirect("login")
        farm = get_object_or_404(Farm, pk=request.POST.get("farm"))
        services.enter_farm(request, farm)
        nxt = request.POST.get("next") or ""
        if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}) or not nxt:
            nxt = reverse("home")
        messages.success(request, _("Sekarang di %(farm)s.") % {"farm": farm.name})
        return redirect(nxt)


class FarmCreateView(View):
    """"Tambah kebun" for any OWNER; the creator becomes its OWNER and lands in it."""

    template_name = "core/farm_create.html"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect("login")
        if not services.can_add_farm(request.user):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        from .forms import FarmCreateForm

        return render(request, self.template_name, {"form": FarmCreateForm()})

    def post(self, request):
        from .forms import FarmCreateForm

        form = FarmCreateForm(request.POST)
        if form.is_valid():
            try:
                farm = services.create_farm(request.user, **form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, error_text(exc))
            else:
                services.enter_farm(request, farm)
                messages.success(request, _("Kebun %(farm)s dibuat. Lengkapi profilnya di sini.") % {"farm": farm.name})
                return redirect("core:settings")
        return render(request, self.template_name, {"form": form}, status=400)


class FarmLifecycleView(RoleRequiredMixin, View):
    """Deactivate, reactivate or delete a farm (its OWNER)."""

    allowed_roles = (ROLE_OWNER,)
    http_method_names = ["post"]

    def post(self, request, pk, action):
        from .models import Farm

        farm = get_object_or_404(Farm, pk=pk)
        try:
            if action == "deactivate":
                services.set_farm_active(request.user, farm, False)
                messages.success(request, _("Kebun %(farm)s dinonaktifkan.") % {"farm": farm.name})
            elif action == "activate":
                services.set_farm_active(request.user, farm, True)
                messages.success(request, _("Kebun %(farm)s diaktifkan lagi.") % {"farm": farm.name})
            elif action == "delete":
                name = farm.name
                services.delete_farm(request.user, farm, typed_name=request.POST.get("confirm_name"))
                messages.success(request, _("Kebun %(farm)s dihapus.") % {"farm": name})
            else:
                raise ValidationError(_("Aksi tidak dikenal."))
        except ValidationError as exc:
            messages.error(request, error_text(exc))
            return redirect(reverse("core:settings") + "?tab=kebun")
        return redirect("home")


class ScaleCertificateView(RoleRequiredMixin, View):
    """Add or remove a scale's tera certificate (OWNER, from Pengaturan)."""

    allowed_roles = (ROLE_OWNER,)
    http_method_names = ["post"]

    def post(self, request):
        from .forms import ScaleCertificateForm
        from .models import ScaleCertificate

        if request.POST.get("delete"):
            cert = get_object_or_404(ScaleCertificate, pk=request.POST["delete"])
            services.delete_scale_certificate(request.user, cert)
            messages.success(request, _("Sertifikat tera dihapus."))
            return redirect(reverse("core:settings") + "?tab=tera")
        form = ScaleCertificateForm(request.POST)
        if not form.is_valid():
            messages.error(request, _("Isi nama timbangan, tanggal tera dan tanggal berlaku."))
            return redirect(reverse("core:settings") + "?tab=tera")
        try:
            services.add_scale_certificate(request.user, **form.cleaned_data)
        except ValidationError as exc:
            messages.error(request, error_text(exc))
        else:
            messages.success(request, _("Sertifikat tera disimpan."))
        return redirect(reverse("core:settings") + "?tab=tera")


class LoginView(auth_views.LoginView):
    """A signed-in user who opens the login page goes home instead of seeing the form again."""

    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["demo_accounts"] = services.demo_login_accounts()
        ctx["demo_password"] = settings.DEMO_PASSWORD if ctx["demo_accounts"] else ""
        return ctx


class PasswordChangeView(auth_views.PasswordChangeView):
    """One step: after an OWNER-issued temporary password the user just signed in with it, so the page
    asks only for the new password (no old-password field, no notice popup)."""

    template_name = "core/password_change.html"
    success_url = reverse_lazy("home")

    def forced(self):
        profile = getattr(self.request.user, "profile", None) if hasattr(self.request.user, "profile") else None
        return bool(profile and profile.must_change_password)

    def get_form_class(self):
        from django.contrib.auth.forms import SetPasswordForm

        return SetPasswordForm if self.forced() else super().get_form_class()

    def form_valid(self, form):
        response = super().form_valid(form)
        services.mark_password_changed(self.request.user)
        update_session_auth_hash(self.request, form.user)
        messages.success(self.request, _("Kata sandi berhasil diganti."))
        return response

    def get_form(self, form_class=None):
        # Indonesian labels regardless of the installed Django locale files.
        form = super().get_form(form_class)
        labels = {"old_password": _("Sandi lama"), "new_password1": _("Sandi baru"), "new_password2": _("Ulangi sandi baru")}
        for name, label in labels.items():
            if name in form.fields:
                form.fields[name].label = label
        if "new_password1" in form.fields:
            form.fields["new_password1"].help_text = _("Minimal 8 karakter, tidak mirip nama pengguna, tidak umum, dan tidak hanya angka.")
        if "new_password2" in form.fields:
            form.fields["new_password2"].help_text = ""
        return form

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["forced"] = self.forced()
        return ctx


class NotificationsView(View):
    """GET: live notifications as JSON (polled every 60 s); POST: mark all as seen."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"items": [], "unread": 0}, status=401)
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        return JsonResponse(notifications_payload(request.user, get_roles(request)))

    def post(self, request):
        mark_seen(request.user)
        return JsonResponse({"ok": True, "unread": 0})


class ProfileView(View):
    """Profil: any signed-in user sees their account and edits their own name."""

    template_name = "core/profile.html"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('login')}?next={request.path}")
        return super().dispatch(request, *args, **kwargs)

    def context(self, request, form=None):
        user = request.user
        lang = services.get_user_profile(user).language or settings.LANGUAGE_CODE
        return {"form": form or OwnProfileForm(initial={"first_name": user.first_name, "last_name": user.last_name,
                                                        "language": lang}),
                "role": services.user_role(user) or ("OWNER" if user.is_superuser else "-")}

    def get(self, request):
        return render(request, self.template_name, self.context(request))

    def post(self, request):
        form = OwnProfileForm(request.POST)
        if form.is_valid():
            try:
                data = dict(form.cleaned_data)
                language = data.pop("language")
                services.update_own_profile(request.user, **data)
                services.set_user_language(request.user, language)
            except ValidationError as exc:
                form.add_error(None, error_text(exc))
            else:
                messages.success(request, _("Profil disimpan."))
                return redirect("core:profile")
        return render(request, self.template_name, self.context(request, form), status=400)


class SetLanguageView(View):
    """POST language=en|id: saves it on the profile (signed in) and in the language cookie, then goes back."""

    def post(self, request):
        lang = request.POST.get("language", "")
        codes = {code for code, _name in settings.LANGUAGES}
        if lang not in codes:
            return redirect(request.POST.get("next") or "home")
        if request.user.is_authenticated:
            services.set_user_language(request.user, lang)
        nxt = request.POST.get("next") or reverse("home")
        if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            nxt = reverse("home")
        response = redirect(nxt)
        response.set_cookie(settings.LANGUAGE_COOKIE_NAME, lang, max_age=365 * 24 * 3600, samesite="Lax")
        return response


class AuditLogView(RoleRequiredMixin, View):
    """"Log aktivitas": read-only, newest first, filter by kind of change and search."""

    allowed_roles = (ROLE_OWNER, ROLE_MANAGER)
    ACTIONS = {
        "PRICE_CHANGE": _l("Harga"), "POS_STEP_CHANGE": _l("Langkah kasir"), "PKP_CHANGE": _l("Status PKP"),
        "PRODUCT_ADMIN_EDIT": _l("Produk (admin)"), "STAGE_ADVANCE": _l("Tahap maju"), "STAGE_UNDO": _l("Tahap dibatalkan"),
        "SPOILAGE_REVERSAL": _l("Susut dibatalkan"), "ALLOCATION_REMOVED": _l("Alokasi dilepas"),
        "SHIFT_CLOSE": _l("Tutup shift"), "SHIFT_REVIEW": _l("Tinjau selisih kas"), "PAYMENT_VOID": _l("Pembayaran dibatalkan"),
        "STOCK_COUNT_APPROVED": _l("Opname disetujui"), "STOCK_COUNT_REJECTED": _l("Opname ditolak"),
        "ACTIVITY_EDIT": _l("Laporan kerja diubah"), "OBSERVATION_EDIT": _l("Pengukuran diubah"),
        "CONTACT_ERASED": _l("Data kontak dihapus"), "ELEMENT_CREATE": _l("Lingkungan dibuat"),
        "ELEMENT_DELETE": _l("Lingkungan dihapus"), "ELEMENT_EDIT": _l("Lingkungan diubah"),
        "PAYMENT_ACCOUNT_EDIT": _l("Rekening pembayaran"), "SUPPLIER_EDIT": _l("Pemasok"), "VARIETY_EDIT": _l("Varietas"),
    }
    # Bookkeeping kept for the undo rules, not something a reader needs to see.
    HIDDEN = {"marks"}

    FIELDS = {"selling_price_idr": _l("harga/kg"), "pos_step_kg": _l("langkah (kg)"),
              "stage": _l("tahap"), "qty_kg": "kg", "amount_idr": _l("jumlah (Rp)"), "payment_id": _l("pembayaran #"),
              "expected_idr": _l("seharusnya (Rp)"), "counted_idr": _l("dihitung (Rp)"), "difference_idr": _l("selisih (Rp)"),
              "system_kg": _l("stok sistem (kg)"), "counted_kg": _l("stok fisik (kg)"), "written_off_kg": _l("dihapus (kg)"),
              "is_active": _l("aktif")}

    def get(self, request):
        entries = AuditLog.objects.select_related("actor")
        present = set(AuditLog.objects.values_list("action", flat=True).distinct())
        action = request.GET.get("action", "")
        if action:
            entries = entries.filter(action=action)
        q = request.GET.get("q", "").strip()
        if q:
            entries = entries.filter(Q(summary__icontains=q) | Q(reason__icontains=q) | Q(actor__username__icontains=q))
        page = paginate(request, entries)
        for e in page.object_list:
            e.action_label = self.ACTIONS.get(e.action, e.action)
            e.summary = _local_dates(e.summary)
            keys = list((e.after or {}).keys() or (e.before or {}).keys())
            e.changes = [(self.FIELDS.get(k, k), _show((e.before or {}).get(k), k), _show((e.after or {}).get(k), k))
                         for k in keys if k not in self.HIDDEN]
        # The filter offers only kinds of change that happened (a dead "Status PKP" option helps nobody).
        actions = sorted(((k, v) for k, v in self.ACTIONS.items() if k in present or k == action), key=lambda kv: str(kv[1]))
        return render(request, "core/audit_log.html", {"page": page, "q": q, "action": action, "actions": actions})


_ISO_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(?:[+-]\d{2}:\d{2}|Z)?)?\b")


def _local_dates(text):
    """Old summaries were written with ISO dates ("2026-11-20"); show them in the named date format."""
    import datetime

    from django.utils.formats import date_format

    def sub(m):
        try:
            d = datetime.date.fromisoformat(m.group(1))
        except ValueError:
            return m.group(0)
        out = date_format(d, "SHORT_DATE_FORMAT")
        return f"{out} {m.group(2)}" if m.group(2) else out

    return _ISO_DATE.sub(sub, text or "")


def _show(value, key=""):
    """Audit values for display: numbers in the user's format, booleans as Ya/Tidak, stages by their name, ISO dates
    in the named short format; never a raw dict."""
    import datetime
    from decimal import Decimal, InvalidOperation

    from django.utils.formats import date_format

    from farm.models import CropCycle

    from .numbers import format_id_decimal

    if value is None:
        return "-"
    if isinstance(value, bool):
        return _("Ya") if value else _("Tidak")
    if isinstance(value, (dict, list)):
        return "-"
    if key == "stage" and value in CropCycle.Stage.values:
        return CropCycle.Stage(value).label
    if isinstance(value, str) and len(value) == 10 and value[4] == "-" and value[7] == "-":
        try:
            return date_format(datetime.date.fromisoformat(value), "SHORT_DATE_FORMAT")
        except ValueError:
            pass
    if isinstance(value, str):
        try:
            return format_id_decimal(Decimal(value), 3)
        except InvalidOperation:
            return value
    return value
