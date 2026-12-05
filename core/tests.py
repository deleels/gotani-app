"""Farm profile, staff management, forced password change, shell/nav, pagination."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import RequestFactory, TestCase
from django.urls import reverse

from core import services
from core.models import FarmProfile, UserProfile
from core.pagination import paginate
from farm.bootstrap import ROLE_CASHIER, ROLE_MANAGER, ROLE_OWNER, ROLE_WORKER

STRONG = "Kebun#Melon2026"
TEMP = "gotani123"  # The shared temporary password (settings.STAFF_TEMP_PASSWORD)


def make_user(username, role=None, **kw):
    user = get_user_model().objects.create_user(username=username, password=STRONG, **kw)
    if role:
        user.groups.add(Group.objects.get(name=role))
    return user


class Base(TestCase):
    def setUp(self):
        self.owner = make_user("owner", ROLE_OWNER)
        self.manager = make_user("manager", ROLE_MANAGER)
        self.worker = make_user("worker", ROLE_WORKER)
        self.cashier = make_user("cashier", ROLE_CASHIER)


class FarmProfileTests(Base):
    def test_singleton_get_or_create(self):
        a = services.get_farm_profile()
        b = services.get_farm_profile()
        self.assertEqual(a.pk, 1)
        self.assertEqual(a.pk, b.pk)
        self.assertEqual(FarmProfile.objects.count(), 1)

    def test_farm_codes_are_unique(self):
        services.get_farm_profile()
        FarmProfile.objects.create(name="Kebun lain", code="KL")
        with self.assertRaises(IntegrityError), transaction.atomic():
            FarmProfile.objects.create(name="Kebun lain 2", code="KL")

    def test_owner_updates_coordinates(self):
        p = services.update_farm_profile(self.owner, name="Kebun Bogor", latitude=Decimal("-6.595"),
                                         longitude=Decimal("106.816"))
        self.assertTrue(p.has_location)
        self.assertEqual(p.name, "Kebun Bogor")

    def test_non_owner_cannot_update(self):
        with self.assertRaises(PermissionDenied):
            services.update_farm_profile(self.manager, name="X")

    def test_half_coordinates_rejected(self):
        with self.assertRaises(ValidationError):
            services.update_farm_profile(self.owner, latitude=Decimal("-6.5"), longitude=None)

    def test_out_of_range_coordinates_rejected(self):
        with self.assertRaises(ValidationError):
            services.update_farm_profile(self.owner, latitude=Decimal("95"), longitude=Decimal("10"))


class StaffServiceTests(Base):
    def test_owner_creates_user_with_forced_change(self):
        u = services.create_staff_user(self.owner, username="budi", full_name="Budi Santoso",
                                       role=ROLE_WORKER)
        self.assertEqual(services.user_role(u), ROLE_WORKER)
        self.assertEqual((u.first_name, u.last_name), ("Budi", "Santoso"))
        self.assertTrue(u.profile.must_change_password)
        self.assertTrue(u.check_password(TEMP))

    def test_only_owner_creates(self):
        for actor in (self.manager, self.worker, self.cashier):
            with self.assertRaises(PermissionDenied):
                services.create_staff_user(actor, username="x", full_name="", role=ROLE_WORKER)

    def test_duplicate_username_case_insensitive(self):
        with self.assertRaises(ValidationError):
            services.create_staff_user(self.owner, username="WORKER", full_name="", role=ROLE_WORKER)

    def test_unknown_role_rejected(self):
        with self.assertRaises(ValidationError):
            services.create_staff_user(self.owner, username="b", full_name="", role="BOSS")

    def test_change_role(self):
        services.set_staff_role(self.owner, self.worker, ROLE_CASHIER)
        self.assertEqual(services.user_role(self.worker), ROLE_CASHIER)

    def test_last_owner_cannot_be_demoted_or_deactivated(self):
        with self.assertRaises(ValidationError):
            services.set_staff_role(self.owner, self.owner, ROLE_MANAGER)
        second = make_user("owner2", ROLE_OWNER)
        with self.assertRaises(ValidationError):  # cannot deactivate yourself
            services.set_staff_active(self.owner, self.owner, False)
        services.set_staff_active(self.owner, second, False)
        with self.assertRaises(ValidationError):
            services.set_staff_role(self.owner, self.owner, ROLE_MANAGER)

    def test_demote_owner_allowed_when_another_owner_active(self):
        second = make_user("owner2", ROLE_OWNER)
        services.set_staff_role(self.owner, second, ROLE_MANAGER)
        self.assertEqual(services.user_role(second), ROLE_MANAGER)

    def test_deactivate_and_reactivate(self):
        services.set_staff_active(self.owner, self.worker, False)
        self.worker.refresh_from_db()
        self.assertFalse(self.worker.is_active)
        services.set_staff_active(self.owner, self.worker, True)
        self.worker.refresh_from_db()
        self.assertTrue(self.worker.is_active)

    def test_reset_password_sets_flag(self):
        services.reset_staff_password(self.owner, self.worker)
        self.worker.refresh_from_db()
        self.assertTrue(self.worker.check_password(TEMP))
        self.assertTrue(UserProfile.objects.get(user=self.worker).must_change_password)
        services.mark_password_changed(self.worker)
        self.assertFalse(UserProfile.objects.get(user=self.worker).must_change_password)


class ForcedPasswordChangeTests(Base):
    def test_flagged_user_is_redirected_until_changed(self):
        services.reset_staff_password(self.owner, self.worker)
        self.client.force_login(self.worker)
        resp = self.client.get(reverse("farm:cycles"))
        self.assertRedirects(resp, reverse("core:password_change"), fetch_redirect_response=False)
        page = self.client.get(reverse("core:password_change"))
        self.assertNotContains(page, 'name="old_password"')  # one step: they just signed in with it
        self.assertNotContains(page, "<dialog")
        resp = self.client.post(reverse("core:password_change"), {
            "new_password1": "Sandi#Baru2026x", "new_password2": "Sandi#Baru2026x"})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(UserProfile.objects.get(user=self.worker).must_change_password)
        self.assertEqual(self.client.get(reverse("farm:cycles")).status_code, 200)
        # A normal change afterwards asks for the current password again.
        self.assertContains(self.client.get(reverse("core:password_change")), 'name="old_password"')

    def test_password_set_elsewhere_clears_flag(self):
        """Django admin or `manage.py changepassword` end the forced change too, so nobody is asked twice."""
        services.reset_staff_password(self.owner, self.worker)
        self.assertTrue(UserProfile.objects.get(user=self.worker).must_change_password)
        self.worker.refresh_from_db()
        self.worker.set_password("Sandi#Admin2026x")
        self.worker.save()
        self.assertFalse(UserProfile.objects.get(user=self.worker).must_change_password)

    def test_other_saves_keep_flag(self):
        services.reset_staff_password(self.owner, self.worker)
        self.worker.refresh_from_db()
        self.worker.first_name = "Agus"
        self.worker.save()
        self.assertTrue(UserProfile.objects.get(user=self.worker).must_change_password)

    def test_staff_page_reset_uses_dialog(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse("core:staff"))
        self.assertContains(page, 'id="reset-pw"')
        r = self.client.post(reverse("core:staff_action", args=[self.worker.pk, "password"]))
        self.assertRedirects(r, reverse("core:staff"), fetch_redirect_response=False)
        self.assertTrue(UserProfile.objects.get(user=self.worker).must_change_password)

    def test_logout_allowed_while_flagged(self):
        services.reset_staff_password(self.owner, self.worker)
        self.client.force_login(self.worker)
        resp = self.client.post(reverse("logout"))
        self.assertEqual(resp.status_code, 302)
        self.assertNotEqual(resp["Location"], reverse("core:password_change"))


class StaffViewTests(Base):
    REVEAL = "Tampilkan sandi sementara"

    def test_new_account_signs_in_with_shared_temp_password(self):
        """Tambah staf has no password field; the account starts on gotani123 and must change it."""
        self.client.force_login(self.owner)
        page = self.client.get(reverse("core:staff"))
        self.assertNotContains(page, 'name="temp_password"')
        self.client.post(reverse("core:staff"), {"username": "dewi", "full_name": "Dewi", "role": ROLE_WORKER})
        self.client.logout()
        self.assertTrue(self.client.login(username="dewi", password="gotani123"))
        resp = self.client.get(reverse("farm:cycles"))
        self.assertRedirects(resp, reverse("core:password_change"), fetch_redirect_response=False)

    def test_reset_is_a_one_click_confirm_and_audited(self):
        from core.models import AuditLog

        self.client.force_login(self.owner)
        self.client.post(reverse("core:staff_action", args=[self.worker.pk, "password"]))
        self.worker.refresh_from_db()
        self.assertTrue(self.worker.check_password("gotani123"))
        self.assertTrue(UserProfile.objects.get(user=self.worker).must_change_password)
        self.assertTrue(AuditLog.objects.filter(action="PASSWORD_RESET", target_id=str(self.worker.pk)).exists())

    def test_closed_reset_dialog_is_hidden(self):
        """The design system sets .gt-dialog to display:flex, which shows a closed <dialog>; the app CSS hides it."""
        from django.contrib.staticfiles import finders

        with open(finders.find("core/gotani.css"), encoding="utf-8") as fh:
            css = fh.read()
        self.assertRegex(css, r"dialog\.gt-dialog:not\(\[open\]\)\s*\{\s*display:\s*none")

    def test_temp_password_revealed_only_on_rows_still_on_it(self):
        self.client.force_login(self.owner)
        services.reset_staff_password(self.owner, self.worker)
        page = self.client.get(reverse("core:staff")).content.decode()
        self.assertEqual(page.count(self.REVEAL), 1)
        self.assertIn("x-cloak", page[page.index(self.REVEAL):page.index("gotani123", page.index(self.REVEAL))])
        services.mark_password_changed(self.worker)
        self.assertNotContains(self.client.get(reverse("core:staff")), self.REVEAL)

    def test_success_toast_offers_the_reveal(self):
        self.client.force_login(self.owner)
        resp = self.client.post(reverse("core:staff"), {"username": "dewi", "role": ROLE_WORKER}, follow=True)
        toast = resp.content.decode().split('id="gt-toasts"', 1)[1]
        self.assertIn(self.REVEAL, toast)

    def test_access_is_owner_only(self):
        for url in (reverse("core:staff"), reverse("core:settings")):
            for user in (self.manager, self.worker, self.cashier):
                self.client.force_login(user)
                self.assertEqual(self.client.get(url).status_code, 403)
            self.client.force_login(self.owner)
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_create_via_sheet_and_errors_reopen_it(self):
        self.client.force_login(self.owner)
        resp = self.client.post(reverse("core:staff"), {"username": "sari", "full_name": "Sari", "role": ROLE_CASHIER})
        self.assertRedirects(resp, reverse("core:staff"))
        self.assertTrue(get_user_model().objects.filter(username="sari").exists())
        resp = self.client.post(reverse("core:staff"), {"username": "sari", "role": ROLE_CASHIER})
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(resp.context["sheet_open"])

    def test_actions_and_search(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("core:staff_action", args=[self.worker.pk, "deactivate"]))
        self.worker.refresh_from_db()
        self.assertFalse(self.worker.is_active)
        resp = self.client.get(reverse("core:staff") + "?tab=inactive")
        self.assertContains(resp, "@worker")
        resp = self.client.get(reverse("core:staff") + "?q=cash")
        self.assertContains(resp, "@cashier")
        self.assertNotContains(resp, "@manager")
        resp = self.client.post(reverse("core:staff_action", args=[self.owner.pk, "deactivate"]), follow=True)
        self.assertContains(resp, "sendiri")

    def test_settings_one_subject_per_tab(self):
        self.client.force_login(self.owner)
        url = reverse("core:settings")
        profil = self.client.get(url)
        self.assertContains(profil, 'id="pinmap"')
        self.assertNotContains(profil, 'id="tera"')
        tera = self.client.get(url + "?tab=tera")
        self.assertContains(tera, 'id="tera"')
        self.assertNotContains(tera, 'id="pinmap"')
        self.assertContains(self.client.get(url + "?tab=kebun"), 'id="kebun"')
        self.assertContains(self.client.get(url + "?tab=bogus"), 'id="pinmap"')

    def test_settings_saves_profile(self):
        self.client.force_login(self.owner)
        resp = self.client.post(reverse("core:settings"), {"name": "Kebun Ciawi", "address": "", "phone": "",
                                                           "latitude": "-6.6", "longitude": "106.8"})
        self.assertRedirects(resp, reverse("core:settings"))
        self.assertEqual(services.get_farm_profile().name, "Kebun Ciawi")

    def test_settings_clearing_logo_does_not_crash(self):
        """The "Clear" box on the logo input posts logo-clear; the form returns False for the file (was a 500)."""
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.owner)
        png = __import__("base64").b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
        data = {"name": "Kebun", "address": "", "phone": "", "latitude": "", "longitude": ""}
        with self.settings(MEDIA_ROOT=self._media()):
            self.client.post(reverse("core:settings"), {**data, "logo": SimpleUploadedFile("l.png", png, "image/png")})
            self.assertTrue(services.get_farm_profile().logo)
            resp = self.client.post(reverse("core:settings"), {**data, "logo-clear": "on"})
            self.assertRedirects(resp, reverse("core:settings"))
            self.assertFalse(services.get_farm_profile().logo)

    def _media(self):
        import tempfile

        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        return d



class ShellTests(Base):
    def test_sidebar_is_role_filtered(self):
        self.client.force_login(self.cashier)
        resp = self.client.get(reverse("pos:register"))
        self.assertContains(resp, "Kasir (POS)")
        self.assertNotContains(resp, "Analitik")
        self.assertNotContains(resp, "Laporan Kerja")
        self.client.force_login(self.owner)
        resp = self.client.get(reverse("dashboard"))
        for label in ("Analitik", "Staf", "Pengaturan", "Laporan Kerja", "Telusuri"):
            self.assertContains(resp, label)
        self.client.force_login(self.manager)
        self.assertNotContains(self.client.get(reverse("dashboard")), reverse("core:staff"))

    def test_login_page_has_no_signup(self):
        resp = self.client.get(reverse("login"))
        self.assertContains(resp, "Selamat datang kembali")
        self.assertNotContains(resp, "Daftar")


class PaginationTests(TestCase):
    def test_page_size_and_querystring(self):
        rf = RequestFactory()
        page = paginate(rf.get("/x", {"per": "25", "q": "a", "page": "2"}), list(range(60)))
        self.assertEqual((page.per, page.number, len(page.object_list)), (25, 2, 25))
        self.assertIn("q=a", page.querystring)
        self.assertNotIn("page=", page.querystring)
        page = paginate(rf.get("/x", {"per": "999", "page": "abc"}), list(range(5)))
        self.assertEqual((page.per, page.number), (10, 1))


class ProfilePageTests(TestCase):
    def test_edit_own_name_any_role(self):
        from django.contrib.auth.models import Group

        from farm.bootstrap import ROLE_CASHIER

        user = get_user_model().objects.create_user("kasir1", password="x")
        user.groups.add(Group.objects.get_or_create(name=ROLE_CASHIER)[0])
        self.client.force_login(user)
        url = reverse("core:profile")
        self.assertContains(self.client.get(url), "CASHIER")
        self.assertRedirects(self.client.post(url, {"first_name": "Siti", "last_name": "Aminah", "language": "id"}), url)
        user.refresh_from_db()
        self.assertEqual(user.get_full_name(), "Siti Aminah")
        self.assertEqual(self.client.post(url, {"first_name": "  "}).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)


class DemoLoginBoxTests(Base):
    """The launcher's demo lists its accounts on the login page; a server never does."""

    def setUp(self):
        super().setUp()
        from core.models import Farm, Membership

        farm = Farm.all_farms.create(name="ATP", code="ATP")
        for u, role in ((self.owner, ROLE_OWNER), (self.cashier, ROLE_CASHIER)):
            Membership.objects.create(user=u, farm=farm, role=role)

    def test_box_shows_only_on_the_launcher_with_a_demo_password(self):
        from django.test import override_settings

        with override_settings(GOTANI_LOCAL=True, DEMO_PASSWORD="demo-pw-1"):
            page = self.client.get(reverse("login"))
            self.assertContains(page, "Akun demo")
            self.assertContains(page, 'data-demo-user="owner"')
            self.assertContains(page, 'data-demo-user="cashier"')
            self.assertNotContains(page, 'data-demo-user="worker"')  # no membership on the demo farm
            self.assertContains(page, "demo-pw-1")
            self.assertContains(page, "Reset-Password.bat")
        for local, pw in ((False, "demo-pw-1"), (True, "")):
            with override_settings(GOTANI_LOCAL=local, DEMO_PASSWORD=pw):
                self.assertNotContains(self.client.get(reverse("login")), "Akun demo")

    def test_no_box_without_the_demo_farm(self):
        from django.test import override_settings

        from core.models import Farm

        Farm.all_farms.filter(code="ATP").update(code="XYZ")
        with override_settings(GOTANI_LOCAL=True, DEMO_PASSWORD="demo-pw-1"):
            self.assertNotContains(self.client.get(reverse("login")), "Akun demo")

    def test_signed_in_user_skips_the_login_page(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("login")).status_code, 302)
