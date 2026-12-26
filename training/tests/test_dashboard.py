import re
from datetime import date, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from training.models import CatalogProblem, Platform, PlatformAccount, Problem, Record, SyncJob
from training.services.sync import SYNC_PLATFORMS
from .helpers import archive_submission, TrainingCase


class DashboardTests(TrainingCase):
    def test_dashboard_orders_heatmap_records_and_sync_top_to_bottom(self):
        content = self.client.get(reverse("dashboard")).content.decode()
        self.assertLess(content.index("平台分布"), content.index('id="rating-title"'))
        self.assertLess(content.index('id="rating-title"'), content.index("刷题热力图"))
        self.assertLess(content.index("刷题热力图"), content.index('id="day-records"'))
        self.assertLess(content.index('id="day-records"'), content.index("平台同步"))

    def test_dashboard_total_card_uses_owner_username(self):
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["total_stats"], {
            "label": "trail",
            "submissions": 0,
            "accepted": 0,
            "solved": 0,
            "ratio": "0.0%",
            "is_total": True,
        })
        self.assertNotContains(response, "累计过题")
        self.assertNotContains(response, "<dt>归档记录</dt>")
        content = response.content.decode()
        self.assertNotIn('class="training-summary"', content)
        self.assertLess(content.index("平台分布"), content.index('<span class="platform-name">trail</span>'))

    def test_dashboard_sync_card_uses_compact_layout(self):
        SyncJob.objects.create(
            account=self.account, status=SyncJob.Status.SUCCESS,
            fetched=103, imported=103, skipped=2,
        )
        content = self.client.get(reverse("dashboard")).content.decode()
        self.assertLess(content.index('class="sync-platform"'), content.index('class="sync-handle"'))
        self.assertLess(content.index('class="sync-handle"'), content.index("data-sync-label"))
        self.assertNotIn('class="sync-stats"', content)
        self.assertNotIn("data-sync-read", content)
        self.assertNotIn("data-sync-imported", content)
        self.assertIn("跳过 2", content)

    def test_dashboard_sync_cards_show_all_bound_platforms_in_order(self):
        latest = {}
        for platform in SYNC_PLATFORMS:
            account = self.account
            if platform != self.account.platform:
                handle = f"user-{platform}"
                account = PlatformAccount.objects.create(
                    owner=self.owner, platform=platform, handle=handle, handle_key=handle,
                )
            if platform in (Platform.CODEFORCES, Platform.ATCODER):
                SyncJob.objects.create(account=account, status=SyncJob.Status.SUCCESS)
                latest[account.pk] = SyncJob.objects.create(account=account, status=SyncJob.Status.FAILED)
        response = self.client.get(reverse("dashboard"))
        rows = response.context["accounts"]
        expected = [value for value, _ in Platform.choices if value in SYNC_PLATFORMS]
        self.assertEqual([row["account"].platform for row in rows], expected)
        for row in rows:
            self.assertEqual(row["job"], latest.get(row["account"].pk))
            self.assertContains(response, row["account"].handle)

    def test_dashboard_sync_actions_start_without_leaving_page(self):
        content = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn("data-sync-form", content)
        self.assertIn(f'data-status-url="{reverse("sync-status", args=[self.account.pk])}"', content)
        self.assertNotIn("data-sync-url", content)

    def test_dashboard_shows_sync_all_button(self):
        content = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn("data-sync-all", content)
        self.assertIn(f'action="{reverse("start-all-sync")}"', content)
        self.assertIn("全部同步", content)

    def test_dashboard_platform_distribution_shows_bound_platforms_only(self):
        PlatformAccount.objects.create(owner=self.owner, platform=Platform.QOJ, handle="qoj-user")
        problems = {key: Problem.objects.create(platform=Platform.CODEFORCES, key=f"900{key}") for key in "ABC"}
        for i, (key, verdict) in enumerate([("A", "AC"), ("A", "AC"), ("B", "WA"), ("C", "AC")], 1):
            Record.objects.create(
                owner=self.owner, account=self.account, problem=problems[key],
                verdict=verdict, identity=f"cf-{i}", submitted_at=timezone.now(),
            )
        luogu = Problem.objects.create(platform=Platform.LUOGU, key="P1001")
        Record.objects.create(
            owner=self.owner, problem=luogu, verdict="AC",
            identity="luogu-1", submitted_at=timezone.now(),
        )

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.context["total_stats"], {
            "label": "trail",
            "submissions": 5,
            "accepted": 4,
            "solved": 3,
            "ratio": "80.0%",
            "is_total": True,
        })
        self.assertEqual(response.context["platform_stats"], [
            {
                "platform": Platform.CODEFORCES, "label": "Codeforces",
                "submissions": 4, "accepted": 3, "solved": 2, "ratio": "75.0%",
            },
            {
                "platform": Platform.QOJ, "label": "QOJ",
                "submissions": 0, "accepted": 0, "solved": 0, "ratio": "0.0%",
            },
        ])
        self.assertContains(response, 'class="platform-stat"', count=2)
        self.assertContains(response, "platform-stat-total", count=1)
        content = response.content.decode()
        self.assertLess(content.index("平台分布"), content.index('<span class="platform-name">trail</span>'))
        self.assertLess(content.index('<span class="platform-name">trail</span>'), content.index("Codeforces"))
        self.assertLess(content.index("Codeforces"), content.index("QOJ"))

    def test_dashboard_platform_distribution_empty_without_accounts(self):
        user = get_user_model().objects.create_user("no-accounts")
        self.client.force_login(user)

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.context["platform_stats"], [])
        self.assertEqual(response.context["total_stats"]["label"], "no-accounts")
        self.assertEqual(response.context["total_stats"]["submissions"], 0)
        self.assertContains(response, "尚未绑定平台账号。")
        self.assertNotContains(response, "总计")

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
            archive_submission(
                self.owner, platform="codeforces", key=f"2269{key}", handle=handle, verdict=verdict, submitted_at=stamp,
            )
        canonical = Problem.objects.get(platform=Platform.CODEFORCES, key="2269:A")
        alias = Problem.objects.create(platform=Platform.VJUDGE, key="CodeForces-2269A", canonical=canonical)
        Record.objects.create(owner=self.owner, problem=alias, identity="alias", verdict="AC",
                              submitted_at=datetime.fromisoformat("2028-02-29T19:00:00Z"))
        archive_submission(self.other, platform="codeforces", key="2269J", submitted_at="2028-02-29T20:00:00Z")

        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["total_stats"]["solved"], 8)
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
        self.assertContains(response, '<form class="activity-scroll" method="get" action="/" data-activity-scroll>')
        self.assertNotContains(response, 'action="/#day-records"')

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
        today = [
            archive_submission(self.owner, platform="codeforces", key="2269A",
                               verdict="WA" if minute == 6 else "AC", submitted_at=f"2028-02-29T16:{minute:02d}:00Z")
            for minute in range(7)
        ]
        previous = archive_submission(
            self.owner, platform="codeforces", key="2269B", submitted_at="2028-02-29T15:59:59Z",
        )
        for owner, key, stamp in [
            (self.owner, "2269C", "2028-03-01T16:00:00Z"),
            (self.owner, "2269D", ""),
            (self.other, "2269E", "2028-02-29T16:00:00Z"),
        ]:
            archive_submission(owner, platform="codeforces", key=key, submitted_at=stamp)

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
