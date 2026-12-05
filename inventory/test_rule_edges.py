"""Spoilage reversal against opname (TDD pass, 2026-11-23)."""

from datetime import date, datetime, timedelta
from decimal import Decimal as D
from unittest import mock

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from farm import services as farm
from farm.bootstrap import ROLE_MANAGER
from farm.models import CropCycle, FarmElement, Variety
from inventory.services import approve_count, record_count, record_spoilage, reject_count, reverse_spoilage
from inventory.models import SpoilageRecord
from pos.tests import make_user


class SpoilageReversalVsOpnameTests(TestCase):
    def setUp(self):
        self.mgr = make_user("m", ROLE_MANAGER)
        el = FarmElement.objects.create(name="E", element_type="OPEN_FIELD", area_m2=1)
        cycle = CropCycle.objects.create(element=el, variety=Variety.objects.create(name="V", crop="C"),
                                         planting_start_date=date(2026, 8, 1), stage=CropCycle.Stage.HARVESTING)
        other = CropCycle.objects.create(element=el, variety=Variety.objects.create(name="W", crop="C"),
                                         planting_start_date=date(2026, 8, 1), stage=CropCycle.Stage.HARVESTING)
        self.lot = farm.record_harvest(cycle, 10, 0).lots.get()
        self.other_lot = farm.record_harvest(other, 10, 0).lots.get()

    def test_opname_write_off_cannot_be_reversed_even_with_a_coarse_clock(self):
        # Windows clocks tick in ~15 ms steps: the write-off and the approval can share one timestamp
        fixed = timezone.now()
        count = record_count(self.lot.product, 7, self.mgr)
        with mock.patch("django.utils.timezone.now", return_value=fixed):
            approve_count(count, self.mgr)
        write_off = SpoilageRecord.objects.get(notes=f"Opname #{count.pk}")
        with self.assertRaises(ValidationError):
            reverse_spoilage(write_off, self.mgr, "salah")

    def test_opname_of_another_product_does_not_block(self):
        rec = record_spoilage(self.lot, 1, "ROT", recorded_at=timezone.now() - timedelta(days=1))
        approve_count(record_count(self.other_lot.product, 9, self.mgr), self.mgr)
        reverse_spoilage(rec, self.mgr, "salah lot")
        self.lot.refresh_from_db()
        self.assertEqual(self.lot.qty_remaining_kg, D("10"))

    def test_rejected_opname_does_not_block(self):
        rec = record_spoilage(self.lot, 1, "ROT", recorded_at=timezone.now() - timedelta(days=1))
        reject_count(record_count(self.lot.product, 5, self.mgr), self.mgr, "hitung ulang")
        reverse_spoilage(rec, self.mgr, "salah lot")

    def test_opname_approved_before_the_spoilage_does_not_block(self):
        approve_count(record_count(self.lot.product, 10, self.mgr), self.mgr)
        rec = record_spoilage(self.lot, 1, "ROT")
        reverse_spoilage(rec, self.mgr, "salah lot")

    def test_write_off_stays_final_when_its_opname_looks_older(self):
        # Final because the opname made it, whatever the timestamps say
        from inventory.models import StockCount

        count = approve_count(record_count(self.lot.product, 7, self.mgr), self.mgr)
        StockCount.objects.filter(pk=count.pk).update(decided_at=timezone.now() - timedelta(hours=1))  # clock skew
        write_off = SpoilageRecord.objects.get(lot=self.lot, reason="SHRINKAGE")
        with self.assertRaisesMessage(ValidationError, "opname"):
            reverse_spoilage(write_off, self.mgr, "salah")

    def test_backfill_links_only_write_offs_of_the_counted_product(self):
        from importlib import import_module

        from django.apps import apps

        count = approve_count(record_count(self.lot.product, 7, self.mgr), self.mgr)
        SpoilageRecord.objects.update(stock_count=None)  # as before migration 0009
        stray = record_spoilage(self.other_lot, 1, "SHRINKAGE", notes=f"Opname #{count.pk}")  # other product
        import_module("inventory.migrations.0009_spoilage_stock_count").link_opname_write_offs(apps, None)
        self.assertEqual(SpoilageRecord.objects.get(lot=self.lot).stock_count_id, count.pk)
        stray.refresh_from_db()
        self.assertIsNone(stray.stock_count_id)
