"""inventory.allocation: one locked FIFO interface for every sale (rules 16, 22, 25)."""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from farm import services as farm
from inventory import allocation, services
from inventory.models import StockLedger
from inventory.tests import InventoryFixtures

D = Decimal
MT = StockLedger.MovementType


class ReserveTests(InventoryFixtures):
    def setUp(self):
        super().setUp()
        # A newer HIGH lot: FIFO must drain the 100 kg lot from setUp first.
        self.newer = farm.record_harvest(self.cycle, 40, harvested_at=timezone.now() - timedelta(days=1)) \
            .lots.get(product=self.high)

    def test_fifo_across_lots_and_repeated_product(self):
        with transaction.atomic():
            r = allocation.reserve([(self.high, D("70")), (self.low, D("5")), (self.high, D("50"))])
        self.assertEqual([(t.lot.pk, t.qty_kg) for t in r.takes[0]], [(self.lot_high.pk, D("70"))])
        self.assertEqual([(t.lot.pk, t.qty_kg) for t in r.takes[2]],
                         [(self.lot_high.pk, D("30")), (self.newer.pk, D("20"))])
        self.assertEqual(r.line_cost(1), D("5") * self.lot_low.unit_cogs_idr)

    def test_reserve_moves_nothing_until_commit(self):
        with transaction.atomic():
            r = allocation.reserve([(self.high, D("10"))])
            self.lot_high.refresh_from_db()
            self.assertEqual(self.lot_high.qty_remaining_kg, D("100"))
            r.commit(MT.POS_SALE, "T-1", timezone.now())
        self.lot_high.refresh_from_db()
        self.assertEqual(self.lot_high.qty_remaining_kg, D("90"))
        self.assertBalanced()

    def test_shortage_counts_every_line_of_a_product(self):
        with self.assertRaises(ValidationError) as ctx:
            allocation.reserve([(self.high, D("100")), (self.high, D("41")), (self.low, D("51"))])
        self.assertEqual(len(ctx.exception.messages), 2)

    def test_restore_returns_exact_kg(self):
        with transaction.atomic():
            r = allocation.reserve([(self.high, D("120"))])
            r.commit(MT.INVOICE_SALE, "INV-1", timezone.now())
        allocs = [type("A", (), {"lot_id": t.lot.pk, "qty_kg": t.qty_kg})() for t in r.takes[0]]
        with transaction.atomic():
            allocation.restore(allocs, MT.INVOICE_VOID, "VOID INV-1", timezone.now())
        self.assertEqual(self.high.stock_kg, D("140"))
        self.assertEqual(services.check_mass_balance(), [])
