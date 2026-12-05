"""Verify lot and input mass-balance invariants on every farm. Exits non-zero on failure."""

from django.core.management.base import BaseCommand, CommandError

from core.models import Farm
from core.tenancy import active_farm
from inventory.services import check_mass_balance, mass_balance_summary


class Command(BaseCommand):
    help = "Check that every lot and input item balances against its append-only ledger, farm by farm."

    def handle(self, *args, **options):
        errors, totals = [], {"lots": 0, "ledger_rows": 0, "open_kg": 0, "input_items": 0}
        seen_links = False
        for farm in Farm.all_farms.order_by("pk"):
            with active_farm(farm):
                found = check_mass_balance()
                if seen_links:  # cross-farm link checks are global; report them once
                    found = [e for e in found if e not in errors]
                errors += [f"[{farm.code}] {e}" for e in found]
                seen_links = True
                s = mass_balance_summary()
                for k in totals:
                    totals[k] += s[k]
        if errors:
            for error in errors:
                self.stderr.write(self.style.ERROR(f"✗ {error}"))
            raise CommandError(f"Mass balance FAILED: {len(errors)} pelanggaran.")
        self.stdout.write(
            self.style.SUCCESS(
                f"Mass balance OK: {totals['lots']} lot, {totals['ledger_rows']} baris ledger stok, "
                f"{totals['open_kg']} kg tersedia, {totals['input_items']} input."
            )
        )
