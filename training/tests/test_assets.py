import re

from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.templatetags.static import static
from django.test import TestCase
from django.urls import reverse


class PageAssetTests(TestCase):
    """Shared assets, page-specific scripts and the WebView navigation contract."""

    def check_assets(self, route, scripts, styles):
        response = self.client.get(reverse(route))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        assets = re.findall(r'(?:src|href)="(' + re.escape(static("training/")) + r'[^"]+\.(?:js|css))"', body)
        expected = [f"training/js/{name}.js" for name in scripts]
        expected.extend(f"training/css/{name}.css" for name in ("base", "components", *styles))
        self.assertCountEqual(assets, [static(path) for path in expected])
        for path in expected:
            self.assertTrue(finders.find(path), path)
        return response

    def test_public_pages_mark_expired_sessions(self):
        for route in ("login", "register"):
            with self.subTest(route=route):
                page = self.check_assets(route, [], [])
                self.assertContains(page, 'class="signed-out"')
                self.assertNotContains(page, 'id="menu-open"')

    def test_training_scripts_are_scoped_to_their_pages(self):
        self.client.force_login(get_user_model().objects.create_user("reader"))
        for route, scripts, styles in (
            ("dashboard", ["submissions", "sync", "dashboard"], ["records", "sync", "dashboard"]),
            ("records", ["submissions", "records"], ["records"]),
            ("accounts", ["sync", "accounts"], ["sync", "accounts"]),
            ("profile", [], ["settings"]),
            ("profile-avatar-change", ["avatar_crop"], ["settings"]),
            ("appearance", ["appearance"], ["settings"]),
            ("contest-center", ["contests"], ["contests"]),
            ("tracker", ["contests"], ["contests"]),
        ):
            with self.subTest(route=route):
                page = self.check_assets(route, ["navigation", *scripts], ["navigation", *styles])
                self.assertContains(page, 'id="menu-close"', count=1)
                self.assertContains(page, 'id="menu-open"', count=1)

    def test_console_loads_one_script_even_with_embedded_panels(self):
        self.client.force_login(get_user_model().objects.create_superuser("owner"))
        for route in ("admin-console", "automatic-updates", "site-updates"):
            with self.subTest(route=route):
                self.check_assets(route, ["navigation", "admin_console"], ["navigation", "admin"])
