"""Edge cases of the riskiest business rules, tested at their service seams (TDD pass, 2026-11-23)."""

from datetime import date
from decimal import Decimal as D

from django.contrib.auth.models import Group, User
from django.core.exceptions import ValidationError
from django.test import TestCase

from farm import services
from farm.bootstrap import ROLE_MANAGER, ensure_expense_categories
from farm.models import Expense, ExpenseCategory, FarmElement, Variety


def make_user(name, role):
    u = User.objects.create_user(name, password="x")
    u.groups.add(Group.objects.get_or_create(name=role)[0])
    return u


class SharedExpenseSplitTests(TestCase):
    """A cycle-less element bill over several active crops."""

    def setUp(self):
        ensure_expense_categories(ExpenseCategory)
        self.mgr = make_user("mgr", ROLE_MANAGER)
        self.gh = FarmElement.objects.create(name="GH", element_type="GREENHOUSE", area_m2=D("300"))
        v = Variety.objects.create(name="Selada", crop="Selada")
        self.a = services.start_cycle(self.gh, v, date(2026, 10, 1))  # blank: the rest (150 m²)
        self.b = services.start_cycle(self.gh, v, date(2026, 10, 5), area_m2="100")
        self.c = services.start_cycle(self.gh, v, date(2026, 10, 9), area_m2="50")

    def bill(self, amount):
        return Expense.objects.create(category=ExpenseCategory.objects.get(code="UTILITAS"), scope="ELEMENT",
                                      element=self.gh, amount_idr=D(amount))

    def parts(self):
        return [(p.cycle_id, p.amount_idr) for p in Expense.objects.filter(element=self.gh).order_by("pk")]

    def test_three_crops_split_by_area_with_blank_one_taking_the_rest(self):
        services.approve_expense(self.bill("100000"), self.mgr)
        self.assertEqual(self.parts(), [(self.a.pk, D("50000.00")), (self.b.pk, D("33333.33")),
                                        (self.c.pk, D("16666.67"))])

    def test_rounding_remainder_lands_on_the_last_part(self):
        # 100.01 by 3:2:1 rounds to 50.01 + 33.34 + 16.67 = 100.02; the last part takes 16.66 instead
        services.approve_expense(self.bill("100.01"), self.mgr)
        amounts = [a for _, a in self.parts()]
        self.assertEqual(amounts, [D("50.01"), D("33.34"), D("16.66")])

    def test_revert_after_one_crop_closed_merges_whole_bill(self):
        exp = self.bill("90000")
        services.approve_expense(exp, self.mgr)
        services.close_cycle(self.c, actor=self.mgr)
        part_c = Expense.objects.get(cycle=self.c)
        services.revert_expense_to_pending(part_c, self.mgr)
        self.assertEqual(self.parts(), [(None, D("90000.00"))])
        self.assertEqual(Expense.objects.get(element=self.gh).status, "PENDING")

    def test_reapproval_after_close_splits_over_remaining_crops_only(self):
        exp = self.bill("90000")
        services.approve_expense(exp, self.mgr)
        services.close_cycle(self.c, actor=self.mgr)
        services.revert_expense_to_pending(exp, self.mgr)
        services.approve_expense(Expense.objects.get(element=self.gh), self.mgr)
        # c closed: a now has the rest beside b (200 m²), b 100 m² -> 60.000 / 30.000
        self.assertEqual(self.parts(), [(self.a.pk, D("60000.00")), (self.b.pk, D("30000.00"))])

    def test_split_part_cannot_be_deleted_and_worker_cannot_approve(self):
        from django.core.exceptions import PermissionDenied

        from farm.bootstrap import ROLE_WORKER

        exp = self.bill("1000")
        with self.assertRaises(PermissionDenied):
            services.approve_expense(exp, make_user("w", ROLE_WORKER))
        services.approve_expense(exp, self.mgr)
        with self.assertRaises(ValidationError):
            services.delete_expense(Expense.objects.get(cycle=self.b), self.mgr)


class StageUndoTests(TestCase):
    """Undo the last advance, up to 3 Asia/Jakarta calendar days, while nothing new was recorded."""

    def setUp(self):
        from farm.bootstrap import ensure_preharvest_checklist
        from farm.models import CropCycle, PreHarvestChecklistItem

        ensure_expense_categories(ExpenseCategory)
        ensure_preharvest_checklist(PreHarvestChecklistItem)
        self.Stage = CropCycle.Stage
        self.mgr = make_user("mgr", ROLE_MANAGER)
        el = FarmElement.objects.create(name="Lahan", element_type="OPEN_FIELD", area_m2=D("500"))
        self.cycle = services.start_cycle(el, Variety.objects.create(name="Cabai", crop="Cabai"), date(2026, 10, 1))

    def advance_at(self, utc_moment):
        from core.models import AuditLog

        services.advance_cycle_stage(self.cycle, self.Stage.SPROUTING, actor=self.mgr)
        AuditLog.objects.filter(action="STAGE_ADVANCE").update(created_at=utc_moment)

    def test_window_counts_jakarta_calendar_days_not_utc(self):
        from datetime import datetime, timezone as tz

        # 00:30 on 10 Nov in Jakarta is still 9 Nov in UTC
        self.advance_at(datetime(2026, 11, 9, 17, 30, tzinfo=tz.utc))
        self.assertIsNone(services.stage_undo_block(self.cycle, today=date(2026, 11, 13))[1])
        self.assertIsNotNone(services.stage_undo_block(self.cycle, today=date(2026, 11, 14))[1])

    def test_late_evening_jakarta_advance_counts_from_that_day(self):
        from datetime import datetime, timezone as tz

        # 23:30 on 10 Nov in Jakarta = 16:30 UTC; day 13 is the last allowed
        self.advance_at(datetime(2026, 11, 10, 16, 30, tzinfo=tz.utc))
        self.assertIsNone(services.stage_undo_block(self.cycle, today=date(2026, 11, 13))[1])
        self.assertIsNotNone(services.stage_undo_block(self.cycle, today=date(2026, 11, 14))[1])

    def test_harvest_blocks_undo_of_harvesting(self):
        services.advance_cycle_stage(self.cycle, self.Stage.HARVESTING, actor=self.mgr, allow_skip=True)
        services.record_harvest(self.cycle, "10", user=self.mgr)
        with self.assertRaises(ValidationError):
            services.undo_last_advance(self.cycle, self.mgr, "salah")

    def test_preharvest_check_blocks_undo(self):
        from farm.models import PreHarvestChecklistItem

        services.advance_cycle_stage(self.cycle, self.Stage.FRUITING, actor=self.mgr, allow_skip=True)
        services.record_preharvest_check(self.cycle, PreHarvestChecklistItem.objects.all(), user=self.mgr)
        with self.assertRaises(ValidationError):
            services.undo_last_advance(self.cycle, self.mgr, "salah")

    def test_new_expense_on_cycle_blocks_undo(self):
        services.advance_cycle_stage(self.cycle, self.Stage.SPROUTING, actor=self.mgr)
        services.create_expense(ExpenseCategory.objects.get(code="LAINNYA"), "ELEMENT", "5000",
                                element=self.cycle.element, cycle=self.cycle)
        with self.assertRaises(ValidationError):
            services.undo_last_advance(self.cycle, self.mgr, "salah")

    def test_skip_undo_goes_back_to_where_it_was(self):
        services.advance_cycle_stage(self.cycle, self.Stage.FLOWERING, actor=self.mgr, allow_skip=True)
        services.undo_last_advance(self.cycle, self.mgr, "lewat terlalu jauh")
        self.cycle.refresh_from_db()
        self.assertEqual(self.cycle.stage, self.Stage.PLANTING)
