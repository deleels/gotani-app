"""Idempotent IPB demo dataset, 90 days ending today.

* **ATP IPB** (Komersial, code ATP; outlet "Think Fresh"): GH Melon 320 m², nursery, NFT hydroponics, two organic
 open fields, jambu kristal and pepaya calina orchards. Short leafy cycles (pakcoy, selada, kangkung, bayam) in
 sequence, melon Golden Alisha (one closed cycle with unabsorbed cost, one young), jambu and pepaya harvesting
 in repeated batches. Inputs and usage, expenses in every state, spoilage, ~150 to 200 POS sales (more at
 weekends) and invoices in every status to invented resellers, a supermarket, a hotel and a restaurant.
* **Kebun Percobaan Cikabayan IPB** (Riset, code KBC): collection blocks (durian, kopi, kelapa sawit), Trial Plot A
 (cayenne varieties × 25/50/75% paranet, RAK, 3 replicates, 5 sample plants, weekly height and leaf counts and a
 yield round), Trial Plot B (IPB melon line vs Alisha F1, cycle treatment only), Trial Plot C (kangkung and caisin
 on AB Mix vs NPK 15-15-15), and kangkung on two blocks with different fertiliser for the cycle comparison.
 Research harvests make no stock; no sales.

Buyer and staff names are invented. Every quantity goes through the domain services in time order, so both farms
pass `check_mass_balance`. Reference data is found by natural key; each farm's history is written once.
"""

import math
import os
import random
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from core.models import Farm, Membership, ScaleCertificate
from core.services import default_language_for_role, get_user_profile
from core.tenancy import active_farm
from farm import services as farm
from farm import trials
from farm.bootstrap import (
    ROLE_CASHIER,
    ROLE_MANAGER,
    ROLE_OWNER,
    ROLE_WORKER,
    ensure_expense_categories,
    ensure_preharvest_checklist,
    ensure_role_groups,
)
from farm.models import (
    ActivityLog,
    CropCycle,
    Expense,
    ExpenseCategory,
    FarmElement,
    HarvestBatch,
    InputItem,
    ObservationVariable,
    PreHarvestChecklistItem,
    Unit,
    Variety,
)
from inventory import services as inventory
from inventory.models import Grade, Product, SpoilageRecord
from invoicing import services as invoicing
from invoicing.models import Buyer, Invoice, PaymentAccount
from pos import services as pos
from pos.models import SaleOrder

D = Decimal
S = CropCycle.Stage
A = ActivityLog.ActivityType
E = FarmElement.ElementType
GROWTH = [S.SPROUTING, S.TRANSPLANTING, S.VEGETATIVE, S.FLOWERING, S.FRUITING, S.HARVESTING]
LEAFY = [S.SPROUTING, S.VEGETATIVE, S.HARVESTING]
HISTORY_DAYS = 90

# username, first name, last name, {farm code: role}  (invented names)
DEMO_USERS = [
    ("owner", "Dewi", "Anggraini", {"ATP": ROLE_OWNER, "KBC": ROLE_OWNER}),
    ("manager", "Budi", "Santoso", {"ATP": ROLE_MANAGER, "KBC": ROLE_MANAGER}),
    ("worker", "Agus", "Setiawan", {"ATP": ROLE_WORKER, "KBC": ROLE_WORKER}),
    ("cashier", "Siti", "Rahmawati", {"ATP": ROLE_CASHIER}),
    ("peneliti", "Rizky", "Pratama", {"KBC": ROLE_WORKER}),
]

FARMS = {
    "ATP": {"name": "ATP IPB · Think Fresh", "kind": Farm.Kind.COMMERCIAL, "phone": "0251-000-0001",
            "address": "Jl. Carang Pulang No. 1, Desa Cikarawang, Kec. Dramaga, Kab. Bogor",
            "latitude": D("-6.548259"), "longitude": D("106.732361")},
    "KBC": {"name": "Kebun Percobaan Cikabayan IPB", "kind": Farm.Kind.RESEARCH, "phone": "",
            "address": "Kampus IPB Dramaga, Kab. Bogor", "latitude": D("-6.551540"), "longitude": D("106.715380")},
}


def square(lat, lon, side_m):
    """A square polygon of `side_m` metres centred on the pin (no API call at seed time)."""
    dlat = side_m / 2 / 111320
    dlon = side_m / 2 / (111320 * math.cos(math.radians(lat)))
    lat, lon = float(lat), float(lon)
    ring = [[lon - dlon, lat - dlat], [lon + dlon, lat - dlat], [lon + dlon, lat + dlat], [lon - dlon, lat + dlat]]
    return {"type": "Polygon", "coordinates": [ring + [ring[0]]]}


class Timeline:
    """Shared helpers: events queued per farm and run in time order inside that farm."""

    def __init__(self, cmd, farm_obj):
        self.cmd, self.farm, self.now = cmd, farm_obj, cmd.now
        self.events, self.cycles = [], {}
        self.rng = random.Random(2026 + farm_obj.pk)
        self.users = cmd.users

    def at(self, days_ago, hour=8, minute=0):
        day = timezone.localdate(self.now) - timedelta(days=days_ago)
        ts = timezone.make_aware(datetime.combine(day, time(hour, minute)))
        if ts > self.now:  # today's later events squeeze into the gap before now, in time-of-day order
            base = self.now.replace(second=0, microsecond=0)
            ts = base + (self.now - base) * ((hour * 60 + minute) / (24 * 60))
        return ts

    def on(self, days_ago, hour, fn, minute=0):
        self.events.append((self.at(days_ago, hour, minute), len(self.events), fn))

    def run(self):
        for _ts, _seq, fn in sorted(self.events, key=lambda e: (e[0], e[1])):
            fn(_ts)

    # --- farm operations -------------------------------------------------------------
    def start(self, key, element, variety, days_ago, planted=None, expected=None, unit="PLANT", treatment="", area=None):
        def run(ts):
            self.cycles[key] = farm.start_cycle(self.elements[element], self.varieties[variety], timezone.localdate(ts),
                                                planted_qty=planted, planted_unit=unit,
                                                expected_yield_kg=D(expected) if expected else None, treatment=treatment,
                                                area_m2=area)
        self.on(days_ago, 6, run)

    def stages(self, key, first, last, stages=GROWTH):
        step = (first - last) / max(len(stages) - 1, 1)
        for i, stage in enumerate(stages):
            self.on(round(first - i * step), 6, lambda ts, stage=stage: farm.advance_cycle_stage(self.cycles[key], stage, allow_skip=True), 30)

    def activity(self, key, days_ago, kind, item=None, qty="0", method="", notes="", finding="", severity=""):
        def run(ts):
            it = self.items[item] if item else None
            farm.log_activity(self.cycles[key], kind, quantity=D(qty),
                              unit=it.unit if it else (Unit.L if kind == A.IRRIGATION else ""), input_item=it,
                              application_method=method, notes=notes, duration_minutes=(40 if kind == A.IRRIGATION else None),
                              logged_at=ts, limit_backdate=False, finding=finding, severity=severity,
                              user=self.users["worker"])
        self.on(days_ago, 7, run, 30)

    def check(self, key, days_ago, n_items=None):
        def run(ts):
            items = list(PreHarvestChecklistItem.objects.filter(is_active=True))[:n_items]
            farm.record_preharvest_check(self.cycles[key], items, user=self.users["worker"], recorded_at=ts)
        self.on(days_ago, 7, run)

    def close(self, key, days_ago):
        def run(ts):
            cycle = farm.close_cycle(self.cycles[key])
            CropCycle.objects.filter(pk=cycle.pk).update(closed_at=ts)
        self.on(days_ago, 17, run)

    def harvest(self, key, days_ago, high, low, loss="0"):
        self.on(days_ago, 6, lambda ts: farm.record_harvest(self.cycles[key], D(high), D(low), D(loss), harvested_at=ts,
                                                            user=self.users["worker"]), 45)

    def purchase(self, days_ago, item, qty, cost, supplier):
        self.on(days_ago, 7, lambda ts: farm.record_input_purchase(self.items[item], D(qty), D(cost), supplier=supplier,
                                                                   purchased_at=ts, user=self.users["manager"]))

    def expense(self, days_ago, code, amount, narration, key=None, element=None, decision="approve", vendor="", payment="CASH"):
        def run(ts):
            if key:
                cycle = self.cycles[key]
                scope, el = Expense.Scope.ELEMENT, cycle.element
            elif element:
                cycle, scope, el = None, Expense.Scope.ELEMENT, self.elements[element]
            else:
                cycle, scope, el = None, Expense.Scope.GENERAL, None
            e = farm.create_expense(self.categories[code], scope, D(amount), element=el, cycle=cycle, vendor=vendor,
                                    narration=narration, date_incurred=timezone.localdate(ts), payment_method=payment)
            if decision == "approve":
                farm.approve_expense(e, self.users["manager"])
            elif decision == "reject":
                farm.reject_expense(e, self.users["manager"])
            if decision != "pending":
                Expense.objects.filter(pk=e.pk).update(approved_at=ts)
        self.on(days_ago, 12, run)


class Command(BaseCommand):
    help = "Seed the IPB demo: ATP IPB (commercial) and Kebun Percobaan Cikabayan IPB (research), 90 days of history."

    def add_arguments(self, parser):
        parser.add_argument("--only", default="", metavar="CODE",
                            help="Seed only these demo farms, by code, comma separated: ATP (commercial), KBC (research). "
                                 "Default: both.")

    @transaction.atomic
    def handle(self, *args, **options):
        self.now = timezone.now()
        self.codes = self._codes(options.get("only") or "")
        ensure_role_groups(Group)
        self.farms = self._farms()
        self.users = self._users()
        builders = {"ATP": self._atp, "KBC": self._kbc}
        for code in self.codes:
            builder = builders[code]
            with active_farm(self.farms[code]):
                ensure_expense_categories(ExpenseCategory)
                ensure_preharvest_checklist(PreHarvestChecklistItem)
                trials.ensure_observation_variables()
                if HarvestBatch.objects.exists() or SaleOrder.objects.exists():
                    self.stdout.write(f"{code}: riwayat sudah ada, dilewati (idempoten).")
                elif CropCycle.objects.exists():
                    raise CommandError(f"{code}: kebun berisi siklus tanpa riwayat panen. Kosongkan dulu (`python manage.py "
                                       "flush`) lalu jalankan seed_demo lagi.")
                else:
                    builder()
                errors = inventory.check_mass_balance()
                if errors:
                    raise CommandError(f"{code}: pelanggaran mass balance: " + "; ".join(errors))
        self.stdout.write(self.style.SUCCESS(self._summary()))

    # ------------------------------------------------------------------ reference data
    @staticmethod
    def _codes(only: str) -> list[str]:
        """The farm codes to seed, in FARMS order; blank means all of them."""
        wanted = {c.strip().upper() for c in only.split(",") if c.strip()}
        unknown = wanted - FARMS.keys()
        if unknown:
            raise CommandError(f"{', '.join(sorted(unknown))}: kode kebun demo tidak dikenal. Pakai {', '.join(FARMS)}.")
        return [c for c in FARMS if not wanted or c in wanted]

    def _farms(self):
        out = {}
        first = Farm.all_farms.order_by("pk").first()
        for code, spec in FARMS.items():
            if code not in self.codes:
                continue
            obj = Farm.all_farms.filter(code=code).first()
            if obj is None and code == "ATP" and first is not None and not SaleOrder.all_farms.filter(farm=first).exists() \
                    and not CropCycle.all_farms.filter(element__farm=first).exists():
                obj = first  # a fresh install's default farm becomes ATP
            if obj is None:
                obj = Farm.all_farms.create(code=code, name=spec["name"])
            for k, v in spec.items():
                setattr(obj, k, v)
            obj.code, obj.is_active = code, True
            obj.save()
            out[code] = obj
        return out

    def _users(self):
        User = get_user_model()
        # Demo accounts start on the shared temporary password and must change it, unless DEMO_PASSWORD is set.
        password = os.environ.get("DEMO_PASSWORD") or settings.STAFF_TEMP_PASSWORD
        must_change = password == settings.STAFF_TEMP_PASSWORD
        users = {}
        for username, first, last, all_roles in DEMO_USERS:
            roles = {code: role for code, role in all_roles.items() if code in self.codes}
            if not roles:
                continue  # Only memberships on skipped farms, so the account is not created
            user, created = User.objects.get_or_create(username=username, defaults={
                "first_name": first, "last_name": last, "is_staff": ROLE_OWNER in roles.values() or ROLE_MANAGER in roles.values()})
            if created:
                user.set_password(password)
                user.save(update_fields=["password"])
                profile = get_user_profile(user)
                profile.language = default_language_for_role(next(iter(roles.values())))
                profile.must_change_password = must_change
                profile.save(update_fields=["language", "must_change_password"])
            for code, role in roles.items():
                Membership.objects.update_or_create(user=user, farm=self.farms[code], defaults={"role": role})
            user.groups.clear()
            users[username] = user
        return users

    def _reference(self, t, varieties, elements, items):
        t.varieties = {name: Variety.objects.get_or_create(name=name, defaults={"crop": crop, "days_to_harvest": days,
                                                                               "kc": D(kc) if kc else None})[0]
                       for name, crop, days, kc in varieties}
        t.elements = {name: FarmElement.objects.get_or_create(name=name, defaults={"element_type": et, "area_m2": D(area)})[0]
                      for name, et, area in elements}
        t.items = {}
        for name, itype, unit, alert, phi in items:
            t.items[name] = InputItem.objects.get_or_create(name=name, defaults={"item_type": itype, "unit": unit,
                                                                                "min_alert_qty": D(alert), "phi_days": phi})[0]
        t.categories = {c.code: c for c in ExpenseCategory.objects.all()}

    def _polygon(self, name, element, side):
        from geo.models import FieldPolygon
        from geo.services import clean_geometry

        from core.tenancy import current_farm

        farm_obj = current_farm()
        if not FieldPolygon.objects.exists():
            geometry, area = clean_geometry(square(farm_obj.latitude, farm_obj.longitude, side))
            FieldPolygon.objects.create(name=name, geojson=geometry, area_ha=area,
                                        element=FarmElement.objects.filter(name=element).first())

    # ------------------------------------------------------------------ ATP IPB (commercial)
    def _atp(self):
        t = Timeline(self, self.farms["ATP"])
        MELON, PAKCOY, SELADA, KANGKUNG, BAYAM = "Melon Golden Alisha", "Pakcoy Organik", "Selada Hijau", "Kangkung", "Bayam Hijau"
        JAMBU, PEPAYA = "Jambu Kristal", "Pepaya Calina"
        self._reference(t, [
            (MELON, "Melon", 65, "1.00"), (PAKCOY, "Pakcoy", 30, "1.00"), (SELADA, "Selada", 30, "1.00"),
            (KANGKUNG, "Kangkung", 25, "1.05"), (BAYAM, "Bayam", 25, "1.00"), (JAMBU, "Jambu", 120, "0.90"),
            (PEPAYA, "Pepaya", 240, "0.90"),
        ], [
            ("GH Melon", E.GREENHOUSE, "320"), ("Nursery", E.GREENHOUSE, "768"), ("Hidroponik NFT", E.HYDROPONIC, "240"),
            ("Lahan Organik A", E.OPEN_FIELD, "1200"), ("Lahan Organik B", E.OPEN_FIELD, "1000"),
            ("Kebun Jambu Kristal", E.OPEN_FIELD, "5000"), ("Kebun Pepaya Calina", E.OPEN_FIELD, "3000"),
            ("GH Sayur Campur", E.GREENHOUSE, "400"),
        ], [
            ("AB Mix Hidroponik", InputItem.ItemType.FERTILIZER, Unit.L, "10", None),
            ("Pupuk Kompos Organik", InputItem.ItemType.FERTILIZER, Unit.KG, "100", None),
            ("NPK Mutiara 16-16-16", InputItem.ItemType.FERTILIZER, Unit.KG, "10", None),
            ("Pestisida Nabati", InputItem.ItemType.PESTICIDE, Unit.L, "2", 1),
            ("Abamektin", InputItem.ItemType.PESTICIDE, Unit.ML, "200", 3),
            ("Benih Melon Golden Alisha", InputItem.ItemType.SEED, Unit.G, "20", None),
            ("Benih Pakcoy", InputItem.ItemType.SEED, Unit.G, "50", None),
        ])
        self._polygon("GH Melon (batas)", "GH Melon", 18)
        if not ScaleCertificate.objects.exists():
            today = timezone.localdate(self.now)
            ScaleCertificate.objects.create(name="Timbangan kasir Think Fresh", tera_date=today - timedelta(days=345),
                                            valid_until=today + timedelta(days=20), notes="Tera ulang tahunan")
        if not PaymentAccount.objects.exists():
            PaymentAccount.objects.create(label="Rekening outlet (demo)", provider="Bank BNI", account_number="0000-0000-1234",
                                          holder="ATP IPB (demo)")

        prices = {(MELON, Grade.HIGH): "30000", (MELON, Grade.LOW): "20000", (PAKCOY, Grade.HIGH): "18000",
                  (PAKCOY, Grade.LOW): "10000", (SELADA, Grade.HIGH): "22000", (SELADA, Grade.LOW): "12000",
                  (KANGKUNG, Grade.HIGH): "12000", (KANGKUNG, Grade.LOW): "7000", (BAYAM, Grade.HIGH): "12000",
                  (BAYAM, Grade.LOW): "7000", (JAMBU, Grade.HIGH): "25000", (JAMBU, Grade.LOW): "15000",
                  (PEPAYA, Grade.HIGH): "12000"}  # pepaya grade B stays unpriced (hidden from Kasir)

        def set_prices(ts):
            for (variety, grade), price in prices.items():
                product, _ = Product.objects.get_or_create(variety=t.varieties[variety], grade=grade)
                inventory.set_product_price(product, D(price))
        t.on(89, 6, set_prices)

        for days, item, qty, cost, supplier in [
            (89, "AB Mix Hidroponik", "40", "45000", "Toko Tani Dramaga"), (89, "Pupuk Kompos Organik", "800", "2500", "CV Agro Lestari"),
            (89, "NPK Mutiara 16-16-16", "50", "14000", "Toko Tani Dramaga"), (89, "Pestisida Nabati", "10", "60000", "CV Agro Lestari"),
            (89, "Abamektin", "1000", "450", "Toko Tani Dramaga"), (89, "Benih Melon Golden Alisha", "100", "9000", "CV Sumber Benih"),
            (89, "Benih Pakcoy", "500", "350", "CV Sumber Benih"), (55, "AB Mix Hidroponik", "30", "47000", "Toko Tani Dramaga"),
            (45, "Pupuk Kompos Organik", "500", "2600", "CV Agro Lestari"), (30, "Benih Melon Golden Alisha", "50", "9500", "CV Sumber Benih"),
        ]:
            t.purchase(days, item, qty, cost, supplier)

        # Melon Golden Alisha in the 320 m² greenhouse: one finished cycle (~1 t), one young.
        t.start("melon1", "GH Melon", MELON, 88, planted=800, expected="1000")
        t.activity("melon1", 88, A.SEEDING, "Benih Melon Golden Alisha", "40", "Semai tray di nursery")
        t.stages("melon1", 84, 30)
        for d in (80, 70, 60, 50, 40):
            t.activity("melon1", d, A.FERTILIZER, "AB Mix Hidroponik", "4", "Fertigasi tetes")
        for d in (65, 45):
            t.activity("melon1", d, A.PESTICIDE, "Abamektin", "80", "Semprot daun")
        for d in (85, 70, 55, 40):
            t.activity("melon1", d, A.IRRIGATION, qty="900", method="Tetes")
        t.activity("melon1", 52, A.SCOUTING, notes="Kutu kebul ringan di sisi timur", finding="PEST", severity="LIGHT")
        t.check("melon1", 31)
        t.harvest("melon1", 29, "520", "130", "12")
        t.harvest("melon1", 26, "300", "80", "8")
        t.close("melon1", 24)
        t.start("melon2", "GH Melon", MELON, 21, planted=800, expected="1000")
        t.activity("melon2", 21, A.SEEDING, "Benih Melon Golden Alisha", "40", "Semai tray di nursery")
        t.stages("melon2", 18, 6, [S.SPROUTING, S.TRANSPLANTING, S.VEGETATIVE])
        t.activity("melon2", 10, A.FERTILIZER, "AB Mix Hidroponik", "3", "Fertigasi tetes")
        t.activity("melon2", 4, A.SCOUTING, notes="Pertumbuhan seragam")

        # NFT selada in sequence.
        for key, start, harvest, close in (("selada1", 87, 59, 57), ("selada2", 56, 28, 26)):
            t.start(key, "Hidroponik NFT", SELADA, start, planted=600, expected="120", unit="HOLE")
            t.stages(key, start - 3, harvest + 1, LEAFY)
            for d in range(start - 5, harvest, 7):
                t.activity(key, d, A.FERTILIZER, "AB Mix Hidroponik", "2", "Larutan NFT")
            t.check(key, harvest + 1)
            t.harvest(key, harvest, "95", "20", "4")
            t.harvest(key, harvest - 1, "25", "6", "1")
            t.close(key, close)
        t.start("selada3", "Hidroponik NFT", SELADA, 24, planted=600, expected="120", unit="HOLE")
        t.stages("selada3", 21, 9, [S.SPROUTING, S.VEGETATIVE])

        # Organic open fields: pakcoy, kangkung, bayam in rotation.
        for key, element, variety, start, harvests, close in (
            ("pakcoy1", "Lahan Organik A", PAKCOY, 86, [(57, "160", "40"), (54, "70", "18")], 52),
            ("kangkung1", "Lahan Organik A", KANGKUNG, 50, [(26, "180", "35"), (22, "90", "20")], 20),
            ("kangkung2", "Lahan Organik B", KANGKUNG, 84, [(58, "150", "30")], 56),
            ("pakcoy2", "Lahan Organik B", PAKCOY, 54, [(25, "150", "35"), (21, "60", "15")], 19),
        ):
            t.start(key, element, variety, start, planted=None, expected=None)
            if variety == PAKCOY:
                t.activity(key, start, A.SEEDING, "Benih Pakcoy", "60", "Semai bedengan")
            t.stages(key, start - 3, harvests[0][0] + 1, LEAFY)
            t.activity(key, start - 2, A.FERTILIZER, "Pupuk Kompos Organik", "120", "Tabur dasar")
            t.activity(key, start - 14, A.FERTILIZER, "Pupuk Kompos Organik", "60", "Kocor")
            t.activity(key, start - 12, A.PESTICIDE, "Pestisida Nabati", "2", "Semprot pagi")
            t.activity(key, start - 8, A.IRRIGATION, qty="2500", method="Gembor")
            t.check(key, harvests[0][0] + 1, 6)
            for d, high, low in harvests:
                t.harvest(key, d, high, low, "5")
            t.close(key, close)
        t.start("bayam1", "Lahan Organik A", BAYAM, 18)
        t.stages("bayam1", 15, 5, [S.SPROUTING, S.VEGETATIVE])
        t.start("pakcoy3", "Lahan Organik B", PAKCOY, 17)
        t.activity("pakcoy3", 17, A.SEEDING, "Benih Pakcoy", "60", "Semai bedengan")
        t.stages("pakcoy3", 14, 4, [S.SPROUTING, S.VEGETATIVE])

        # One greenhouse, three crops at once. Pakcoy keeps the rest of the house; selada is planted twice,
        # two weeks apart, on its own beds. A shared electricity bill is split by planted area when approved.
        t.start("campur_pakcoy", "GH Sayur Campur", PAKCOY, 28, planted=900)
        t.start("campur_selada1", "GH Sayur Campur", SELADA, 20, planted=500, area="120")
        t.start("campur_selada2", "GH Sayur Campur", SELADA, 6, planted=350, area="80")
        t.stages("campur_pakcoy", 26, 3, [S.SPROUTING, S.VEGETATIVE, S.HARVESTING])
        t.stages("campur_selada1", 18, 6, [S.SPROUTING, S.VEGETATIVE])
        t.activity("campur_pakcoy", 27, A.FERTILIZER, "Pupuk Kompos Organik", "40", "Tabur dasar")
        t.activity("campur_selada1", 19, A.FERTILIZER, "Pupuk Kompos Organik", "25", "Tabur dasar")
        t.activity("campur_pakcoy", 10, A.IRRIGATION, qty="900", method="Irigasi tetes")
        t.harvest("campur_pakcoy", 2, "48", "9", "2")
        t.expense(4, "UTILITAS", "240000", "Listrik pompa & kipas GH sayur campur", element="GH Sayur Campur",
                  payment="TRANSFER")

        # Orchards: jambu kristal and pepaya calina, harvested in repeated batches.
        t.start("jambu", "Kebun Jambu Kristal", JAMBU, 89, planted=400, expected="900")
        t.stages("jambu", 88, 80, [S.FLOWERING, S.FRUITING, S.HARVESTING])
        t.start("pepaya", "Kebun Pepaya Calina", PEPAYA, 89, planted=500, expected="1500")
        t.stages("pepaya", 88, 72, [S.FRUITING, S.HARVESTING])
        for d in range(76, 0, -7):
            t.harvest("jambu", d, str(t.rng.randint(45, 65)), str(t.rng.randint(10, 18)), "2")
        for d in range(70, 0, -10):
            t.harvest("pepaya", d, str(t.rng.randint(110, 150)), str(t.rng.randint(25, 40)), "5")
        for d in (60, 30):
            t.activity("jambu", d, A.FERTILIZER, "NPK Mutiara 16-16-16", "15", "Tabur melingkar")
            t.activity("pepaya", d, A.FERTILIZER, "Pupuk Kompos Organik", "200", "Tabur melingkar")
        t.activity("jambu", 40, A.SCOUTING, notes="Lalat buah, pasang perangkap", finding="PEST", severity="MEDIUM")

        e = t.expense
        e(86, "TENAGA_KERJA", "2400000", "Upah tanam & perawatan melon bulan 1", "melon1")
        e(55, "UTILITAS", "350000", "Listrik pompa fertigasi", "melon1", payment="TRANSFER")
        e(30, "TENAGA_KERJA", "900000", "Upah panen & sortir melon", "melon1")
        e(28, "PERALATAN", "420000", "Tali & klip lanjaran", "melon1", vendor="Toko Tani Dramaga")
        e(23, "LAINNYA", "250000", "Pembersihan GH pasca panen", "melon1")  # after close → unabsorbed
        e(15, "TENAGA_KERJA", "600000", "Upah pindah tanam", "melon2")
        e(3, "PERALATAN", "300000", "Mulsa plastik perak", "melon2", decision="pending", vendor="CV Agro Lestari", payment="QRIS")
        for key, amount in (("selada1", "450000"), ("selada2", "450000"), ("pakcoy1", "500000"), ("kangkung1", "400000"),
                            ("kangkung2", "400000"), ("pakcoy2", "500000")):
            e({"selada1": 70, "selada2": 40, "pakcoy1": 70, "kangkung1": 35, "kangkung2": 70, "pakcoy2": 38}[key],
              "TENAGA_KERJA", amount, "Upah tanam & panen sayur", key)
        for d in (75, 45, 15):
            e(d, "TENAGA_KERJA", "700000", "Pemangkasan & pembungkusan buah jambu", "jambu")
            e(d - 1, "TENAGA_KERJA", "550000", "Perawatan & panen pepaya", "pepaya")
        e(12, "PERALATAN", "280000", "Keranjang panen", element="Kebun Pepaya Calina")
        e(9, "LAINNYA", "150000", "Konsumsi pekerja (dobel input)", "kangkung1", decision="reject")
        for d in (85, 55, 25):
            e(d, "UTILITAS", "850000", "Listrik & internet outlet Think Fresh", payment="TRANSFER")
        e(14, "LAINNYA", "300000", "Administrasi & ATK", payment="QRIS")

        R = SpoilageRecord.Reason
        for d, variety, grade, qty, reason, note in (
            (56, SELADA, Grade.HIGH, "3", R.SHRINKAGE, "Layu di chiller"), (50, PAKCOY, Grade.LOW, "4", R.ROT, "Busuk daun"),
            (27, MELON, Grade.LOW, "6", R.PHYSICAL_DAMAGE, "Retak saat bongkar muat"), (20, KANGKUNG, Grade.HIGH, "5", R.SHRINKAGE, "Layu"),
            (11, PEPAYA, Grade.LOW, "8", R.ROT, "Terlalu matang"), (4, JAMBU, Grade.HIGH, "3", R.PEST, "Lalat buah"),
        ):
            t.on(d, 18, lambda ts, variety=variety, grade=grade, qty=qty, reason=reason, note=note: self._spoil(
                t, ts, variety, grade, qty, reason, note))

        # POS at Think Fresh: from the first harvests on; more orders at weekends.
        today = timezone.localdate(self.now)
        self.order_count = 0
        for d in range(76, -1, -1):
            day = today - timedelta(days=d)
            weekend = day.weekday() >= 5
            n = 4 if weekend else (2 if d % 3 else 1)
            t.on(d, 7, lambda ts: pos.open_shift(self.users["cashier"], 200000, now=ts))
            for i in range(n):
                hour, minute = (9 + i * 2, 10 + (i * 17) % 50)
                t.on(d, hour, lambda ts, void=(i == 0 and d in (70, 51, 33, 12)): self._sell(t, ts, void), minute)
            if d:
                diff = {40: -5000, 18: 2000}.get(d, 0)
                t.on(d, 18, lambda ts, diff=diff, d=d: self._close_shift(t, ts, diff, reviewed=(d == 18)))

        # Wholesale: invented resellers, a supermarket, a hotel and a restaurant (ATP channel mix).
        self.invoices = {}

        def buyers(ts):
            t.buyers = {k: Buyer.objects.get_or_create(name=name, defaults={"company": company, "phone": phone,
                                                                            "payment_terms_days": terms, "address": addr,
                                                                            "shipping_address": ship})[0]
                        for k, name, company, phone, terms, addr, ship in (
                            ("reseller", "Rina Wulandari", "Mitra Sayur Bogor", "0812-0000-1111", 7, "Jl. Merdeka 10, Bogor", ""),
                            ("swalayan", "Andi Saputra", "Swalayan Segar Jaya", "0813-0000-2222", 30, "Jl. Pajajaran 88, Bogor",
                             "Gudang penerimaan, Jl. Pajajaran 90, Bogor"),
                            ("hotel", "Maya Kusuma", "Hotel Bukit Hijau", "0815-0000-3333", 30, "Jl. Raya Puncak Km 5", ""),
                            ("resto", "Dedi Hidayat", "Resto Saung Desa", "0817-0000-4444", 14, "Jl. Dramaga 21, Bogor", ""),
                        )}
        t.on(75, 7, buyers)
        inv = lambda d, key, buyer, lines, **kw: t.on(d, 11, lambda ts: self._invoice(t, ts, key, buyer, lines, **kw))
        inv(74, "reseller_paid", "reseller", [(JAMBU, Grade.HIGH, "30", "22000"), (PEPAYA, Grade.HIGH, "40", "11000")])
        inv(55, "swalayan_overdue", "swalayan", [(SELADA, Grade.HIGH, "25", None), (PAKCOY, Grade.HIGH, "30", None)])
        inv(28, "hotel_partial", "hotel", [(MELON, Grade.HIGH, "80", "28000"), (MELON, Grade.LOW, "30", None)],
            discount_type="PERCENT", discount_value=5, shipping_idr=75000, notes="Kirim ke dapur utama.",
            ship_to_other=True, shipping_address="Dapur utama Hotel Bukit Hijau, pintu belakang")
        inv(20, "resto_paid", "resto", [(KANGKUNG, Grade.HIGH, "25", None), (PAKCOY, Grade.HIGH, "20", None)])
        inv(12, "reseller_void", "reseller", [(JAMBU, Grade.LOW, "15", None)])
        t.on(10, 10, lambda ts: "reseller_void" in self.invoices and invoicing.void_invoice(
            self.invoices["reseller_void"], self.users["manager"], reason="OTHER", note="Pembeli mengganti pesanan.", now=ts))
        inv(2, "resto_draft", "resto", [(PEPAYA, Grade.HIGH, "20", None)], issue=False, discount_type="AMOUNT", discount_value=10000)
        pay = lambda d, buyer, amount_fn, keys, method="TRANSFER": t.on(d, 16, lambda ts: self._pay(t, ts, buyer, method, amount_fn, keys))
        pay(68, "reseller", lambda i: (i[0].total_idr + 100000, [(i[0], i[0].total_idr)]) if i else (D("100000"), []), ["reseller_paid"])
        pay(15, "hotel", lambda i: (D("1500000"), [(i[0], min(D("1500000"), i[0].total_idr))]) if i else (D("1500000"), []), ["hotel_partial"])
        pay(8, "resto", lambda i: (i[0].total_idr, [(i[0], i[0].total_idr)]) if i else (D("100000"), []), ["resto_paid"], "QRIS")
        t.run()

    # --- ATP helpers ---------------------------------------------------------------------------
    def _spoil(self, t, ts, variety, grade, qty, reason, notes):
        product = Product.objects.filter(variety=t.varieties[variety], grade=grade).first()
        lot = inventory.oldest_open_lot(product) if product else None
        if lot is None:
            return
        inventory.record_spoilage(lot, min(D(qty), lot.qty_remaining_kg), reason, notes=notes, user=self.users["worker"],
                                  recorded_at=ts)

    def _sell(self, t, ts, void):
        catalog = [p for p in pos.pos_catalog() if p.available_kg >= D("0.5")]
        if not catalog:
            return
        picks = t.rng.sample(catalog, k=min(len(catalog), t.rng.choice([1, 1, 2, 2, 3])))
        cart = {p.pk: min(t.rng.choice([D("0.5"), D("1"), D("1.5"), D("2"), D("3")]), p.available_kg) for p in picks}
        order = pos.checkout(cart, t.rng.choice(["CASH", "CASH", "QRIS", "QRIS", "TRANSFER"]), self.users["cashier"], created_at=ts)
        self.order_count += 1
        if void:
            pos.void_order(order, self.users["manager"], reason="CUSTOMER_CANCELLED", now=ts + timedelta(minutes=20))

    def _close_shift(self, t, ts, difference, reviewed):
        shift = pos.current_shift()
        if shift is None:
            return
        surplus = pos.shift_summary(shift)["expected"] - 200000
        if surplus > 0:
            pos.add_cash_movement(shift, self.users["manager"], "DEPOSIT", surplus, "Setor harian", now=ts - timedelta(minutes=5))
        amount = int(pos.shift_summary(shift)["expected"]) + difference
        counts = {}
        for denom in pos.DENOMINATIONS:
            n, amount = divmod(amount, denom)
            if n:
                counts[denom] = n
        pos.close_shift(shift, self.users["cashier"], counts, now=ts)
        if reviewed:
            pos.review_shift(shift, self.users["manager"], "Selisih karena uang receh, sudah dicek bersama kasir.")

    def _invoice(self, t, ts, key, buyer, lines, issue=True, **terms):
        raw = []
        for variety, grade, kg, price in lines:
            product = Product.objects.get(variety=t.varieties[variety], grade=grade)
            qty = min(D(kg), product.stock_kg)
            if qty > 0:
                raw.append((product, qty, D(price) if price else None))
        if not raw:
            return
        draft = invoicing.save_draft(self.users["manager"], t.buyers[buyer], raw,
                                     payment_accounts=list(PaymentAccount.objects.filter(is_active=True)), **terms)
        Invoice.objects.filter(pk=draft.pk).update(created_at=ts)
        if issue:
            draft = invoicing.issue_invoice(draft, self.users["manager"], issue_date=timezone.localdate(ts), now=ts)
        self.invoices[key] = draft

    def _pay(self, t, ts, buyer, method, amount_fn, keys):
        found = [self.invoices[k] for k in keys if k in self.invoices]
        for i in found:
            i.refresh_from_db()
        amount, allocations = amount_fn(found)
        invoicing.record_payment(self.users["manager"], t.buyers[buyer], amount_idr=amount, method=method,
                                 paid_on=timezone.localdate(ts), reference="Demo", allocations=allocations)

    # ------------------------------------------------------------------ Kebun Percobaan Cikabayan IPB (research)
    def _kbc(self):
        t = Timeline(self, self.farms["KBC"])
        BONITA, LOKAL, KANGKUNG, CAISIN = "Cabai Rawit Bonita", "Cabai Rawit Lokal", "Kangkung Walet", "Caisin Tosakan"
        self._reference(t, [
            (BONITA, "Cabai", 90, "1.05"), (LOKAL, "Cabai", 95, "1.05"), (KANGKUNG, "Kangkung", 28, "1.05"),
            (CAISIN, "Caisin", 28, "1.00"), ("Melon Galur IPB", "Melon", 70, "1.00"), ("Melon Alisha F1", "Melon", 65, "1.00"),
            ("Durian Lokal", "Durian", None, None), ("Kopi Robusta", "Kopi", None, "0.95"), ("Kelapa Sawit", "Kelapa Sawit", None, None),
        ], [
            ("Blok D1", E.OPEN_FIELD, "8000"), ("Blok D2", E.OPEN_FIELD, "2500"), ("Blok D3", E.OPEN_FIELD, "4800"),
            ("Koleksi Durian", E.OPEN_FIELD, "10000"), ("Koleksi Kopi", E.OPEN_FIELD, "5000"),
            ("Koleksi Kelapa Sawit", E.OPEN_FIELD, "6000"), ("Greenhouse Riset", E.GREENHOUSE, "500"),
            ("Petak Uji A (paranet)", E.SHADENET, "300"), ("Petak Uji C (hara)", E.OPEN_FIELD, "200"),
        ], [
            ("AB Mix", InputItem.ItemType.FERTILIZER, Unit.L, "5", None),
            ("NPK 15-15-15", InputItem.ItemType.FERTILIZER, Unit.KG, "10", None),
            ("NPK Mutiara 16-16-16", InputItem.ItemType.FERTILIZER, Unit.KG, "10", None),
            ("Pupuk kandang", InputItem.ItemType.FERTILIZER, Unit.KG, "200", None),
            ("Profenofos", InputItem.ItemType.PESTICIDE, Unit.ML, "100", 7),
            ("Propineb", InputItem.ItemType.PESTICIDE, Unit.G, "100", 7),
            ("Abamektin", InputItem.ItemType.PESTICIDE, Unit.ML, "100", 3),
            ("Karbofuran 3G", InputItem.ItemType.PESTICIDE, Unit.G, "500", 30),
        ])
        self._polygon("Petak Uji A (batas)", "Petak Uji A (paranet)", 17)
        for days, item, qty, cost, supplier in [
            (89, "AB Mix", "20", "45000", "Toko Tani Dramaga"), (89, "NPK 15-15-15", "100", "12000", "Toko Tani Dramaga"),
            (89, "NPK Mutiara 16-16-16", "50", "14000", "Toko Tani Dramaga"), (89, "Pupuk kandang", "3000", "1200", "CV Agro Lestari"),
            (89, "Profenofos", "1000", "350", "Toko Tani Dramaga"), (89, "Propineb", "1000", "250", "Toko Tani Dramaga"),
            (89, "Abamektin", "500", "450", "Toko Tani Dramaga"), (89, "Karbofuran 3G", "2000", "60", "Toko Tani Dramaga"),
        ]:
            t.purchase(days, item, qty, cost, supplier)

        # Trial Plot A: cayenne varieties × paranet (Siahaan et al. 2022 design; values estimated).
        t.start("cabaiA", "Petak Uji A (paranet)", BONITA, 84, planted=270, expected="180",
                treatment="Varietas × paranet 25/50/75%")
        t.stages("cabaiA", 80, 8)
        t.activity("cabaiA", 84, A.PESTICIDE, "Karbofuran 3G", "300", "Lubang tanam")
        for d in (77, 63, 49, 35, 21):
            t.activity("cabaiA", d, A.FERTILIZER, "NPK Mutiara 16-16-16", "3", "Kocor")
        for d in (56, 28):
            t.activity("cabaiA", d, A.PESTICIDE, "Profenofos", "60", "Semprot thrips")
        t.activity("cabaiA", 42, A.PESTICIDE, "Propineb", "80", "Semprot antraknosa")
        t.activity("cabaiA", 30, A.SCOUTING, notes="Thrips di paranet 25%", finding="PEST", severity="LIGHT")
        t.check("cabaiA", 9)
        t.harvest("cabaiA", 6, "38", "9", "2")
        t.harvest("cabaiA", 2, "41", "8", "2")

        # Trial Plot C: kangkung and caisin on AB Mix vs NPK (Ramadiani & Susila 2014 design; values estimated).
        t.start("hara", "Petak Uji C (hara)", KANGKUNG, 40, treatment="Tanaman × pupuk (AB Mix, NPK 15-15-15)")
        t.stages("hara", 37, 13, LEAFY)
        for d in (36, 29, 22):
            t.activity("hara", d, A.FERTILIZER, "AB Mix", "1", "Kocor petak AB Mix")
            t.activity("hara", d, A.FERTILIZER, "NPK 15-15-15", "1", "Kocor petak NPK")
        t.harvest("hara", 12, "64", "11", "2")
        t.close("hara", 10)

        # Trial Plot B in the greenhouse: an IPB melon line vs Alisha F1 (cycle treatment only).
        t.start("melonB", "Greenhouse Riset", "Melon Galur IPB", 75, planted=200, expected="250",
                treatment="Uji B: galur IPB vs Alisha F1")
        t.stages("melonB", 71, 12)
        for d in (65, 50, 35, 20):
            t.activity("melonB", d, A.FERTILIZER, "AB Mix", "2", "Fertigasi")
        t.activity("melonB", 40, A.PESTICIDE, "Abamektin", "40", "Semprot daun")
        t.harvest("melonB", 10, "160", "35", "6")
        t.harvest("melonB", 5, "70", "15", "3")

        # Kangkung on two blocks with different fertiliser, for the cycle comparison.
        for key, element, treat, item, qty, high, low in (
            ("kangD1", "Blok D1", "Pupuk kandang 10 t/ha", "Pupuk kandang", "800", "1450", "260"),
            ("kangD2", "Blok D2", "NPK 15-15-15 300 kg/ha", "NPK 15-15-15", "75", "520", "90"),
        ):
            t.start(key, element, KANGKUNG, 46, treatment=treat)
            t.stages(key, 43, 19, LEAFY)
            t.activity(key, 45, A.FERTILIZER, item, qty, "Tabur dasar")
            t.activity(key, 30, A.IRRIGATION, qty="8000", method="Sprinkler")
            t.harvest(key, 18, high, low, "20")
            t.close(key, 16)

        # Collections (long cycles).
        t.start("durian", "Koleksi Durian", "Durian Lokal", 89, planted=60, unit="PLANT")
        t.stages("durian", 88, 40, [S.VEGETATIVE, S.FLOWERING, S.FRUITING])
        t.start("kopi", "Koleksi Kopi", "Kopi Robusta", 89, planted=500)
        t.stages("kopi", 88, 62, [S.FLOWERING, S.FRUITING, S.HARVESTING])
        for d, kg in ((50, "120"), (30, "95"), (10, "80")):
            t.harvest("kopi", d, kg, "25", "4")
        t.start("sawit", "Koleksi Kelapa Sawit", "Kelapa Sawit", 89, planted=80)
        t.stages("sawit", 88, 84, [S.FRUITING, S.HARVESTING])
        for d in range(80, 0, -14):
            t.harvest("sawit", d, str(t.rng.randint(650, 800)), "0", "10")

        e = t.expense
        e(83, "TENAGA_KERJA", "1800000", "Upah pasang paranet & tanam Uji A", "cabaiA")
        e(80, "PERALATAN", "1250000", "Paranet 25/50/75% dan ajir", "cabaiA", vendor="CV Agro Lestari")
        e(45, "TENAGA_KERJA", "900000", "Pengukuran & perawatan Uji A", "cabaiA")
        e(38, "TENAGA_KERJA", "450000", "Upah tanam Uji C", "hara")
        e(37, "LAINNYA", "350000", "Analisis tanah awal Uji C", "hara", payment="TRANSFER")
        e(70, "TENAGA_KERJA", "800000", "Perawatan melon Uji B", "melonB")
        e(44, "TENAGA_KERJA", "1200000", "Upah olah tanah & tanam kangkung", "kangD1")
        e(44, "TENAGA_KERJA", "500000", "Upah olah tanah & tanam kangkung", "kangD2")
        e(60, "TENAGA_KERJA", "1500000", "Perawatan koleksi kopi", "kopi")
        e(65, "TENAGA_KERJA", "2000000", "Pemanenan & perawatan sawit", "sawit")
        e(20, "TENAGA_KERJA", "1000000", "Pemangkasan durian", "durian")
        e(5, "LAINNYA", "400000", "Analisis daun Uji A", "cabaiA", decision="pending", payment="TRANSFER")
        e(50, "UTILITAS", "600000", "Listrik greenhouse riset", payment="TRANSFER")
        e(20, "UTILITAS", "600000", "Listrik greenhouse riset", payment="TRANSFER")

        t.run()
        with active_farm(self.farms["KBC"]):
            self._trials(t)

    def _trials(self, t):
        """Trial Plots A and C with weekly rounds; plausible values near published patterns ([G] estimates)."""
        rng = random.Random(163)
        var = {v.name: v for v in ObservationVariable.objects.all()}
        height, leaves, yield_ = var["Tinggi tanaman"], var["Jumlah daun"], var["Bobot panen per tanaman"]
        owner, researcher = self.users["owner"], self.users["peneliti"]
        today = timezone.localdate(self.now)

        a = trials.create_trial(t.cycles["cabaiA"], owner, title="Uji A: varietas cabai rawit × paranet", design="RAK",
                                replicates=3, samples_per_plot=5, variables=[height, leaves, yield_],
                                factor_a=("Varietas", "V", [("Bonita", t.varieties["Cabai Rawit Bonita"]),
                                                            ("Lokal", t.varieties["Cabai Rawit Lokal"])]),
                                factor_b=("Paranet", "N", [("25%", None), ("50%", None), ("75%", None)]))
        shade_h = {"25%": 0.92, "50%": 1.0, "75%": 1.12}
        shade_l = {"25%": 1.05, "50%": 1.0, "75%": 0.86}
        yield_g = {("Bonita", "25%"): 215, ("Bonita", "50%"): 240, ("Bonita", "75%"): 170,
                   ("Lokal", "25%"): 185, ("Lokal", "50%"): 200, ("Lokal", "75%"): 140}
        start = t.cycles["cabaiA"].planting_start_date
        blocks = {1: 1.02, 2: 1.0, 3: 0.97}
        for mst in (2, 4, 6, 8, 10):
            day = start + timedelta(days=7 * mst)
            if day > today:
                continue
            rnd = trials.start_round(a, researcher, observed_on=day, variables=[height, leaves])
            for p in trials.plots_of(a):
                v, n = p.treatment.level_a.label, p.treatment.level_b.label
                for s in range(1, 6):
                    h = (8 + 5.6 * mst) * shade_h[n] * (1.0 if v == "Bonita" else 0.9) * blocks[p.replicate] * rng.gauss(1, 0.05)
                    lf = (5 + 8.5 * mst) * shade_l[n] * (1.0 if v == "Bonita" else 1.08) * rng.gauss(1, 0.07)
                    trials.save_observations(rnd, p, s, {height: D(f"{h:.1f}"), leaves: D(str(max(2, round(lf))))}, researcher)
        day = start + timedelta(days=7 * 11)
        if day <= today:
            rnd = trials.start_round(a, researcher, observed_on=day, variables=[yield_])
            for p in trials.plots_of(a):
                key = (p.treatment.level_a.label, p.treatment.level_b.label)
                for s in range(1, 6):
                    trials.save_observations(rnd, p, s, {yield_: D(f"{yield_g[key] * blocks[p.replicate] * rng.gauss(1, 0.09):.1f}")}, researcher)

        self._plot_photos(a, researcher, shade_h)

        c = trials.create_trial(t.cycles["hara"], owner, title="Uji C: kangkung dan caisin pada AB Mix vs NPK", design="RAK",
                                replicates=3, samples_per_plot=5, variables=[height, leaves, yield_],
                                factor_a=("Tanaman", "T", [("Kangkung", t.varieties["Kangkung Walet"]),
                                                           ("Caisin", t.varieties["Caisin Tosakan"])]),
                                factor_b=("Pupuk", "P", [("AB Mix", None), ("NPK 15-15-15", None)]))
        start = t.cycles["hara"].planting_start_date
        base = {"Kangkung": (12, 9.0, 5, 2.5, 45), "Caisin": (6, 6.0, 4, 2.0, 80)}  # h0, h/week, leaves0, leaves/week, g/plant
        fert = {"AB Mix": 1.0, "NPK 15-15-15": 0.88}
        for mst in (1, 2, 3):
            rnd = trials.start_round(c, researcher, observed_on=start + timedelta(days=7 * mst), variables=[height, leaves])
            for p in trials.plots_of(c):
                h0, hw, l0, lw, _g = base[p.treatment.level_a.label]
                f = fert[p.treatment.level_b.label]
                for s in range(1, 6):
                    trials.save_observations(rnd, p, s, {height: D(f"{(h0 + hw * mst) * f * rng.gauss(1, 0.06):.1f}"),
                                                         leaves: D(str(round((l0 + lw * mst) * (0.5 + f / 2) * rng.gauss(1, 0.08))))},
                                             researcher)
        rnd = trials.start_round(c, researcher, observed_on=start + timedelta(days=28), variables=[yield_])
        for p in trials.plots_of(c):
            g = base[p.treatment.level_a.label][4] * fert[p.treatment.level_b.label]
            for s in range(1, 6):
                trials.save_observations(rnd, p, s, {yield_: D(f"{g * rng.gauss(1, 0.1):.1f}")}, researcher)

    def _plot_photos(self, trial, user, shade_h):
        """Drawn plot pictures (not photographs) for replicate 1 at 6 and 10 MST, so the Foto tab has content."""
        import io

        from django.core.files.base import ContentFile
        from PIL import Image, ImageDraw

        rng = random.Random(1631)
        for rnd in trial.rounds.all():
            if rnd.mst not in (6, 10):
                continue
            for p in trials.plots_of(trial):
                if p.replicate != 1:
                    continue
                v, n = p.treatment.level_a.label, p.treatment.level_b.label
                img = Image.new("RGB", (480, 360), (121, 85, 58))
                d = ImageDraw.Draw(img)
                for y in range(0, 360, 6):  # soil texture
                    d.line([(0, y), (480, y + rng.randint(-3, 3))], fill=(110 + rng.randint(-8, 8), 78, 52))
                for row_y in (90, 180, 270):  # mulch beds
                    d.rectangle([0, row_y - 34, 480, row_y + 34], fill=(40, 40, 42))
                size = (6 + 3.2 * rnd.mst) * shade_h[n] * (1.0 if v == "Bonita" else 0.9)
                green = (46, 125 if v == "Bonita" else 110, 50)
                for row_y in (90, 180, 270):
                    for x in range(40, 480, 80):
                        r = size * rng.uniform(0.85, 1.1)
                        cx, cy = x + rng.randint(-6, 6), row_y + rng.randint(-5, 5)
                        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=green)
                        d.ellipse([cx - r * .55, cy - r * .6, cx + r * .35, cy + r * .2], fill=(78, 160, 70))
                shade = {"25%": 40, "50%": 80, "75%": 120}[n]  # paranet darkens the picture
                img = Image.blend(img, Image.new("RGB", img.size, (0, 0, 0)), shade / 400)
                ImageDraw.Draw(img).text((12, 12), f"{p.code} · {rnd.mst} MST", fill=(255, 255, 255))
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=78)
                trials.add_photo(rnd, p, ContentFile(buf.getvalue(), name=f"{p.code}-{rnd.mst}mst.jpg"), user)

    # ------------------------------------------------------------------
    def _summary(self) -> str:
        parts = []
        for code, f in self.farms.items():
            with active_farm(f):
                parts.append(f"{code}: {FarmElement.objects.count()} elemen, {CropCycle.objects.count()} siklus, "
                             f"{HarvestBatch.objects.count()} panen, {SaleOrder.objects.count()} order, "
                             f"{Invoice.objects.count()} invoice, {trials.Trial.objects.count()} percobaan")
        return "seed_demo OK: " + "; ".join(parts) + "."
