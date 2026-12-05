"""Invoice list without the ⋯ menu; number, buyer and payment status are links."""

from django.urls import reverse

from invoicing.models import Buyer
from invoicing.tests import InvoiceFixtures


class InvoiceListLinkTests(InvoiceFixtures):
    def test_buyer_and_unpaid_pill_link_and_no_row_menu(self):
        issued = self.issue(self.draft([(self.high, 1, None)]))
        self.draft([(self.low, 1, None)])
        self.client.force_login(self.manager)
        page = self.client.get(reverse("invoicing:invoices"), {"tab": "all"})
        self.assertContains(page, reverse("invoicing:buyer_detail", args=[self.buyer.pk]))
        pay = reverse("invoicing:buyer_payment_new", args=[self.buyer.pk]) + f"?invoice={issued.pk}"
        self.assertContains(page, pay, count=1)  # the draft's pill is plain text
        self.assertNotContains(page, "gtPlaceMenu")

    def test_payment_form_puts_the_invoice_first_and_ignores_another_buyers(self):
        first = self.issue(self.draft([(self.high, 1, None)]))
        second = self.issue(self.draft([(self.low, 1, None)]))
        other = Buyer.objects.create(name="Pembeli Lain")
        self.client.force_login(self.manager)
        url = reverse("invoicing:buyer_payment_new", args=[self.buyer.pk])
        rows = self.client.get(url, {"invoice": second.pk}).context["open_invoices"]
        self.assertEqual([r.pk for r in rows][:2], [second.pk, first.pk])
        foreign = self.client.get(reverse("invoicing:buyer_payment_new", args=[other.pk]), {"invoice": first.pk})
        self.assertEqual(foreign.status_code, 200)
        self.assertNotIn(first.pk, [r.pk for r in foreign.context["open_invoices"]])
