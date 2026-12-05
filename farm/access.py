"""Role-based access: OWNER / MANAGER / WORKER / CASHIER via Django Groups.

| Role | Access |
|---------|---------------------------------------------------------------|
| OWNER | everything (+ user management in the admin) |
| MANAGER | everything incl. expense approval and voids |
| WORKER | farm operations (activities, harvests, spoilage); no money |
| CASHIER | POS register and receipts only |

Superusers pass every check (treated as OWNER).
"""

from django.utils.translation import gettext_lazy as _l
from django.utils.translation import gettext as _
from functools import cached_property

from django.contrib.auth.mixins import AccessMixin
from django.core.exceptions import PermissionDenied
from django.http import Http404

from .bootstrap import FINANCE_ROLES, ROLE_CASHIER, ROLE_MANAGER, ROLE_OWNER, ROLE_WORKER, role_names

# What a Riset farm does not have. The sidebar hides these (roles.pos_sales, finance_sales,
# farm_stock) and the URL gate below answers 404 for them, so hidden also means unreachable.
COMMERCIAL_APPS = ("pos", "invoicing")
RESEARCH_HIDDEN_URLS = ("farm:produce", "farm:spoilage", "farm:spoilage_reverse", "farm:opname", "farm:prices")


def hidden_on_research(match) -> bool:
    return match is not None and (match.app_name in COMMERCIAL_APPS or match.view_name in RESEARCH_HIDDEN_URLS)


# The mirror image: trials (Percobaan) exist only on a Riset farm. Elsewhere their URLs answer 404, even
# for trials made while the farm was Riset (kept in the database, hidden). A test keeps every trial view listed.
RESEARCH_ONLY_URLS = ("farm:trials", "farm:trial_variables", "farm:trial_detail", "farm:trial_csv", "farm:trial_entry",
                      "farm:trial_create")


def research_only(match) -> bool:
    return match is not None and match.view_name in RESEARCH_ONLY_URLS


def farm_kind_gate(research: bool, match) -> None:
    """404 for a URL the active farm's kind does not have, so hidden also means unreachable."""
    if research and hidden_on_research(match):
        raise Http404(_("Kebun riset tidak memakai Kasir dan Grosir."))
    if not research and research_only(match):
        raise Http404(_("Percobaan hanya ada di kebun riset."))


FARM_ROLES = (ROLE_OWNER, ROLE_MANAGER, ROLE_WORKER)
POS_ROLES = (ROLE_OWNER, ROLE_MANAGER, ROLE_CASHIER)


class UserRoles:
    """Per-request role lookup (one groups query), exposed to templates as `roles`."""

    def __init__(self, user):
        self.user = user

    @cached_property
    def names(self) -> frozenset[str]:
        user = self.user
        if user is None or not user.is_authenticated:
            return frozenset()
        if user.is_superuser:
            return frozenset({ROLE_OWNER})
        return frozenset(role_names(user))

    def has(self, *roles: str) -> bool:
        if self.user is not None and self.user.is_authenticated and self.user.is_superuser:
            return True
        return bool(self.names & set(roles))

    # Template-friendly flags.
    @property
    def finance(self) -> bool:
        """Can see money and approve/void (OWNER, MANAGER)."""
        return self.has(*FINANCE_ROLES)

    @property
    def farm(self) -> bool:
        return self.has(*FARM_ROLES)

    @property
    def owner(self) -> bool:
        return self.has(ROLE_OWNER)

    @cached_property
    def research(self) -> bool:
        """The active farm is a Riset farm."""
        from core.tenancy import is_research_farm

        return self.user is not None and self.user.is_authenticated and is_research_farm()

    @property
    def farm_stock(self) -> bool:
        """Produce stock pages: a Riset farm's harvests make no lots."""
        return self.farm and not self.research

    @cached_property
    def trials(self) -> bool:
        """Percobaan, the Pengukuran tab and its counter: a Riset farm only."""
        return bool(self.farm and self.research)

    @property
    def pos_sales(self) -> bool:
        return self.pos and not self.research

    @property
    def finance_sales(self) -> bool:
        return self.finance and not self.research

    @property
    def pos(self) -> bool:
        return self.has(*POS_ROLES)

    @property
    def label(self) -> str:
        for role in (ROLE_OWNER, ROLE_MANAGER, ROLE_WORKER, ROLE_CASHIER):
            if role in self.names:
                return role
        return "-"


ROLE_NAMES = {ROLE_OWNER: _l("Pemilik"), ROLE_MANAGER: _l("Manajer"), ROLE_WORKER: _l("Pekerja kebun"),
              ROLE_CASHIER: _l("Kasir")}


def role_name(role) -> str:
    """OWNER → "Pemilik": the stored group name is for code, the name is for people."""
    return str(ROLE_NAMES.get(role, role or "-"))


def get_roles(request) -> UserRoles:
    if not hasattr(request, "_gotani_roles"):
        request._gotani_roles = UserRoles(request.user)
    return request._gotani_roles


def landing_url_name(roles: UserRoles) -> str | None:
    """Where a user starts after login."""
    if roles.farm:
        return "home"
    if roles.has(ROLE_CASHIER):
        return "pos:register"
    return None


class RoleRequiredMixin(AccessMixin):
    """Anonymous → login redirect; authenticated without a listed role → HTTP 403.

    Set `allowed_roles` on the view; `post_roles` (optional) narrows unsafe methods,
    e.g. a page WORKERs may read but only OWNER/MANAGER may act on.
    """

    allowed_roles: tuple[str, ...] = ()
    post_roles: tuple[str, ...] | None = None

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        roles = get_roles(request)
        required = self.allowed_roles
        if request.method not in ("GET", "HEAD", "OPTIONS") and self.post_roles is not None:
            required = self.post_roles
        if not roles.has(*required):
            raise PermissionDenied(_("Anda tidak memiliki akses ke halaman ini."))
        farm_kind_gate(roles.research, getattr(request, "resolver_match", None))
        self.roles = roles
        return super().dispatch(request, *args, **kwargs)


def roles_context(request):
    """Context processor: `roles` (flags) for nav and money-hiding in templates."""
    return {"roles": get_roles(request)}
