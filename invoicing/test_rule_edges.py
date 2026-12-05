"""Buyer credit through voids and allocation removal (TDD pass, 2026-11-23)."""

from datetime import timedelta
from decimal import Decimal as D

from django.core.exceptions import ValidationError

from invoicing import services as inv
from invoicing.models import Invoice
from invoicing.tests import TODAY, InvoiceFixtures
from pos.tests import NOON


class CreditThroughVoidsTests(InvoiceFixtures):
    def setUp(self):
        super().setUp()
        self.a = self.issue(self.draft([(self.high, 10, None)]), issue_date=TODAY)  # 200.000

    def pay(self, amount, allocations=()):
        return inv.record_payment(self.manager, self.buyer, amount_idr=amount, method="TRANSFER", paid_on=TODAY,
                                  allocations=allocations)

    def test_void_of_partly_paid_invoice_returns_money_to_credit_for_the_next_one(self):
        self.pay(80000, [(self.a, 80000)])
        self.assertEqual(inv.buyer_credit(self.buyer), D("0"))
        inv.void_invoice(self.a, self.manager, reason="CUSTOMER_CANCELLED", now=NOON)
        self.assertEqual(inv.buyer_credit(self.buyer), D("80000.00"))
        b = self.issue(self.draft([(self.high, 3, None)]), issue_date=TODAY)  # 60.000
        inv.apply_credit(self.manager, self.buyer, b, 60000)
        b.refresh_from_db()
        self.assertEqual(b.payment_status(TODAY), Invoice.PaymentStatus.PAID)
        self.assertEqual(inv.buyer_credit(self.buyer), D("20000.00"))

    def test_credit_cannot_overpay_an_invoice(self):
        self.pay(300000)
        with self.assertRaises(ValidationError):
            inv.apply_credit(self.manager, self.buyer, self.a, 200001)
        inv.apply_credit(self.manager, self.buyer, self.a, 200000)
        self.assertEqual(inv.buyer_credit(self.buyer), D("100000.00"))

    def test_payment_void_needs_allocation_removed_first_and_leaves_no_credit(self):
        p = self.pay(50000, [(self.a, 50000)])
        with self.assertRaises(ValidationError):
            inv.void_payment(self.owner, p, "salah buyer")
        inv.remove_allocation(self.manager, p.allocations.get(), "salah buyer")
        self.assertEqual(inv.buyer_credit(self.buyer), D("50000.00"))
        inv.void_payment(self.owner, p, "salah buyer")
        self.assertEqual(inv.buyer_credit(self.buyer), D("0"))
        self.a.refresh_from_db()
        self.assertEqual(self.a.outstanding_idr, D("200000.00"))

    def test_voided_payment_cannot_be_allocated_or_spent_as_credit(self):
        p = self.pay(50000)
        inv.void_payment(self.owner, p, "dobel")
        with self.assertRaises(ValidationError):
            inv.allocate_payment(self.manager, p, self.a, 1000)
        with self.assertRaises(ValidationError):
            inv.apply_credit(self.manager, self.buyer, self.a, 1000)

    def test_allocation_cannot_be_moved_onto_a_void_invoice(self):
        p = self.pay(50000)
        inv.void_invoice(self.a, self.manager, reason="CUSTOMER_CANCELLED", now=NOON)
        with self.assertRaises(ValidationError):
            inv.allocate_payment(self.manager, p, self.a, 1000)
