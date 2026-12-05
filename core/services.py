"""Farm profile and staff management. OWNER-only writes."""

from django.utils.translation import gettext as _
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q

from farm.bootstrap import ROLE_MANAGER, ROLE_OWNER, ROLES, user_has_role

from .models import Farm, FarmProfile, Membership, UserProfile
from .tenancy import current_farm, current_farm_id

PROFILE_FIELDS = ("name", "address", "phone", "latitude", "longitude", "logo", "kind")


def get_farm_profile() -> Farm:
    """The active farm."""
    return current_farm()


def get_user_profile(user) -> UserProfile:
    profile, _created = UserProfile.objects.get_or_create(user=user)
    return profile


def default_language_for_role(role) -> str:
    """OWNER/MANAGER read the business screens in English; CASHIER/WORKER keep Indonesian."""
    return "en" if role in (ROLE_OWNER, ROLE_MANAGER) else "id"


def set_user_language(user, language: str) -> UserProfile:
    if language not in {code for code, _name in settings.LANGUAGES}:
        raise ValidationError(_("Bahasa tidak dikenal."))
    profile = get_user_profile(user)
    profile.language = language
    profile.save(update_fields=["language"])
    return profile


def require_owner(actor):
    if not user_has_role(actor, ROLE_OWNER):
        raise PermissionDenied(_("Hanya OWNER yang dapat melakukan ini."))


@transaction.atomic
def set_agro_key(actor, key):
    """OWNER sets or clears the active farm's Agromonitoring key. Polygons registered under another key
    belong to that account, so they register again under the new one. The log never holds the key."""
    from geo.models import FieldPolygon

    from .audit import log_event

    require_owner(actor)
    key = (key or "").strip()
    if len(key) > 64 or any(c.isspace() for c in key):
        raise ValidationError(_("Kunci Agromonitoring tidak valid."))
    farm = get_farm_profile()
    if key == farm.agro_api_key:
        return farm
    farm.agro_api_key = key
    farm.save(update_fields=["agro_api_key", "updated_at"])
    FieldPolygon.all_farms.filter(farm=farm).update(agro_polygon_id=None)
    log_event(actor, "AGRO_KEY_SET" if key else "AGRO_KEY_REMOVED", farm,
              _("Kunci Agromonitoring diganti") if key else _("Kunci Agromonitoring dihapus"))
    return farm


def update_farm_profile(actor, **fields) -> FarmProfile:
    require_owner(actor)
    unknown = set(fields) - set(PROFILE_FIELDS)
    if unknown:
        raise ValueError(f"Unknown fields: {sorted(unknown)}")
    lat, lon = fields.get("latitude"), fields.get("longitude")
    if (lat is None) != (lon is None):
        raise ValidationError(_("Lintang dan bujur harus diisi keduanya atau dikosongkan keduanya."))
    if lat is not None and not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValidationError(_("Koordinat di luar jangkauan."))
    profile = get_farm_profile()
    for key, value in fields.items():
        if key == "logo" and value is False:  # "Clear" ticked on the file input: remove the logo
            value = ""
        setattr(profile, key, value)
    profile.full_clean()
    profile.save()
    return profile


def user_role(user) -> str | None:
    from farm.bootstrap import role_names

    names = role_names(user)
    return next((r for r in ROLES if r in names), None)


def farm_members(qs):
    """Users with a role on the active farm, plus pre- accounts that only have role groups."""
    return qs.filter(Q(memberships__farm_id=current_farm_id()) | Q(memberships__isnull=True)).distinct()


def _set_role(user, role):
    Membership.objects.update_or_create(user=user, farm_id=current_farm_id(), defaults={"role": role})
    user.groups.clear()


def active_owner_count() -> int:
    User = get_user_model()
    return (
        User.objects.filter(is_active=True)
        .filter(Q(is_superuser=True) | Q(memberships__farm_id=current_farm_id(), memberships__role=ROLE_OWNER)
                | Q(memberships__isnull=True, groups__name=ROLE_OWNER))
        .distinct()
        .count()
    )


def _is_last_active_owner(user) -> bool:
    return user.is_active and user_role(user) == ROLE_OWNER and active_owner_count() <= 1


def _check_role(role):
    if role not in ROLES:
        raise ValidationError(_("Peran tidak dikenal."))


def _set_temp_password(user):
    """The shared temporary password (a setting, not validated: the user replaces it at next sign-in)."""
    user.set_password(settings.STAFF_TEMP_PASSWORD)
    user._temp_password = True  # the pre_save hook below must not clear the flag for this one


def clear_flag_on_own_password(sender, instance, **kwargs):
    """Any password change that is not an OWNER-issued temporary one (the app, Django admin,
    `manage.py changepassword`) ends the forced change, so nobody is asked twice."""
    if instance.__dict__.pop("_temp_password", False) or instance.pk is None:  # marker holds for one save only
        return
    old = sender.objects.filter(pk=instance.pk).values_list("password", flat=True).first()
    if old is not None and old != instance.password:
        UserProfile.objects.filter(user_id=instance.pk, must_change_password=True).update(must_change_password=False)


@transaction.atomic
def create_staff_user(actor, *, username, full_name, role):
    require_owner(actor)
    _check_role(role)
    User = get_user_model()
    username = (username or "").strip()
    if not username:
        raise ValidationError(_("Nama pengguna wajib diisi."))
    if User.objects.filter(username__iexact=username).exists():
        raise ValidationError(_("Nama pengguna sudah dipakai."))
    first, _sep, last = (full_name or "").strip().partition(" ")
    user = User(username=username, first_name=first, last_name=last)
    _set_temp_password(user)
    user.save()
    _set_role(user, role)
    profile = get_user_profile(user)
    profile.must_change_password = True
    profile.language = default_language_for_role(role)
    profile.save(update_fields=["must_change_password", "language"])
    return user


@transaction.atomic
def set_staff_role(actor, user, role):
    require_owner(actor)
    _check_role(role)
    if user.is_superuser:
        raise ValidationError(_("Peran superuser diatur lewat admin Django."))
    if role != ROLE_OWNER and _is_last_active_owner(user):
        raise ValidationError(_("Tidak dapat mengubah peran OWNER aktif terakhir."))
    _set_role(user, role)
    return user


@transaction.atomic
def set_staff_active(actor, user, active: bool):
    require_owner(actor)
    if not active:
        if user.pk == actor.pk:
            raise ValidationError(_("Anda tidak dapat menonaktifkan akun Anda sendiri."))
        if _is_last_active_owner(user):
            raise ValidationError(_("Tidak dapat menonaktifkan OWNER aktif terakhir."))
    user.is_active = active
    user.save(update_fields=["is_active"])
    return user


@transaction.atomic
def erase_staff_contact(actor, user):
    """A deactivated account's email is erased on request; the username and its records stay."""
    from .audit import log_event

    require_owner(actor)
    if user.is_active:
        raise ValidationError(_("Nonaktifkan akun ini dulu sebelum menghapus data kontaknya."))
    had = bool(user.email)
    user.email = ""
    user.save(update_fields=["email"])
    log_event(actor, "CONTACT_ERASED", user, _("Data kontak %(name)s dihapus") % {"name": user.username},
              before={"fields": ["email"] if had else []}, after={})
    return user


@transaction.atomic
def reset_staff_password(actor, user):
    from .audit import log_event

    require_owner(actor)
    _set_temp_password(user)
    user.save(update_fields=["password"])
    profile = get_user_profile(user)
    profile.must_change_password = True
    profile.save(update_fields=["must_change_password"])
    log_event(actor, "PASSWORD_RESET", user, _("Sandi %(name)s diatur ulang ke sandi sementara") % {"name": user.username})
    return user


def mark_password_changed(user):
    UserProfile.objects.filter(user=user).update(must_change_password=False)


def update_own_profile(user, *, first_name, last_name=""):
    """Users edit only their own display name; role and status stay with the OWNER."""
    first_name, last_name = (first_name or "").strip(), (last_name or "").strip()
    if not first_name:
        raise ValidationError(_("Nama depan wajib diisi."))
    user.first_name, user.last_name = first_name[:150], last_name[:150]
    user.save(update_fields=["first_name", "last_name"])
    return user


# --- Scale certificates -------------------------------------------------------
SCALE_REMIND_DAYS = 30


def add_scale_certificate(actor, *, name, tera_date, valid_until, notes=""):
    from .models import ScaleCertificate

    require_owner(actor)
    name = (name or "").strip()
    if not name:
        raise ValidationError(_("Nama timbangan wajib diisi."))
    if valid_until < tera_date:
        raise ValidationError(_("Tanggal berlaku tidak boleh sebelum tanggal tera."))
    return ScaleCertificate.objects.create(name=name, tera_date=tera_date, valid_until=valid_until,
                                           notes=(notes or "").strip())


def delete_scale_certificate(actor, cert):
    require_owner(actor)
    cert.delete()


# --- Active farm per request ---------------------------------------------------
SESSION_FARM = "farm_id"


def user_farms(user, include_inactive=False):
    """Farms the user may enter: their memberships (superusers: all farms; pre- accounts: the default farm)."""
    from .tenancy import default_farm_id

    qs = Farm.objects.all() if include_inactive else Farm.objects.filter(is_active=True)
    if user.is_superuser:
        return qs
    if user.memberships.exists():
        return qs.filter(memberships__user=user).distinct()
    return qs.filter(pk=default_farm_id())


def resolve_request_farm(request):
    """The session's farm when the user may still enter it; otherwise their last farm, or their only farm.
    None when they must pick (several farms) or have none."""
    user = request.user
    allowed = list(user_farms(user))
    by_pk = {f.pk: f for f in allowed}
    farm = by_pk.get(request.session.get(SESSION_FARM))
    if farm is None and len(allowed) == 1:
        farm = allowed[0]
    if farm is None:
        last = getattr(getattr(user, "profile", None), "last_farm_id", None) if hasattr(user, "profile") else None
        farm = by_pk.get(last)
    if farm is not None and request.session.get(SESSION_FARM) != farm.pk:
        request.session[SESSION_FARM] = farm.pk
    return farm


def enter_farm(request, farm):
    """Make `farm` the session's active farm and remember it as the user's last farm."""
    if farm not in set(user_farms(request.user)):
        raise PermissionDenied(_("Anda tidak punya akses ke kebun ini."))
    request.session[SESSION_FARM] = farm.pk
    profile = get_user_profile(request.user)
    profile.last_farm = farm
    profile.save(update_fields=["last_farm"])
    return farm


def same_farm(*objects):
    """Services refuse objects from two different farms in one call (roots and children alike)."""
    from core.tenancy import farm_id_of

    farms = {farm_id_of(o) for o in objects if o is not None} - {None}
    if len(farms) > 1:
        raise ValidationError(_("Data berasal dari kebun yang berbeda."))


# --- Farm lifecycle ------------------------------------------------------------
import re as _re

FARM_CODE_RE = _re.compile(r"^[A-Z0-9]{2,6}$")


def can_add_farm(user) -> bool:
    """Any OWNER of a farm (or a superuser) may create a farm."""
    return user.is_authenticated and (user.is_superuser or user.memberships.filter(role=ROLE_OWNER).exists()
                                      or (not user.memberships.exists() and user.groups.filter(name=ROLE_OWNER).exists()))


@transaction.atomic
def create_farm(actor, *, name, code, kind=Farm.Kind.COMMERCIAL, address="", latitude=None, longitude=None):
    """New farm owned by its creator, with its own expense categories and checklist lines."""
    from farm.bootstrap import ensure_expense_categories, ensure_preharvest_checklist
    from farm.models import ExpenseCategory, PreHarvestChecklistItem

    from .tenancy import active_farm

    if not can_add_farm(actor):
        raise PermissionDenied(_("Hanya OWNER yang dapat menambah kebun."))
    name, code = (name or "").strip(), (code or "").strip().upper()
    if not name:
        raise ValidationError(_("Nama kebun wajib diisi."))
    if not FARM_CODE_RE.match(code):
        raise ValidationError(_("Kode kebun 2 sampai 6 huruf besar atau angka, misalnya KBT."))
    if Farm.all_farms.filter(code=code).exists():
        raise ValidationError(_("Kode kebun sudah dipakai."))
    if (latitude is None) != (longitude is None):
        raise ValidationError(_("Lintang dan bujur harus diisi keduanya atau dikosongkan keduanya."))
    farm = Farm.objects.create(name=name, code=code, kind=kind, address=(address or "").strip(),
                               latitude=latitude, longitude=longitude)
    Membership.objects.create(user=actor, farm=farm, role=ROLE_OWNER)
    with active_farm(farm):
        ensure_expense_categories(ExpenseCategory)
        ensure_preharvest_checklist(PreHarvestChecklistItem)
        from farm.trials import ensure_observation_variables

        ensure_observation_variables()
    return farm


def _require_farm_owner(actor, farm):
    if actor.is_superuser:
        return
    if not Membership.objects.filter(user=actor, farm=farm, role=ROLE_OWNER).exists():
        raise PermissionDenied(_("Hanya OWNER kebun ini yang dapat melakukan ini."))


def set_farm_active(actor, farm, active: bool):
    """A deactivated farm is hidden from the picker; reversible. The last active farm stays active."""
    _require_farm_owner(actor, farm)
    if not active and not Farm.objects.filter(is_active=True).exclude(pk=farm.pk).exists():
        raise ValidationError(_("Kebun aktif terakhir tidak dapat dinonaktifkan."))
    farm.is_active = active
    farm.save(update_fields=["is_active"])
    return farm


def farm_money_records(farm) -> list:
    """What blocks deleting a farm (the 10-year retention of money records)."""
    from farm.models import Expense
    from invoicing.models import Invoice, InvoicePayment
    from pos.models import SaleOrder

    found = []
    if SaleOrder.all_farms.filter(farm=farm).exists():
        found.append(_("penjualan kasir"))
    if Invoice.all_farms.filter(farm=farm).exclude(status=Invoice.Status.DRAFT).exists():
        found.append(_("invoice terbit"))
    if InvoicePayment.all_farms.filter(farm=farm).exists():
        found.append(_("pembayaran"))
    if Expense.all_farms.filter(farm=farm, status=Expense.Status.APPROVED).exists():
        found.append(_("biaya disetujui"))
    return found


@transaction.atomic
def delete_farm(actor, farm, *, typed_name):
    """Only a farm without money records; the farm name must be typed to confirm. Rows go leaf first."""
    from django.apps import apps

    _require_farm_owner(actor, farm)
    if (typed_name or "").strip() != farm.name:
        raise ValidationError(_("Ketik nama kebun persis untuk menghapus."))
    blockers = farm_money_records(farm)
    if blockers:
        raise ValidationError(_("Kebun ini punya %(what)s; nonaktifkan saja.") % {"what": ", ".join(str(b) for b in blockers)})
    if not Farm.objects.filter(is_active=True).exclude(pk=farm.pk).exists():
        raise ValidationError(_("Kebun aktif terakhir tidak dapat dihapus."))
    order = [
        ("inventory", "StockLedger", "lot__product__variety__farm"), ("inventory", "SpoilageRecord", "lot__product__variety__farm"),
        ("inventory", "StockCount", "product__variety__farm"),
        ("invoicing", "InvoiceLine", "invoice__farm"), ("invoicing", "Invoice", "farm"),
        ("pos", "CashMovement", "shift__farm"), ("pos", "Shift", "farm"),
        ("farm", "Expense", "farm"), ("inventory", "StockLot", "product__variety__farm"),
        ("farm", "PreHarvestCheck", "cycle__element__farm"), ("farm", "ActivityLog", "cycle__element__farm"),
        ("farm", "HarvestBatch", "cycle__element__farm"), ("geo", "FieldPolygon", "farm"), ("farm", "CropCycle", "element__farm"),
        ("farm", "InputLedger", "item__farm"), ("farm", "InputPurchase", "item__farm"), ("farm", "InputItem", "farm"),
        ("inventory", "Product", "variety__farm"), ("farm", "Variety", "farm"), ("farm", "FarmElement", "farm"),
        ("farm", "Supplier", "farm"), ("farm", "ExpenseCategory", "farm"), ("farm", "PreHarvestChecklistItem", "farm"),
        ("invoicing", "Buyer", "farm"), ("invoicing", "PaymentAccount", "farm"), ("core", "ScaleCertificate", "farm"),
        ("core", "AuditLog", "farm"),
    ]
    # Trials first, through the ORM so their factors, plots, rounds, observations, photos and the
    # many-to-many rows go with them (a raw delete of the cycles would leave them pointing at nothing).
    from farm.models import ObservationVariable, Trial

    Trial.all_farms.filter(cycle__element__farm=farm).delete()
    ObservationVariable.all_farms.filter(farm=farm).delete()
    for app, model, path in order:
        apps.get_model(app, model).all_farms.filter(**{path: farm})._raw_delete(using="default")
    UserProfile.objects.filter(last_farm=farm).update(last_farm=None)
    Membership.objects.filter(farm=farm).delete()
    farm.delete()


DEMO_FARM_CODE = "ATP"
DEMO_LOGINS = ("owner", "manager", "worker", "cashier")


def demo_login_accounts():
    """The login page's "Akun demo" box: only when the launcher runs the app on this computer
    (settings.GOTANI_LOCAL), DEMO_PASSWORD is set and the demo farm exists. Never on a server."""
    if not (settings.GOTANI_LOCAL and settings.DEMO_PASSWORD):
        return []
    rows = {m.user.username: m.role for m in Membership.objects.filter(
        farm__code=DEMO_FARM_CODE, user__is_active=True, user__username__in=DEMO_LOGINS).select_related("user")}
    return [{"username": name, "role": rows[name]} for name in DEMO_LOGINS if name in rows]
