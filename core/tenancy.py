"""Multiple farms: the active farm and farm-scoped managers.

Every request runs inside one active farm (set by `core.middleware.FarmMiddleware` from the session). Outside a
request (management commands, tests, the shell) the active farm is the first active farm, unless code wraps its
work in `with active_farm(farm):`.

Root models carry a `farm` foreign key whose default is the active farm, so creating a row needs no extra code.
Every model's default manager filters to the active farm; child rows reach their farm through their parent
(`FarmScopedManager("cycle__element__farm")`). The filter value is a lazy SQL expression, so querysets built at
import time (form field choices) still resolve the farm when they run. `all_farms` is the unscoped manager.
"""

from contextlib import contextmanager
from contextvars import ContextVar

from django.db import models

_active = ContextVar("gotani_active_farm", default=None)
_default_cache = {"pk": None}


def default_farm_id():
    """Lowest-pk active farm; created (code GT, the old order prefix) when the database has none."""
    if _default_cache["pk"] is not None:
        return _default_cache["pk"]
    from .models import Farm

    pk = Farm.all_farms.filter(is_active=True).order_by("pk").values_list("pk", flat=True).first()
    if pk is None:
        pk = Farm.all_farms.order_by("pk").values_list("pk", flat=True).first()
    if pk is None:
        pk = Farm.all_farms.create(name="GoTani Farm", code="GT").pk
    _default_cache["pk"] = pk
    return pk


def forget_default_farm(**_kwargs):
    _default_cache["pk"] = None


def current_farm_id():
    farm = _active.get()
    return farm.pk if farm is not None else default_farm_id()


def current_farm():
    from .models import Farm

    farm = _active.get()
    return farm if farm is not None else Farm.all_farms.get(pk=default_farm_id())


def set_active_farm(farm):
    """Returns a token for `reset_active_farm` (middleware)."""
    return _active.set(farm)


def reset_active_farm(token):
    _active.reset(token)


@contextmanager
def active_farm(farm):
    token = _active.set(farm)
    try:
        yield farm
    finally:
        _active.reset(token)


class CurrentFarmId(models.Expression):
    """SQL parameter resolved when the query is compiled, never when the queryset is built."""

    output_field = models.BigIntegerField()

    def as_sql(self, compiler, connection):
        return "%s", [current_farm_id()]


class FarmScopedManager(models.Manager):
    """Filters to the active farm along `path`. The path is a class attribute because Django builds related
    managers by instantiating the manager class without arguments."""

    path = "farm"

    def get_queryset(self):
        return super().get_queryset().filter(**{f"{self.path}_id": CurrentFarmId()})


_scoped_classes = {}


def _manager_class(path):
    if path not in _scoped_classes:
        name = "Scoped_" + path.replace("__", "_")
        _scoped_classes[path] = type(name, (FarmScopedManager,), {"path": path, "__module__": __name__})
    return _scoped_classes[path]


class FarmOwned(models.Model):
    """Abstract root model: belongs to one farm, defaults to the active farm."""

    farm = models.ForeignKey("core.Farm", on_delete=models.CASCADE, related_name="+", default=current_farm_id,
                             verbose_name="kebun")

    objects = FarmScopedManager()
    all_farms = models.Manager()

    class Meta:
        abstract = True


def scoped(path):
    """(objects, all_farms) for a child model: `objects, all_farms = scoped("cycle__element__farm")`."""
    return _manager_class(path)(), models.Manager()


def farm_path(model) -> str | None:
    """The lookup from `model` to its farm ("farm" for a root, e.g. "cycle__element__farm" for a child);
    None for a model that belongs to no farm. Read from the scoped manager, so it is declared once."""
    manager_cls = type(getattr(model, "objects", None))
    return getattr(manager_cls, "path", None) if issubclass(manager_cls, FarmScopedManager) else None


def farm_id_of(obj) -> int | None:
    """The farm an object belongs to, following its declared farm path (root or child)."""
    if obj is None:
        return None
    if getattr(obj, "farm_id", None) is not None:
        return obj.farm_id
    path = farm_path(type(obj))
    if not path:
        return None
    *hops, _last = path.split("__")
    for hop in hops:
        obj = getattr(obj, hop, None)
        if obj is None:
            return None
    return getattr(obj, "farm_id", None)


def farm_owned_models():
    """Every model that belongs to a farm, with its farm path."""
    from django.apps import apps

    return {m: p for m in apps.get_models() if (p := farm_path(m))}


def is_research_farm(farm=None) -> bool:
    """A Riset farm has no Kasir, Grosir or revenue figures, and its harvests create no stock.
 Pass the record's farm when there is one; without it the active farm is used."""
    from .models import Farm

    farm = farm or _active.get()
    if farm is None:
        farm = Farm.all_farms.only("kind").get(pk=default_farm_id())
    return farm.is_research
