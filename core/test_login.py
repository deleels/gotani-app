"""Login panel carries the logo only, over the strata art; a signed-in user never sees the form again."""

from django.contrib.auth.models import User
from django.test import TestCase


class LoginPageTests(TestCase):
    def test_panel_has_logo_and_art_but_no_text_or_3d(self):
        html = self.client.get("/accounts/login/").content.decode()
        panel = html.split('id="login-stage"')[1].split("</section>")[0]
        self.assertIn("gotani-lockup-white.svg", panel)
        self.assertNotIn("three", html)  # the 3D scene was dropped (amended)
        self.assertIn("core/login-art.js", html)
        self.assertNotIn("<h", panel)  # no headline or tagline on the panel
        self.assertNotIn("<p", panel)

    def test_signed_in_user_is_sent_home(self):
        User.objects.create_user("own", password="x")
        self.client.login(username="own", password="x")
        resp = self.client.get("/accounts/login/")
        self.assertEqual(resp.status_code, 302)

    def test_wrong_password_keeps_the_username(self):
        User.objects.create_user("own", password="x")
        html = self.client.post("/accounts/login/", {"username": "own", "password": "y"}).content.decode()
        self.assertIn('value="own"', html)
        self.assertIn('role="alert"', html)
