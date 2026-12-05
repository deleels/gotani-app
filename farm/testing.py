"""Test helpers shared by the farm test modules."""


def set_farm_kind(kind, farm=None):
    """Make `farm` (default: the active farm) COMMERCIAL or RESEARCH; returns it refreshed."""
    from core.models import Farm
    from core.services import get_farm_profile

    farm = farm or get_farm_profile()
    Farm.all_farms.filter(pk=farm.pk).update(kind=kind)
    farm.refresh_from_db()
    return farm


def make_research(farm=None):
    """Trials exist only on a Riset farm."""
    return set_farm_kind("RESEARCH", farm)
