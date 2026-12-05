"""Who may use the Django admin.

Since roles are farm memberships, not groups with model permissions, so a staff flag alone opened an empty
admin. Now: a superuser sees everything; the OWNER of the active farm sees that farm's records (the farm-scoped
apps, through their farm-filtered default managers). Users, groups, farms, memberships and the audit log stay
superuser-only. Ledgers stay read-only through their ModelAdmins. Nobody else gets in, staff flag or not.
"""

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.urls import reverse

FARM_APPS = frozenset({"farm", "inventory", "invoicing", "pos", "geo"})
COMMERCIAL_ONLY = frozenset({"pos", "invoicing"})


def is_active_farm_owner(user) -> bool:
    from farm.bootstrap import ROLE_OWNER, role_names

    return bool(user and user.is_active and getattr(user, "is_authenticated", False) and ROLE_OWNER in role_names(user))


def _owner_apps() -> frozenset:
    from core.tenancy import is_research_farm

    return FARM_APPS - COMMERCIAL_ONLY if is_research_farm() else FARM_APPS


def can_use_admin(user) -> bool:
    if not (user and user.is_active and getattr(user, "is_authenticated", False)):
        return False
    return user.is_superuser or is_active_farm_owner(user)


class FarmOwnerAdminBackend:
    """Grants the active farm's OWNER the model permissions of the farm-scoped apps (no login of its own)."""

    def authenticate(self, request, **credentials):
        return None

    def has_module_perms(self, user, app_label):
        return not user.is_superuser and app_label in _owner_apps() and is_active_farm_owner(user)

    def has_perm(self, user, perm, obj=None):
        return not user.is_superuser and perm.split(".", 1)[0] in _owner_apps() and is_active_farm_owner(user)


def install(site):
    """Admin gate = can_use_admin; the admin's own login form (staff-only) is replaced by the app login."""

    def has_permission(request):
        return can_use_admin(request.user)

    def login(request, extra_context=None):
        if request.user.is_authenticated:
            raise PermissionDenied
        return redirect_to_login(request.GET.get("next") or reverse("admin:index"))

    site.has_permission = has_permission
    site.login = login
