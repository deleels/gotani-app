from django.test import SimpleTestCase
from django.utils import translation

from core.views import _local_dates


class AuditSummaryDatesTest(SimpleTestCase):
    def test_iso_dates_in_old_summaries_show_in_the_named_format(self):
        with translation.override("id"):
            self.assertEqual(_local_dates("Panen 2026-11-20 dicatat"), "Panen 20 Nov 2026 dicatat")
            self.assertEqual(_local_dates("Buka 2026-11-21T08:30:00+07:00"), "Buka 21 Nov 2026 08:30")

    def test_other_text_is_left_alone(self):
        self.assertEqual(_local_dates("INV-GT-202611-0001 · 2026-13-40"), "INV-GT-202611-0001 · 2026-13-40")
        self.assertEqual(_local_dates(""), "")
