"""Force a password change after an OWNER-issued temporary password."""

from django.conf import settings
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import translation


class FarmMiddleware:
    """Run every request inside the user's active farm. A form carries the farm it was opened in
 (`_farm`, added by base.html); a POST from a tab still showing another farm is refused."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from .services import resolve_request_farm
        from .tenancy import reset_active_farm, set_active_farm

        user = getattr(request, "user", None)
        farm = resolve_request_farm(request) if user is not None and user.is_authenticated else None
        request.farm = farm
        token = set_active_farm(farm)
        try:
            if farm is None and user is not None and user.is_authenticated and not self._exempt(request.path):
                from .services import user_farms

                if user_farms(user).count() > 1:  # Several farms and none chosen yet
                    return redirect(reverse("core:farm_pick") + "?next=" + request.get_full_path())
            if farm is not None and request.method == "POST":
                sent = request.POST.get("_farm")
                if sent and sent != str(farm.pk) and not request.path.startswith(reverse("core:farm_pick")):
                    from django.contrib import messages
                    from django.utils.http import url_has_allowed_host_and_scheme
                    from django.utils.translation import gettext as _

                    messages.error(request, _("Kebun aktif sudah diganti di tab lain, muat ulang."))
                    back = request.META.get("HTTP_REFERER") or reverse("home")
                    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}):
                        back = reverse("home")
                    return redirect(back)
            return self.get_response(request)
        finally:
            reset_active_farm(token)

    @staticmethod
    def _exempt(path):
        names = ("core:farm_pick", "logout", "core:set_language", "core:password_change", "service_worker", "manifest", "offline")
        return path.startswith(("/static/", "/media/")) or path in {reverse(n) for n in names}


class ForcePasswordChangeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            profile = getattr(user, "profile", None) if hasattr(user, "profile") else None
            if profile is not None and profile.must_change_password:
                allowed = {reverse("core:password_change"), reverse("logout")}
                allowed |= {reverse("service_worker"), reverse("manifest"), reverse("offline")}
                if request.path not in allowed and not request.path.startswith(("/static/", "/media/")):
                    return redirect("core:password_change")
        return self.get_response(request)


class UserLanguageMiddleware:
    """Activate the user's language: profile → cookie → LANGUAGE_CODE. Ignores Accept-Language,
 so a phone set to English does not switch a cashier's screens."""

    def __init__(self, get_response):
        self.get_response = get_response
        self.codes = {code for code, _ in settings.LANGUAGES}

    def __call__(self, request):
        lang = None
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            profile = getattr(user, "profile", None) if hasattr(user, "profile") else None
            lang = getattr(profile, "language", "") or None
        if not lang:
            lang = request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME)
        if lang not in self.codes:
            lang = settings.LANGUAGE_CODE
        translation.activate(lang)
        request.LANGUAGE_CODE = lang
        response = self.get_response(request)
        response.headers.setdefault("Content-Language", lang)
        translation.deactivate()
        return response
