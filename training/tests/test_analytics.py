from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from training.models import ActivityDay, AdminMemberLink, FeatureDay, PlatformAccount, UserActivity
from training.services import analytics


class AnalyticsTests(TestCase):
    def setUp(self):
        self.member = get_user_model().objects.create_user("member")
        self.admin = get_user_model().objects.create_superuser("owner")

    def test_navigation_and_sync_without_javascript(self):
        self.client.force_login(self.member)
        account = PlatformAccount.objects.create(owner=self.member, platform="codeforces", handle="cf", handle_key="cf")
        for _ in range(2):
            self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        self.client.get(reverse("dashboard"), {"fragment": "day-records"})
        self.client.get(reverse("records"), HTTP_X_SOLVETRAIL_FRAGMENT="1")
        self.client.get(reverse("tracker"), {"fragment": "results"})
        self.assertEqual(self.client.post(reverse("start-sync", args=[account.pk])).status_code, 302)
        for _ in range(3):
            self.client.get(reverse("sync-status", args=[account.pk]))
        self.client.post(reverse("start-sync", args=[account.pk]))
        self.client.post(reverse("start-sync", args=[account.pk + 1]))
        self.assertEqual(ActivityDay.objects.get().views, 2)
        self.assertEqual(FeatureDay.objects.get(feature="start-sync").uses, 1)
        self.assertEqual(analytics.report()["dau"], 1)

    def test_bulk_and_contest_actions(self):
        self.client.force_login(self.member)
        url = reverse("contest-center-action")
        self.client.post(url, {"action": "verify", "url": "invalid"})
        self.assertFalse(FeatureDay.objects.exists())
        for handle in ("first", "second"):
            PlatformAccount.objects.create(owner=self.member, platform="codeforces", handle=handle, handle_key=handle)
        self.client.post(reverse("start-all-sync"))
        self.assertEqual(FeatureDay.objects.get(feature="start-all-sync").uses, 1)
        self.client.post(url, {"action": "verify", "url": "https://codeforces.com/contest/12"})
        self.client.post(url, {"action": "tracker", "kind": "codeforces"})
        self.assertEqual(FeatureDay.objects.get(feature="verify").uses, 1)
        self.assertEqual(FeatureDay.objects.get(feature="tracker-refresh").uses, 1)

    def test_permissions_empty_state_and_viewed_member(self):
        url = reverse("admin-analytics")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin)
        ActivityDay.objects.all().delete()
        UserActivity.objects.all().delete()
        self.assertContains(self.client.get(url), "暂无采集记录")
        AdminMemberLink.objects.create(administrator=self.admin, member=self.member)
        self.client.get(reverse("dashboard"))
        self.assertEqual(UserActivity.objects.get().user, self.admin)
        self.assertContains(self.client.get(url), "训练总览")
        self.assertEqual(self.client.post(url).status_code, 405)

    def test_shanghai_midnight_and_online_cutoff(self):
        start = datetime(2026, 12, 4, 15, 59, tzinfo=UTC)
        for minute in (0, 1):
            with patch("training.services.analytics.timezone.now", return_value=start + timedelta(minutes=minute)):
                analytics.record_activity(self.member)
                self.assertEqual(analytics.report()["online"], 1)
        self.assertEqual(ActivityDay.objects.count(), 2)
        with patch("training.services.analytics.timezone.now", return_value=start + timedelta(minutes=6)):
            self.assertEqual(analytics.report()["online"], 0)

    @override_settings(ANALYTICS_TRUSTED_PROXIES="10.0.0.0/8", ANALYTICS_GEOLITE2_PATH="missing.mmdb")
    def test_login_ip(self):
        req = RequestFactory().get("/", REMOTE_ADDR="8.8.8.8", HTTP_X_FORWARDED_FOR="1.1.1.1")
        self.assertEqual(analytics.client_ip(req), "8.8.8.8")
        req.META.update(REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="1.1.1.1, 2606:4700:4700::1111, 10.0.0.2")
        analytics.record_login(None, req, self.member)
        activity = UserActivity.objects.get()
        self.assertEqual(activity.login_ip, "2606:4700:4700::1111")
        self.assertEqual(activity.login_region, "")


class ConcurrentVisitsTests(TransactionTestCase):
    def test_parallel_first_views(self):
        member = get_user_model().objects.create_user("member")
        client = Client()
        client.force_login(member)
        UserActivity.objects.all().delete()
        ActivityDay.objects.all().delete()
        barrier = Barrier(2)

        def visit(_):
            browser = Client()
            browser.cookies = client.cookies.copy()
            try:
                barrier.wait(timeout=10)
                return browser.get(reverse("records")).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(visit, range(2))), [200, 200])
        self.assertEqual(ActivityDay.objects.get().views, 2)
        self.assertEqual(FeatureDay.objects.get().uses, 2)
