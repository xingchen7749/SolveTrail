from datetime import date

from django.test import Client
from django.urls import reverse

from training.models import PlatformAccount, Record
from .helpers import archive_submission, TrainingCase


class RecordTests(TrainingCase):
    def test_removed_record_entry_points(self):
        for page in ("dashboard", "records"):
            response = self.client.get(reverse(page))
            self.assertNotContains(response, "/records/new/")
            self.assertNotContains(response, "/imports/")
        for path in ("/records/new/", "/imports/", "/imports/template.csv", "/imports/1/", "/imports/1/confirm/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
                self.assertEqual(self.client.post(path).status_code, 404)

    def test_same_problem_multiple_accounts_counts_once_and_filters(self):
        for handle in ["sample", "second"]:
            archive_submission(self.owner, platform="codeforces", key="2269A", handle=handle)
        response = self.client.get(reverse("dashboard"))
        counts = {"submissions": 2, "accepted": 2, "solved": 1, "ratio": "100.0%"}
        self.assertEqual(response.context["total_stats"], {"label": "trail", "is_total": True, **counts})
        self.assertEqual(response.context["platform_stats"], [
            {"platform": "codeforces", "label": "Codeforces", **counts},
        ])
        filtered = self.client.get(reverse("records"), {"platform": "codeforces", "account": self.account.pk, "verdict": "AC"})
        self.assertEqual(len(filtered.context["entries"]), 1)
        self.assertEqual(Record.objects.count(), 2)

    def test_records_paginate_filtered_days_with_undated_group_last(self):
        url = reverse("records")
        for day in range(1, 9):
            archive_submission(
                self.owner, platform="qoj", key="23602", submitted_at=f"2028-03-{day:02d}T00:00:00+08:00",
            )
        archive_submission(
            self.owner, platform="qoj", key="23602", verdict="WA", submitted_at="2028-03-02T15:59:00Z",
        )
        archive_submission(self.owner, platform="qoj", key="23603")
        for owner, platform, key in [(self.other, "qoj", "99999"), (self.owner, "luogu", "P1001")]:
            archive_submission(owner, platform=platform, key=key, submitted_at="2028-03-02T16:00:00Z")

        first = self.client.get(url, {"platform": "qoj"})
        self.assertEqual(list(first.context["page_obj"]), [date(2028, 3, n) for n in range(8, 1, -1)])
        self.assertEqual([r.verdict for r in first.context["entries"]][-2:], ["WA", "AC"])
        self.assertContains(first, '<section class="panel record-day">', count=7)
        self.assertContains(first, "2 条", count=1)
        self.assertContains(first, "platform=qoj&amp;page=2")
        self.assertNotContains(first, "日期未知")
        self.assertNotContains(first, "99999")
        self.assertNotContains(first, "P1001")

        second = self.client.get(url, {"platform": "qoj", "page": 2})
        self.assertEqual(list(second.context["page_obj"]), [date(2028, 3, 1), None])
        self.assertContains(second, '<section class="panel record-day">', count=2)
        self.assertContains(second, "日期未知")
        self.assertContains(self.client.get(url, {"platform": "qoj", "verdict": "RE"}), "暂无符合条件的记录")

    def test_record_search_filters_before_pagination_and_counts_submissions(self):
        url = reverse("records")
        for day in range(1, 9):
            archive_submission(
                self.owner, platform="luogu", key="P1001", title="Sum Pair", handle="Practice",
                submitted_at=f"2028-03-{day:02d}T12:30:00+08:00",
            )
        archive_submission(self.owner, platform="luogu", key="P1001", verdict="WA")
        archive_submission(self.other, platform="luogu", key="P1002", title="Secret Pair", handle="Private")
        archive_submission(self.owner, platform="qoj", key="23602")
        for term, count in [("PAIR", 9), ("p1001", 9), ("洛谷", 9), ("LuOgU", 9), ("practice", 8)]:
            with self.subTest(term=term):
                response = self.client.get(url, {"q": term, "page": 2})
                self.assertEqual(len(response.context["entries"]), count - 7)
                self.assertContains(response, "2028年3月1日")
                self.assertNotContains(response, "Secret Pair")
                self.assertNotContains(response, "23602")
        filtered = self.client.get(url, {"q": "sum", "platform": "luogu", "account": "unassigned", "verdict": "WA"})
        self.assertContains(filtered, "<small>1 条</small>")
        self.assertContains(filtered, "日期未知")
        self.assertNotContains(filtered, "更多筛选")
        self.assertContains(filtered, '<option value="unassigned" selected>未关联</option>', html=True)
        self.assertContains(self.client.get(url, {"q": "private"}), "暂无符合条件的记录。")
        page = self.client.get(url)
        self.assertNotContains(page, "历史提交记录")
        self.assertNotContains(page, "共 10 条")
        other_account = PlatformAccount.objects.get(owner=self.other)
        self.assertEqual(self.client.get(url, {"q": "pair", "account": other_account.pk}).status_code, 404)

    def test_retired_catalog_and_list_routes(self):
        record = archive_submission(self.owner, platform="codeforces", key="2269A", title="Demo")
        for path in (
            "/catalog/", "/catalog/?scope=public", "/catalog/refresh/", "/catalog/metadata/",
            "/lists/", "/lists/1/", "/lists/1/add/", "/lists/1/rename/", "/lists/1/delete/",
            "/lists/1/bulk/", "/lists/1/bulk/1/", "/lists/1/bulk/1/confirm/", "/lists/1/remove/2/",
            "/lists/1/luogu-record/", f"/catalog/{record.problem_id}/save/",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
                self.assertEqual(self.client.post(path).status_code, 404)


    def test_csrf_and_owner_isolation(self):
        record = archive_submission(self.owner, platform="qoj", key="23602")
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("problem", args=[record.problem_id])).status_code, 404)
        self.assertEqual(self.client.get(reverse("sync-status", args=[self.account.pk])).status_code, 404)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.owner)
        self.assertEqual(protected.post(reverse("start-sync", args=[self.account.pk])).status_code, 403)
        self.assertEqual(Client().get(reverse("dashboard")).status_code, 302)
