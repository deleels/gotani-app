"""Locked FIFO lot allocation for every sale.

POS checkout, invoice issue, their voids and the opname write-off all take kg from lots here:

- `reserve(lines)` locks every open lot of the lines' products in `LOT_LOCK_ORDER`, refuses the whole set
 with one message per short product, and plans the FIFO takes. Nothing moves yet, so the caller can
 number its document first.
- `Reservation.commit(movement, reference, timestamp)` moves the planned kg through `move_lot_stock`.
- `restore(allocations, movement, reference, timestamp)` puts the exact kg back on the exact lots, locked
 in the same order so a void and a sale cannot deadlock.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from .models import StockLot
from .services import move_lot_stock

ZERO = Decimal("0")
LOT_LOCK_ORDER = ("product_id", "harvested_at", "id")


def lock_open_lots(product_ids: Iterable[int]) -> dict[int, list[StockLot]]:
    """Lock every lot with stock left for these products, oldest harvest first per product."""
    ids = sorted(set(product_ids))
    out: dict[int, list[StockLot]] = {pid: [] for pid in ids}
    for lot in (StockLot.objects.select_for_update()
                .filter(product_id__in=ids, qty_remaining_kg__gt=0)
                .order_by(*LOT_LOCK_ORDER)):
        out[lot.product_id].append(lot)
    return out


@dataclass(frozen=True)
class Take:
    lot: StockLot
    qty_kg: Decimal

    @property
    def cost_idr(self) -> Decimal:
        return self.qty_kg * self.lot.unit_cogs_idr


@dataclass
class Reservation:
    """FIFO takes per requested line, in the order the lines were given."""

    takes: list[list[Take]] = field(default_factory=list)

    def line_cost(self, index: int) -> Decimal:
        return sum((t.cost_idr for t in self.takes[index]), ZERO)

    @property
    def total_cost(self) -> Decimal:
        return sum((self.line_cost(i) for i in range(len(self.takes))), ZERO)

    def commit(self, movement_type: str, reference: str, timestamp) -> None:
        for line_takes in self.takes:
            for t in line_takes:
                move_lot_stock(t.lot.pk, -t.qty_kg, movement_type, reference=reference, timestamp=timestamp)


def reserve(lines: Sequence[tuple]) -> Reservation:
    """Plan FIFO takes for `(product, qty_kg)` lines. A product may appear on several lines.

    Raises one ValidationError listing every product whose open lots hold less than the lines ask for.
    """
    from pos.services import format_kg

    lots_by_product = lock_open_lots(product.pk for product, _qty in lines)
    requested: dict[int, Decimal] = {}
    products = {}
    for product, qty in lines:
        requested[product.pk] = requested.get(product.pk, ZERO) + qty
        products.setdefault(product.pk, product)
    shortages = []
    for pid, want in requested.items():
        available = sum((lot.qty_remaining_kg for lot in lots_by_product[pid]), ZERO)
        if available < want:
            shortages.append(
                _("Stok %(product)s tidak cukup: tersedia %(available)s kg, diminta %(requested)s kg.")
                % {"product": products[pid], "available": format_kg(available), "requested": format_kg(want)}
            )
    if shortages:
        raise ValidationError(shortages)

    left = {lot.pk: lot.qty_remaining_kg for lots in lots_by_product.values() for lot in lots}
    reservation = Reservation()
    for product, qty in lines:
        need = qty
        line_takes = []
        for lot in lots_by_product[product.pk]:
            if need == 0:
                break
            take = min(need, left[lot.pk])
            if take <= 0:
                continue
            left[lot.pk] -= take
            need -= take
            line_takes.append(Take(lot, take))
        reservation.takes.append(line_takes)
    return reservation


def restore(allocations: Iterable, movement_type: str, reference: str, timestamp) -> None:
    """Give each allocation's kg back to its lot (`.lot_id`, `.qty_kg`), locking lots in `LOT_LOCK_ORDER`."""
    allocations = list(allocations)
    locked = list(StockLot.objects.select_for_update()
                  .filter(pk__in={a.lot_id for a in allocations})
                  .order_by(*LOT_LOCK_ORDER).values_list("pk", flat=True))
    position = {pk: i for i, pk in enumerate(locked)}
    for a in sorted(allocations, key=lambda a: position[a.lot_id]):
        move_lot_stock(a.lot_id, a.qty_kg, movement_type, reference=reference, timestamp=timestamp)
