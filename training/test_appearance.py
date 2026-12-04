from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from .models import AdminMemberLink, AppearancePreference


class AppearanceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("viewer")
        self.client.force_login(self.user)
        self.url = reverse("appearance")
        self.data = {"mode": "system", "preset": "chatgpt",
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
        for changes in [{"mode": "invalid"}, {"preset": "invalid"}, {"dark_accent": "red"}, {"light_heatmap": "blue"}]:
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
        self.assertContains(self.client.get(self.url), "--dark-accent:#91d6b5")
