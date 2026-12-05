"""Expected drawer cash across every kind of cash flow (TDD pass, 2026-11-23)."""

from datetime import date
from decimal import Decimal as D

from django.core.exceptions import ValidationError

from farm.models import ExpenseCategory
from inventory.models import Product
from pos import services
from pos.tests import NOON, PosFixtures


class DrawerCashTests(PosFixtures):
    def setUp(self):
        super().setUp()
        services.close_shift(services.current_shift(), self.cashier, {})
        self.shift = services.open_shift(self.cashier, 100000)

    def expected(self):
        return services.shift_summary(self.shift)["expected"]

    def drawer_payment(self, amount):
        from invoicing import services as inv

        buyer = inv.create_buyer(self.manager, name="Resto")
        return inv.record_payment(self.manager, buyer, amount_idr=amount, method="CASH", paid_on=date(2026, 11, 19),
                                  into_drawer=True)

    def test_all_six_flows_in_one_shift(self):
        order = self.sell({self.high.pk: 1})  # +20.000
        self.sell({self.low.pk: 1}, method="QRIS")  # not cash
        services.add_cash_movement(self.shift, self.cashier, "TOP_UP", 50000)  # +50.000
        self.drawer_payment(10000)  # +10.000
        services.add_cash_movement(self.shift, self.cashier, "DEPOSIT", 30000)  # -30.000
        services.add_cash_movement(self.shift, self.cashier, "EXPENSE", 5000, "tali",
                                   category=ExpenseCategory.objects.get(code="LAINNYA"))  # -5.000
        services.void_order(order, self.manager, reason="CUSTOMER_CANCELLED", now=NOON)  # -20.000
        self.assertEqual(self.expected(), D("125000"))

    def test_voided_invoice_payment_takes_its_cash_back_out(self):
        from invoicing import services as inv

        payment = self.drawer_payment(10000)
        self.assertEqual(self.expected(), D("110000"))
        inv.void_payment(self.owner, payment, "salah catat")
        self.assertEqual(self.expected(), D("100000"))

    def test_each_cash_sale_counts_in_whole_rupiah(self):
        Product.objects.filter(pk=self.high.pk).update(selling_price_idr=D("15555"))
        self.sell({self.high.pk: D("0.5")})  # 7.777,50 -> 7.778
        self.sell({self.high.pk: D("0.5")})  # 7.778 again, not 15.555 for both
        self.assertEqual(self.expected(), D("115556"))

    def test_deposit_refusal_names_both_amounts(self):
        with self.assertRaisesMessage(ValidationError, "seharusnya Rp100.000, kurang untuk setoran Rp150.000."):
            services.add_cash_movement(self.shift, self.cashier, "DEPOSIT", 150000)

    def test_cash_refund_cannot_exceed_drawer(self):
        order = self.sell({self.high.pk: 10})  # +200.000
        services.add_cash_movement(self.shift, self.cashier, "DEPOSIT", 300000)  # drawer now empty
        with self.assertRaisesMessage(ValidationError, "Rp200.000. Tambah modal dulu"):
            services.void_order(order, self.manager, reason="CUSTOMER_CANCELLED", now=NOON)

    def test_payment_void_cannot_take_more_than_drawer_holds(self):
        from invoicing import services as inv

        payment = self.drawer_payment(10000)
        services.add_cash_movement(self.shift, self.cashier, "DEPOSIT", 110000)  # drawer now empty
        with self.assertRaisesMessage(ValidationError, "pembatalan pembayaran Rp10.000. Tambah modal dulu"):
            inv.void_payment(self.owner, payment, "salah catat")
