from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from training.models import AdminMemberLink, AppearancePreference


class AppearanceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("viewer")
        self.client.force_login(self.user)
        self.url = reverse("appearance")
        self.data = {"mode": "system",
                     "dark_accent": "#aabbcc", "light_paper": "#fffafa"}

    def test_save_read_from_other_session_and_reset_one_scheme(self):
        self.assertRedirects(self.client.post(self.url, self.data), self.url)
        device = Client()
        device.force_login(self.user)
        response = device.get(reverse("records"))
        self.assertContains(response, "--dark-accent:#aabbcc")
        self.assertContains(response, "--light-paper:#fffafa")
        device.post(self.url, {**self.data, "dark_accent": "", "mode": "dark"})
        response = self.client.get(self.url)
        self.assertContains(response, 'data-mode="dark"')
        self.assertContains(response, "--dark-accent:#81a8ff")
        self.assertContains(response, "--light-paper:#fffafa")

    def test_new_account_defaults(self):
        page = self.client.get(self.url)
        self.assertNotContains(page, 'name="preset"')
        self.assertContains(page, 'data-mode="system"')
        for scheme, colors in {
            "light": {"accent": "#3866ef", "paper": "#ffffff", "ink": "#1a1c1f"},
            "dark": {"accent": "#81a8ff", "paper": "#212121", "ink": "#ececec"},
        }.items():
            for name, color in colors.items():
                self.assertContains(page, f"--{scheme}-{name}:{color}")
                self.assertContains(page, f'placeholder="{color}"')

    def test_legacy_preferences_and_form(self):
        for preset, mode in [("solvetrail", "light"), ("chatgpt", "dark")]:
            with self.subTest(preset=preset):
                pref, _ = AppearancePreference.objects.update_or_create(
                    user=self.user, defaults={"preset": preset, "mode": mode, "colors": {"dark_ink": "#abcdef"}},
                )
                page = self.client.get(self.url)
                self.assertContains(page, f'data-mode="{mode}"')
                self.assertContains(page, "--light-accent:#3866ef")
                self.assertContains(page, "--dark-accent:#81a8ff")
                self.assertContains(page, "--dark-ink:#abcdef")
                self.assertRedirects(self.client.post(self.url, {**self.data, "preset": "obsolete"}), self.url)
                pref.refresh_from_db()
                self.assertEqual(pref.preset, preset)
                self.assertEqual(pref.mode, "system")

    def test_heatmap_colors_can_be_saved_and_reset_independently(self):
        colors = {**self.data, "light_heatmap": "#dd3311", "dark_heatmap": "#88bbff"}
        self.assertRedirects(self.client.post(self.url, colors), self.url)
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "--light-heatmap:#dd3311")
        self.assertContains(page, "--dark-heatmap:#88bbff")
        self.assertRedirects(self.client.post(self.url, {**colors, "light_heatmap": ""}), self.url)
        page = self.client.get(reverse("dashboard"))
        self.assertNotContains(page, "--light-heatmap:")
        self.assertContains(page, "--dark-heatmap:#88bbff")

    def test_invalid_and_unauthorized_requests_preserve_preferences(self):
        self.client.post(self.url, self.data)
        for changes in [{"mode": "invalid"}, {"dark_accent": "red"}, {"light_heatmap": "blue"}]:
            self.assertContains(self.client.post(self.url, {**self.data, **changes}), 'role="alert"')
        self.assertEqual(AppearancePreference.objects.get().colors["dark_accent"], "#aabbcc")
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(self.url, self.data).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_linked_administrator_edits_own_preferences(self):
        admin = get_user_model().objects.create_superuser("owner", password="example")
        AdminMemberLink.objects.create(administrator=admin, member=self.user)
        self.client.force_login(admin)
        self.assertRedirects(self.client.post(self.url, self.data), self.url)
        self.assertEqual(AppearancePreference.objects.get().user, admin)
        self.client.force_login(self.user)
        self.assertContains(self.client.get(self.url), "--dark-accent:#81a8ff")
