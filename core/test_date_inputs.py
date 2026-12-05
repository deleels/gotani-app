"""A prefilled native date input must carry an ISO value in every language: the Indonesian d-m-Y value made the
browser and the date picker fall back to 1 January (critique 2026-11-23)."""

import importlib
import inspect

from django import forms
from django.test import TestCase
from django.utils import timezone, translation

from core.forms import DateInput
from farm.forms import ExpenseForm

FORM_MODULES = ["core.forms", "farm.forms", "farm.views_trials", "invoicing.forms", "reports.views"]


class DateInputTests(TestCase):
    def test_today_renders_iso_in_indonesian(self):
        today = timezone.localdate()
        with translation.override("id"):
            html = str(ExpenseForm()["date_incurred"])
        self.assertIn(f'value="{today:%Y-%m-%d}"', html)
        self.assertIn('type="date"', html)

    def test_indonesian_typed_value_still_parses(self):
        field = forms.DateField(widget=DateInput())
        with translation.override("id"):
            self.assertEqual(field.clean("23-11-2026").isoformat(), "2026-11-23")
            self.assertEqual(field.clean("2026-11-23").isoformat(), "2026-11-23")

    def test_every_date_field_uses_the_iso_widget(self):
        for name in FORM_MODULES:
            module = importlib.import_module(name)
            for _, cls in inspect.getmembers(module, inspect.isclass):
                if not issubclass(cls, forms.BaseForm) or cls.__module__ != name:
                    continue
                for fname, field in cls.base_fields.items():
                    if type(field) is forms.DateField:
                        self.assertIsInstance(field.widget, DateInput, f"{cls.__name__}.{fname}")
