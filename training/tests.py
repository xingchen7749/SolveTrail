import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from threading import Barrier
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.db import connections, transaction
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from .archive import archive_entry, build_entry, lock_owner
from .forms import RegisterForm
from .models import CatalogProblem, Platform, PlatformAccount, Problem, Record, SyncJob
from .platforms import InputError, from_url, resolve_problem
from .sync import claim_next, enqueue, expire_stale_jobs, run_job
from .sync_adapters.codeforces import CodeforcesClient
from .sync_adapters.common import SyncError


@transaction.atomic
def archive_synced_entry(owner, entry):
    lock_owner(owner)
    return archive_entry(owner, entry, entry.ref.platform)


def submission(pk, verdict="OK", index="A"):
    return {
        "id": pk, "verdict": verdict, "creationTimeSeconds": 1767240000,
        "problem": {"contestId": 2269, "index": index, "name": "Sample problem"},
    }


class PlatformTests(SimpleTestCase):
    def test_normalizes_supported_links(self):
        examples = [
            ("https://codeforces.com/problemset/problem/2269/a", "codeforces", "2269:A"),
            ("https://codeforces.com/gym/105979/problem/C1", "codeforces", "105979:C1"),
            ("https://codeforces.com/contest/921/problem/01", "codeforces", "921:01"),
            ("https://atcoder.jp/contests/abc001/tasks/abc001_1?lang=en", "atcoder", "abc001_1"),
            ("https://atcoder.jp/contests/joi2011ho/tasks/joi2011ho1", "atcoder", "joi2011ho1"),
            ("https://www.luogu.com.cn/problem/p1001", "luogu", "P1001"),
            ("https://ac.nowcoder.com/acm/contest/1123/A", "nowcoder", "1123:a"),
            ("https://ac.nowcoder.com/acm/problem/15553", "nowcoder", "15553"),
            ("https://leetcode.cn/problems/two-sum/description/", "leetcode-cn", "two-sum"),
            ("https://leetcode.com/problems/two-sum/", "leetcode", "two-sum"),
            ("https://qoj.ac/problem/23602", "qoj", "23602"),
        ]
        for link, platform, key in examples:
            with self.subTest(link=link):
                ref = from_url(link)
                self.assertEqual((ref.platform, ref.key, ref.original_url), (platform, key, link))
                self.assertEqual(from_url(ref.url).key, key)

    def test_rejects_other_hosts_and_mismatched_key(self):
        for link in ("https://codeforces.com.example.org/contest/1/problem/A",
                     "https://user@codeforces.com/contest/1/problem/A", "javascript:alert(1)"):
            with self.subTest(link=link), self.assertRaises(InputError):
                from_url(link)
        with self.assertRaises(InputError):
            resolve_problem("leetcode", "two-sum", "https://leetcode.cn/problems/two-sum/")
        with self.assertRaises(InputError):
            resolve_problem("codeforces", "2269B", "https://codeforces.com/contest/2269/problem/A")

    @patch("training.sync_adapters.codeforces.urlopen")
    @patch("training.sync_adapters.codeforces.time.sleep")
    @patch("training.sync_adapters.codeforces.time.monotonic", side_effect=[10.0, 10.0, 11.0, 12.1])
    def test_rate_limit_and_error_mapping(self, clock, sleep, open_url):
        body = open_url.return_value.__enter__.return_value
        body.read.side_effect = [b'{"status":"OK","result":[]}', b'{"status":"OK","result":[]}']
        client = CodeforcesClient()
        self.assertEqual(client.submissions("sample", 1, 500), [])
        self.assertEqual(client.submissions("sample", 500, 500), [])
        self.assertAlmostEqual(sleep.call_args.args[0], 1.1)
        with self.assertRaisesMessage(SyncError, "过于频繁"):
            client.read_response({"status": "FAILED", "comment": "Call limit exceeded"})
        with self.assertRaisesMessage(SyncError, "未找到"):
            client.read_response({"status": "FAILED", "comment": "handle not found"})


class RegistrationTests(TestCase):
    password = "Example-only-passphrase!237"

    def test_registration_entry_and_account_isolation(self):
        owner = get_user_model().objects.create_user(username="TrailUser")
        record, _ = archive_synced_entry(owner, build_entry(platform="qoj", key="23602"))
        client = Client(enforce_csrf_checks=True)
        login_url = reverse("login")
        register_url = reverse("register")
        dashboard_url = reverse("dashboard")

        self.assertContains(client.get(login_url), f'href="{register_url}">立即注册</a>')
        self.assertContains(client.get(register_url), f'href="{login_url}">返回登录</a>')
        self.assertEqual(get_user_model().objects.count(), 1)

        # A case variant of an existing username is a distinct account.
        response = client.post(register_url, {
            "username": "trailuser", "password1": self.password, "password2": self.password,
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
            "is_staff": "on", "is_superuser": "on",
        }, follow=True)
        self.assertRedirects(response, dashboard_url)
        self.assertContains(response, "训练总览")
        user = get_user_model().objects.get(username="trailuser")
        self.assertTrue(user.check_password(self.password))
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(response.wsgi_request.user.pk, user.pk)
        self.assertEqual(response.context["record_total"], 0)
        self.assertEqual(client.get(reverse("problem", args=[record.problem_id])).status_code, 404)
        self.assertRedirects(client.get(register_url), dashboard_url)
        self.assertRedirects(client.post(register_url, {
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }), dashboard_url)

        self.assertRedirects(client.post(reverse("logout"), {
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }), login_url)
        self.assertRedirects(client.post(login_url, {
            "username": user.username, "password": self.password,
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }), dashboard_url)

    def test_invalid_registration_shows_field_errors_without_echoing_passwords(self):
        get_user_model().objects.create_user(username="existing")
        cases = (
            ("existing", self.password, self.password, "username", "unique"),
            ("new", self.password, "A-different-password!726", "password2", "password_mismatch"),
            ("new", "123456", "123456", "password2", "password_too_short"),
        )
        for username, password1, password2, field, code in cases:
            with self.subTest(code=code):
                response = self.client.post(reverse("register"), {
                    "username": username, "password1": password1, "password2": password2,
                })
                self.assertEqual(response.status_code, 200)
                form = response.context["form"]
                self.assertTrue(form.has_error(field, code))
                self.assertContains(response, str(form.errors[field][0]))
                self.assertContains(response, f'value="{username}"')
                self.assertNotContains(response, f'value="{password1}"')
                self.assertNotContains(response, f'value="{password2}"')
                self.assertEqual(get_user_model().objects.count(), 1)
                self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_registration_requires_csrf_token(self):
        response = Client(enforce_csrf_checks=True).post(reverse("register"), {
            "username": "new", "password1": self.password, "password2": self.password,
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(get_user_model().objects.exists())


class RegistrationConcurrencyTests(TransactionTestCase):
    def test_concurrent_registrations_show_duplicate_username_error(self):
        ready_to_save = Barrier(2, timeout=10)
        save = RegisterForm.save

        def save_together(form):
            ready_to_save.wait()
            return save(form)

        def register():
            try:
                return Client().post(reverse("register"), {
                    "username": "same-user",
                    "password1": RegistrationTests.password,
                    "password2": RegistrationTests.password,
                })
            finally:
                connections.close_all()

        with patch.object(RegisterForm, "save", save_together), ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(register)
            second = executor.submit(register)
            rejected, created = sorted((first.result(), second.result()), key=lambda response: response.status_code)

        self.assertEqual(get_user_model().objects.filter(username="same-user").count(), 1)
        self.assertRedirects(created, reverse("dashboard"), fetch_redirect_response=False)
        self.assertContains(rejected, "该用户名已被使用")


class TrainingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="trail", password="example-only-LongPassword")
        cls.other = get_user_model().objects.create_user(username="other")
        cls.account = PlatformAccount.objects.create(
            owner=cls.owner, platform=Platform.CODEFORCES, handle="sample", handle_key="sample",
        )

    def setUp(self):
        self.client.force_login(self.owner)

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
            archive_synced_entry(self.owner, build_entry(platform="codeforces", key="2269A", handle=handle))
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["total"], 1)
        filtered = self.client.get(reverse("records"), {"platform": "codeforces", "account": self.account.pk, "verdict": "AC"})
        self.assertEqual(len(filtered.context["entries"]), 1)
        self.assertEqual(Record.objects.count(), 2)

    def test_records_paginate_filtered_days_with_undated_group_last(self):
        url = reverse("records")
        for day in range(1, 9):
            archive_synced_entry(self.owner, build_entry(
                platform="qoj", key="23602", submitted_at=f"2028-03-{day:02d}T00:00:00+08:00",
            ))
        archive_synced_entry(self.owner, build_entry(
            platform="qoj", key="23602", verdict="WA", submitted_at="2028-03-02T15:59:00Z",
        ))
        archive_synced_entry(self.owner, build_entry(platform="qoj", key="23603"))
        for owner, platform, key in [(self.other, "qoj", "99999"), (self.owner, "luogu", "P1001")]:
            archive_synced_entry(owner, build_entry(platform=platform, key=key, submitted_at="2028-03-02T16:00:00Z"))

        first = self.client.get(url, {"platform": "qoj"})
        self.assertEqual(list(first.context["page_obj"]), [date(2028, 3, n) for n in range(8, 1, -1)])
        self.assertEqual([r.verdict for r in first.context["entries"]][-2:], ["WA", "AC"])
        self.assertContains(first, "2 条", count=1)
        self.assertContains(first, "platform=qoj&amp;page=2")
        self.assertNotContains(first, "日期未知")
        self.assertNotContains(first, "99999")
        self.assertNotContains(first, "P1001")

        second = self.client.get(url, {"platform": "qoj", "page": 2})
        self.assertEqual(list(second.context["page_obj"]), [date(2028, 3, 1), None])
        self.assertContains(second, "日期未知")
        self.assertContains(self.client.get(url, {"platform": "qoj", "verdict": "RE"}), "暂无符合条件的记录")

    def test_record_search_filters_before_pagination_and_counts_submissions(self):
        url = reverse("records")
        for day in range(1, 9):
            archive_synced_entry(self.owner, build_entry(
                platform="luogu", key="P1001", title="Sum Pair", handle="Practice",
                submitted_at=f"2028-03-{day:02d}T12:30:00+08:00",
            ))
        archive_synced_entry(self.owner, build_entry(platform="luogu", key="P1001", verdict="WA"))
        archive_synced_entry(self.other, build_entry(platform="luogu", key="P1002", title="Secret Pair", handle="Private"))
        archive_synced_entry(self.owner, build_entry(platform="qoj", key="23602"))
        for term, count in [("PAIR", 9), ("p1001", 9), ("洛谷", 9), ("LuOgU", 9), ("practice", 8)]:
            with self.subTest(term=term):
                response = self.client.get(url, {"q": term, "page": 2})
                self.assertContains(response, f"共 {count} 条")
                self.assertContains(response, "2028年3月1日")
                self.assertNotContains(response, "Secret Pair")
                self.assertNotContains(response, "23602")
        filtered = self.client.get(url, {"q": "sum", "platform": "luogu", "account": "unassigned", "verdict": "WA"})
        self.assertContains(filtered, "共 1 条")
        self.assertContains(filtered, "日期未知")
        self.assertNotContains(filtered, "更多筛选")
        self.assertContains(filtered, '<option value="unassigned" selected>未关联</option>', html=True)
        self.assertContains(self.client.get(url, {"q": "private"}), "暂无符合条件的记录。")
        self.assertContains(self.client.get(url), "共 10 条")
        other_account = PlatformAccount.objects.get(owner=self.other)
        self.assertEqual(self.client.get(url, {"q": "pair", "account": other_account.pk}).status_code, 404)

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 5, 31))
    def test_dashboard_heatmap_uses_local_dates_and_distinct_problems(self, localdate):
        for key, stamp, handle, verdict in [
            ("B", "2027-05-31T15:59:00Z", "sample", "AC"),
            ("C", "2027-05-31T16:00:00Z", "sample", "AC"),
            ("D", "2027-11-30T15:59:00Z", "sample", "AC"),
            ("E", "2027-11-30T16:00:00Z", "sample", "AC"),
            ("A", "2028-02-29T15:59:00Z", "sample", "AC"),
            ("A", "2028-02-29T16:00:00Z", "sample", "AC"),
            ("A", "2028-02-29T17:00:00Z", "second", "AC"),
            ("F", "2028-02-29T18:00:00Z", "sample", "WA"),
            ("G", "2028-05-31T15:59:00Z", "sample", "AC"),
            ("H", "2028-05-31T16:00:00Z", "sample", "AC"),
            ("I", "", "sample", "AC"),
        ]:
            archive_synced_entry(self.owner, build_entry(
                platform="codeforces", key=f"2269{key}", handle=handle, verdict=verdict, submitted_at=stamp,
            ))
        canonical = Problem.objects.get(platform=Platform.CODEFORCES, key="2269:A")
        alias = Problem.objects.create(platform=Platform.VJUDGE, key="CodeForces-2269A", canonical=canonical)
        Record.objects.create(owner=self.owner, problem=alias, identity="alias", verdict="AC",
                              submitted_at=datetime.fromisoformat("2028-02-29T19:00:00Z"))
        archive_synced_entry(self.other, build_entry(
            platform="codeforces", key="2269J", submitted_at="2028-02-29T20:00:00Z",
        ))

        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["total"], 8)
        self.assertContains(response, "刷题热力图")
        self.assertNotContains(response, "最近 7 天过题")
        heatmap = response.context["heatmap"]
        self.assertEqual(heatmap["selected"]["months"], 12)
        expected = [(date(2028, 3, 1), 2, 5), (date(2027, 12, 1), 3, 7), (date(2027, 6, 1), 5, 9)]
        for period, (start, solved, archived) in zip(heatmap["periods"], expected, strict=True):
            with self.subTest(months=period["months"]):
                self.assertEqual((period["start"], period["solved"], period["archived"]), (start, solved, archived))
                self.assertEqual(period["first_month"], start.month)
                self.assertEqual(period["first_week"] + period["week_count"], len(heatmap["weeks"]))
                week = heatmap["weeks"][period["first_week"]]
                self.assertEqual(week["days"][start.weekday()]["date"], start)
        days = {cell["date"]: cell for week in heatmap["weeks"] for cell in week["days"] if cell}
        self.assertEqual((min(days), max(days)), (date(2027, 6, 1), date(2028, 5, 31)))
        march_first = days[date(2028, 3, 1)]
        self.assertEqual((march_first["solved"], march_first["archived"], march_first["level"]), (1, 4, 1))
        self.assertEqual(heatmap["focus_date"], date(2028, 5, 31))
        for week in heatmap["weeks"]:
            self.assertEqual(len(week["days"]), 7)
            for row, day in enumerate(week["days"]):
                if day:
                    self.assertEqual(day["date"].weekday(), row)

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 2, 29))
    def test_dashboard_heatmap_renders_all_dates_with_empty_history(self, localdate):
        response = self.client.get(reverse("dashboard"))
        heatmap = response.context["heatmap"]
        annual = heatmap["selected"]
        days = [cell for week in heatmap["weeks"] for cell in week["days"] if cell]
        self.assertEqual((annual["solved"], annual["archived"]), (0, 0))
        self.assertEqual((days[0]["date"], days[-1]["date"], len(days)), (date(2027, 3, 1), date(2028, 2, 29), 366))
        self.assertTrue(all(day["level"] == 0 for day in days))
        rendered_dates = re.findall(rb'data-activity-date="([\d-]+)"', response.content)
        self.assertEqual(rendered_dates, [day["date"].isoformat().encode() for day in days])
        self.assertContains(response, 'aria-label="2028-02-29 星期二 · AC 0 题 · 归档 0 条"')
        self.assertContains(response, 'data-activity-tooltip aria-hidden="true" hidden')

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 5, 31))
    def test_dashboard_heatmap_restricts_initial_calendar_to_requested_range(self, localdate):
        response = self.client.get(reverse("dashboard"), {"range": "3", "date": "2028-02-29"})
        heatmap = response.context["heatmap"]
        self.assertEqual(heatmap["selected"]["start"], date(2028, 3, 1))
        self.assertContains(response, 'class="activity-week" hidden', count=heatmap["selected"]["first_week"])
        self.assertContains(response, 'data-activity-date="2028-02-29" tabindex="-1" disabled aria-pressed="true"', count=1)
        self.assertContains(response, 'data-activity-date="2028-05-31" tabindex="0" aria-pressed="false"', count=1)
        self.assertContains(response, 'name="range" value="3"', count=1)
        self.assertContains(response, 'class="activity-month" data-month="3" aria-hidden="true">3月</span>')

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 3, 1))
    def test_dashboard_day_records_filter_and_paginate_all_dated_verdicts(self, localdate):
        dashboard = reverse("dashboard")
        today = []
        for minute in range(7):
            entry = build_entry(
                platform="codeforces", key="2269A", verdict="WA" if minute == 6 else "AC",
                submitted_at=f"2028-02-29T16:{minute:02d}:00Z",
            )
            today.append(archive_synced_entry(self.owner, entry)[0])
        previous = archive_synced_entry(self.owner, build_entry(
            platform="codeforces", key="2269B", submitted_at="2028-02-29T15:59:59Z",
        ))[0]
        for owner, key, stamp in [
            (self.owner, "2269C", "2028-03-01T16:00:00Z"),
            (self.owner, "2269D", ""),
            (self.other, "2269E", "2028-02-29T16:00:00Z"),
        ]:
            archive_synced_entry(owner, build_entry(platform="codeforces", key=key, submitted_at=stamp))

        response = self.client.get(dashboard)
        page = response.context["page_obj"]
        self.assertEqual(page.paginator.count, 7)
        self.assertEqual([row.pk for row in page], [row.pk for row in reversed(today[1:])])
        self.assertEqual(page[0].verdict, "WA")
        self.assertContains(response, 'data-day-records-content="2028-03-01"')
        self.assertContains(response, "今日记录")
        self.assertContains(response, '?date=2028-03-01&amp;range=12&amp;page=2#day-records')

        second = self.client.get(dashboard, {
            "date": "2028-03-01", "range": "3", "page": 2, "fragment": "day-records",
        })
        self.assertEqual([row.pk for row in second.context["page_obj"]], [today[0].pk])
        self.assertContains(second, '?date=2028-03-01&amp;range=3&amp;page=1#day-records')
        self.assertNotContains(second, "刷题热力图")
        self.assertNotContains(second, "fragment=day-records")

        historical = self.client.get(dashboard, {"date": "2028-02-29", "range": "6"})
        self.assertEqual([row.pk for row in historical.context["page_obj"]], [previous.pk])
        self.assertEqual(historical.context["heatmap"]["selected"]["months"], 6)
        self.assertContains(historical, 'data-day-records-content="2028-02-29"')
        self.assertContains(historical, "当日记录")

        archived = self.client.get(reverse("records"))
        self.assertContains(archived, "日期未知")
        self.assertEqual(list(archived.context["page_obj"]), [date(2028, 3, 2), date(2028, 3, 1), date(2028, 2, 29), None])

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 3, 1))
    def test_dashboard_day_records_invalid_dates_empty_state_and_login(self, localdate):
        dashboard = reverse("dashboard")
        for value in ("bad", "2028-2-29", "2028-02-30", "2028-03-02", "2027-03-01"):
            with self.subTest(value=value):
                response = self.client.get(dashboard, {"date": value, "fragment": "day-records"})
                self.assertContains(response, 'data-day-records-content="2028-03-01"')

        empty = self.client.get(dashboard, {"date": "2028-02-28", "range": "1"})
        self.assertContains(empty, "当天暂无归档记录。")
        self.assertEqual(empty.context["page_obj"].paginator.count, 0)
        self.assertEqual(empty.context["heatmap"]["selected"]["months"], 12)
        self.assertEqual(Client().get(dashboard, {"fragment": "day-records"}).status_code, 302)

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 3, 1))
    def test_day_records_link_to_saved_problem_urls_and_use_page_fallbacks(self, localdate):
        original = Problem.objects.create(
            platform=Platform.CODEFORCES, key="2269:A", url="https://codeforces.com/contest/2269/problem/A",
        )
        missing_atcoder = Problem.objects.create(platform=Platform.ATCODER, key="arc001_a")
        old_atcoder = Problem.objects.create(platform=Platform.ATCODER, key="abc483_e")
        public_url = "https://atcoder.jp/contests/abc483/tasks/abc483_e"
        CatalogProblem.objects.create(source="a-old", problem=old_atcoder, title="Old title", url="javascript:void(0)")
        CatalogProblem.objects.create(source="b-bank", problem=old_atcoder, title="Public title", url=public_url)

        gym_url = "https://codeforces.com/gym/104001/problem/A"
        atcoder_url = "https://atcoder.jp/contests/abc042/tasks/arc058_b"
        qoj_url = "https://qoj.ac/contest/9/problem/42"
        vjudge_mapped = "https://vjudge.net/problem/CodeForces-2269A"
        vjudge_unmapped = "https://vjudge.net/problem/HDU-1000"
        vjudge_atcoder = "https://vjudge.net/problem/AtCoder-arc001_a"
        gym = Problem.objects.create(
            platform=Platform.CODEFORCES, key="104001:A", url="https://codeforces.com/contest/104001/problem/A",
        )
        atcoder = Problem.objects.create(platform=Platform.ATCODER, key="arc058_b")
        qoj = Problem.objects.create(platform=Platform.QOJ, key="42", url="https://qoj.ac/problem/42")
        mapped = Problem.objects.create(
            platform=Platform.VJUDGE, key="CodeForces-2269A", url=vjudge_mapped, canonical=original,
        )
        unmapped = Problem.objects.create(platform=Platform.VJUDGE, key="HDU-1000", url=vjudge_unmapped)
        atcoder_alias = Problem.objects.create(platform=Platform.VJUDGE, key="AtCoder-arc001_a", canonical=missing_atcoder)
        legacy = Problem.objects.create(platform=Platform.CODEFORCES, key="2269:B")
        urls = [
            (gym, gym_url, gym_url),
            (atcoder, atcoder_url, atcoder_url),
            (qoj, qoj_url, qoj_url),
            (mapped, vjudge_mapped, original.url),
            (unmapped, "HDU-1000", vjudge_unmapped),
            (atcoder_alias, vjudge_atcoder, vjudge_atcoder),
            (old_atcoder, "", public_url),
            (legacy, "javascript:void(0)", "https://codeforces.com/contest/2269/problem/B"),
            (missing_atcoder, "https://example.com/contests/arc001/tasks/arc001_a", ""),
        ]
        for index, (problem, stored_url, _) in enumerate(urls):
            Record.objects.create(
                owner=self.owner, problem=problem, identity=f"problem-link-{index}", verdict="AC",
                original_url=stored_url, submitted_at=datetime.fromisoformat(f"2028-03-01T12:{20 - index:02d}:00+08:00"),
            )

        for page_number, offset in enumerate((0, 6), start=1):
            response = self.client.get(reverse("dashboard"), {
                "date": "2028-03-01", "page": page_number, "fragment": "day-records",
            })
            expected = [url for _, _, url in urls[offset:offset + 6]]
            self.assertEqual([row.problem_link for row in response.context["page_obj"]], expected)
            for url in filter(None, expected):
                self.assertContains(response, f'href="{url}" target="_blank" rel="noopener noreferrer"')
            self.assertContains(response, "原题 ↗", count=sum(bool(url) for url in expected))
            self.assertNotContains(response, "javascript:void(0)")

        detail_url = reverse("problem", args=[missing_atcoder.pk])
        self.assertContains(response, f'href="{detail_url}"')
        archive = self.client.get(reverse("records"))
        for problem, _, url in urls:
            with self.subTest(problem=problem.key):
                detail = reverse("problem", args=[problem.pk])
                self.assertContains(archive, f'<a class="item-title" href="{detail}">{problem}</a>', html=True)
                if url:
                    self.assertContains(archive, (
                        f'<a class="button" href="{url}" target="_blank" rel="noopener noreferrer" '
                        f'aria-label="查看原题 {problem}">查看原题 ↗</a>'
                    ), html=True)
                else:
                    self.assertNotContains(archive, f'aria-label="查看原题 {problem}"')
        self.assertNotContains(archive, "javascript:void(0)")

    def test_sync_merges_existing_submission_and_rejudge(self):
        archive_synced_entry(self.owner, build_entry(
            platform="codeforces", key="2269A", handle=self.account.handle, external_id="42",
        ))
        job, created = enqueue(self.account)
        duplicate, duplicate_created = enqueue(self.account)
        self.assertTrue(created)
        self.assertFalse(duplicate_created)
        self.assertEqual(duplicate.pk, job.pk)
        client = Mock()
        client.submissions.return_value = [submission(42, verdict="WRONG_ANSWER")]
        run_job(claim_next(), client)
        record = Record.objects.get()
        self.assertEqual(record.account, self.account)
        self.assertEqual(record.sources, ["codeforces"])
        self.assertEqual(record.verdict, "WA")
        status = self.client.get(reverse("sync-status", args=[self.account.pk])).json()
        self.assertEqual((status["status"], status["fetched"], status["imported"]), ("success", 1, 0))

    @patch("training.sync_adapters.codeforces.PAGE_SIZE", 3)
    def test_sync_failure_leaves_records_then_retry_finishes_pagination(self):
        archive_synced_entry(self.owner, build_entry(platform="qoj", key="23602"))
        first, _ = enqueue(self.account)
        client = Mock()
        client.submissions.side_effect = [[submission(5), submission(4), submission(3)], SyncError("超时")]
        run_job(claim_next(), client)
        first.refresh_from_db()
        self.assertEqual(first.status, SyncJob.Status.FAILED)
        self.assertEqual(Record.objects.count(), 4)
        self.assertEqual(first.imported, 3)

        retry, _ = enqueue(self.account)
        self.assertEqual(retry.pk, first.pk)
        client.reset_mock()
        client.submissions.side_effect = [
            [submission(5), submission(4), submission(3)],
            [submission(3), submission(2), submission(1)],
            [submission(1)],
        ]
        run_job(claim_next(), client)
        retry.refresh_from_db()
        self.assertEqual((retry.status, retry.fetched, retry.imported), (SyncJob.Status.SUCCESS, 5, 5))
        self.assertEqual([call.args[1] for call in client.submissions.call_args_list], [1, 3, 5])
        self.assertEqual(Record.objects.count(), 6)

    def test_stale_worker_job_is_retryable(self):
        enqueue(self.account)
        claimed = claim_next()
        SyncJob.objects.filter(pk=claimed.pk).update(heartbeat_at=timezone.now() - timedelta(minutes=3))
        self.assertEqual(expire_stale_jobs(), 1)
        _, created = enqueue(self.account)
        self.assertTrue(created)

    def test_retired_catalog_and_list_routes(self):
        record, _ = archive_synced_entry(self.owner, build_entry(platform="codeforces", key="2269A", title="Demo"))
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
        record, _ = archive_synced_entry(self.owner, build_entry(platform="qoj", key="23602"))
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("problem", args=[record.problem_id])).status_code, 404)
        self.assertEqual(self.client.get(reverse("sync-status", args=[self.account.pk])).status_code, 404)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.owner)
        self.assertEqual(protected.post(reverse("start-sync", args=[self.account.pk])).status_code, 403)
        self.assertEqual(Client().get(reverse("dashboard")).status_code, 302)
