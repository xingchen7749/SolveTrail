import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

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
        expected = [f"training/js/{name}.js" for name in ("download", *scripts)]
        expected.extend(f"training/css/{name}.css" for name in ("base", "components", "download", *styles))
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
                self.assertContains(page, 'class="download-link" href="/download/"')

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
                self.assertContains(page, 'class="download-link"', count=1)

    def test_console_loads_one_script_even_with_embedded_panels(self):
        self.client.force_login(get_user_model().objects.create_superuser("owner"))
        for route in ("admin-console", "automatic-updates", "site-updates"):
            with self.subTest(route=route):
                self.check_assets(route, ["navigation", "admin_console"], ["navigation", "admin"])

    def test_public_download_and_device_guidance(self):
        page = self.check_assets("download", [], [])
        self.assertContains(page, 'class="signed-out"')
        self.assertContains(page, 'src="/download/qr.png"')
        self.assertContains(page, '<noscript><a class="button primary" href="/downloads/SolveTrail.apk"')
        self.assertNotContains(page, 'id="download-template"')
        for agent, expected in (
            ("Android 14; Mobile", "下载 Android 安装包"),
            ("iPhone", "添加到主屏幕"),
            ("Android 14; wv) MicroMessenger", "在浏览器打开"),
            ("Android 14; wv)", "请在手机浏览器中打开"),
        ):
            with self.subTest(agent=agent):
                page = self.client.get("/download/", HTTP_USER_AGENT=agent)
                self.assertContains(page, expected)
                self.assertNotContains(page, 'src="/download/qr.png"')
                if agent != "Android 14; Mobile":
                    self.assertNotContains(page, "SolveTrail.apk")

    def test_webview_keeps_session_and_back_markers_without_download_prompt(self):
        page = self.client.get("/login/", HTTP_USER_AGENT="Mozilla/5.0 (Linux; Android 14; wv)")
        self.assertContains(page, 'class="signed-out"')
        self.assertNotContains(page, "获取 APP")
        self.client.force_login(get_user_model().objects.create_user("mobile"))
        page = self.client.get("/", HTTP_X_REQUESTED_WITH="xyz.xingchen7749.solvetrail")
        self.assertNotContains(page, 'class="signed-out"')
        self.assertNotContains(page, "获取 APP")
        self.assertContains(page, 'id="menu-close"')

    def test_update_link_only_for_capable_android_clients(self):
        url = reverse("profile")
        self.assertEqual(self.client.get(url, HTTP_USER_AGENT="SolveTrailAndroid/4").status_code, 302)
        self.client.force_login(get_user_model().objects.create_user("appuser"))
        for agent in ("Mozilla/5.0", "Android; wv)", "SolveTrailAndroid/3"):
            self.assertNotContains(self.client.get(url, HTTP_USER_AGENT=agent), "检查更新")
        page = self.client.get(url, HTTP_USER_AGENT="Mozilla/5.0 (Linux; Android 14; wv) SolveTrailAndroid/4")
        self.assertContains(page, 'href="/download/?check=1">检查更新')
        self.assertContains(page, "当前构建号 4")
        self.assertNotContains(page, "获取 APP")

    def test_download_qr_uses_https_origin_without_query_or_session(self):
        with patch("training.views.downloads._qr_png", return_value=b"png") as qr:
            with self.settings(ALLOWED_HOSTS=["train.example.com"], SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https")):
                response = self.client.get("/download/qr.png?next=/records/", HTTP_HOST="train.example.com",
                                           HTTP_X_FORWARDED_PROTO="https")
            qr.assert_called_once_with("https://train.example.com/download/")
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertTrue(self.client.get("/download/qr.png").content.startswith(b"\x89PNG"))

    def test_managed_download_follows_only_the_published_digest(self):
        with TemporaryDirectory() as directory, patch("training.views.downloads.directory", return_value=Path(directory)):
            folder = Path(directory) / "android"
            folder.mkdir()
            manifest = folder / "latest.json"
            digest = "a" * 64
            (folder / (digest + ".apk")).write_bytes(b"signed")
            for invalid in ("{}", '{"sha256": "../private"}', "broken"):
                manifest.write_text(invalid)
                self.assertEqual(self.client.get("/downloads/SolveTrail.apk").status_code, 404)
            manifest.write_text('{"sha256": "' + digest + '"}')
            response = self.client.get("/downloads/SolveTrail.apk")
            self.assertIn("SolveTrail.apk", response["Content-Disposition"])
            self.assertEqual(b"".join(response.streaming_content), b"signed")

    @patch("training.views.downloads.directory", return_value=None)
    def test_only_fixed_release_files_are_public_and_read_only(self, _directory):
        with TemporaryDirectory() as directory, self.settings(BASE_DIR=Path(directory)):
            folder = Path(directory) / "downloads"
            folder.mkdir()
            self.assertEqual(self.client.get("/downloads/SolveTrail.apk").status_code, 404)
            (folder / "debug.apk").write_bytes(b"private")
            self.assertEqual(self.client.get("/downloads/debug.apk").status_code, 404)
            for filename, mime in (("SolveTrail.apk", "application/vnd.android.package-archive"),
                                   ("latest.json", "application/json")):
                (folder / filename).write_bytes(b"sample")
                url = f"/downloads/{filename}"
                response = self.client.get(url)
                self.assertEqual(response["Content-Type"], mime)
                self.assertIn("no-store", response["Cache-Control"])
                if filename.endswith(".apk"):
                    self.assertIn("attachment", response["Content-Disposition"])
                self.assertEqual(b"".join(response.streaming_content), b"sample")
                response = self.client.head(url)
                self.assertEqual(response["Content-Length"], "6")
                self.assertEqual(b"".join(response.streaming_content), b"")
            for url in ("/download/", "/download/qr.png", "/downloads/SolveTrail.apk", "/downloads/latest.json"):
                self.assertEqual(self.client.post(url).status_code, 405)
