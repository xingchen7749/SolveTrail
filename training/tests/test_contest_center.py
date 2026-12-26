from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from django.test import Client, SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from training.contests import calendar_sources, catalog, contest_center, contest_progress
from training.models import (
    CatalogJob, ContestCenterSource, ContestParticipation, Platform, PlatformAccount, SyncJob,
)
from training.sync_adapters.common import SyncError
from .contest_fixtures import ContestCase, START, SECOND, END


class SourceParserTests(SimpleTestCase):
    def test_all_calendar_sources_use_official_ids_and_dates(self):
        sample_time = (START + timedelta(hours=9)).replace(tzinfo=None).isoformat(" ") + "+0900"
        atcoder = f'<table><tr><td><time>{sample_time}</time></td><td><a href="/contests/abc1">ABC &amp; friends</a></td><td>02:00</td></tr></table>'
        samples = {
            Platform.ATCODER: atcoder,
            Platform.CODEFORCES: {"result": [{"id": 12, "name": "CF", "startTimeSeconds": SECOND,
                                             "durationSeconds": 7200}]},
            Platform.NOWCODER: "<div data-json='{\"contestId\":12,\"contestName\":\"Now\","
                               f"\"contestStartTime\":{SECOND * 1000},\"contestEndTime\":{END * 1000}" + "}'></div>",
            Platform.LUOGU: {"data": {"contests": {"result": [
                {"id": 12, "name": "Luogu", "startTime": SECOND, "endTime": END}]}}},
            Platform.LEETCODE: {"contests": [{"title_slug": "weekly-contest-42", "title": "Weekly 42",
                                              "start_time": SECOND, "duration": 7200}]},
            Platform.LEETCODE_CN: {"contests": [{"title_slug": "weekly-contest-42", "title": "周赛 42",
                                                 "start_time": SECOND, "duration": 7200}]},
        }
        for platform, sample in samples.items():
            with self.subTest(platform=platform):
                rows = calendar_sources.read_calendar(platform, Mock(return_value=sample), START)
                self.assertEqual(len(rows), 1)
                self.assertEqual((rows[0]["start"], rows[0]["end"]), (SECOND, END))
        self.assertIn("/acm/contest/12", calendar_sources.read_calendar(
            Platform.NOWCODER, Mock(return_value=samples[Platform.NOWCODER]), START)[0]["url"])

    def test_leetcode_ranking_checks_region_and_continues_after_rank_hints(self):
        account = PlatformAccount(handle="same", platform=Platform.LEETCODE_CN)
        row = ContestParticipation(account=account, key="weekly-contest-42",
                                   hints={"rank": 100, "question_ids": {"10": "task"}})
        us = {"total_rank": [{"user_slug": "same", "data_region": "US"}],
              "submissions": [{"10": {"date": SECOND, "status": 10}}]}
        cn = {**us, "total_rank": [{"user_slug": "same", "data_region": "CN"}]}
        request = Mock(side_effect=[us, us, us, cn])
        cursor = {}
        for _ in range(3):
            self.assertEqual(contest_progress.leetcode_page(account, row, request, cursor)[0:3], ([], False, False))
        acs, attended, done, _ = contest_progress.leetcode_page(account, row, request, cursor)
        self.assertEqual((acs, attended, done), ([("task", SECOND)], True, True))
        self.assertEqual([parse_qs(urlsplit(call.args[0]).query)["pagination"][0] for call in request.call_args_list],
                         ["4", "3", "5", "1"])


class ContestCenterTests(ContestCase):
    def test_center_has_two_pages_and_legacy_contest_routes_are_gone(self):
        for url in (self.index, self.tracker):
            with self.subTest(url=url):
                page = self.client.get(url)
                self.assertContains(page, ">赛事日程</span></a>", count=1)
                self.assertContains(page, ">补题 Tracker</span></a>", count=1)
                self.assertNotContains(page, "比赛题单")
        for path in ("/contests/", "/contests/1/", "/contests/refresh/", "/contests/1/save/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
                self.assertEqual(self.client.post(path).status_code, 404)
        self.assertFalse(CatalogJob.objects.exists())

    def test_legacy_tab_tracker_redirects_to_tracker_page(self):
        self.assertRedirects(self.client.get(self.index, {"tab": "tracker", "kind": "atcoder"}),
                             f"{self.tracker}?kind=atcoder", fetch_redirect_response=False)

    def test_calendar_background_status_is_collapsed_by_default(self):
        platform = Platform.CODEFORCES
        self.assertTrue(contest_center.queue_source(contest_center.CALENDAR, platform))
        page = self.client.get(self.index)
        self.assertTrue(page.context["active"])
        self.assertContains(page, '<details class="center-status">', count=1)
        self.assertNotContains(page, '<details class="center-status" open>')

        self.run_next([SyncError("暂时不可读取")])
        page = self.client.get(self.index)
        self.assertTrue(page.context["has_errors"])
        self.assertContains(page, '<details class="center-status">', count=1)
        self.assertNotContains(page, '<details class="center-status" open>')

    def test_calendar_remains_read_only_and_retains_snapshot_on_failure(self):
        at = timezone.now()
        base = int(at.timestamp())
        platform = Platform.CODEFORCES
        soon = calendar_sources.event(platform, 1, "同时开赛甲", base + 3600, duration=3600)
        second = calendar_sources.event(platform, 2, "同时开赛乙", base + 3600, duration=2400)
        overlap = calendar_sources.event(platform, 3, "重叠开赛", base + 4200, duration=1920)
        running = calendar_sources.event(platform, 4, "Now", base - 3600, duration=7200)
        past = calendar_sources.event(platform, 5, "Old", base - 8 * 86400, duration=3600)
        row = ContestCenterSource.objects.create(kind=contest_center.CALENDAR, platform=platform,
                                                 items=[soon, second, overlap, running, past], updated_at=at)
        with patch("training.views.contest_center.timezone.now", return_value=at):
            page = self.client.get(self.index)
            self.assertContains(page, "同时开赛甲")
            self.assertContains(page, "同时开赛乙")
            if page.context["next_event"]["start_local"].date() == page.context["page_obj"][2]["start_local"].date():
                self.assertContains(page, 'class="center-time-group"', count=1)
                self.assertContains(page, 'class="center-lane"', count=2)
                self.assertContains(page, '开始 · 2 场', count=1)
            self.assertEqual((page.context["week_count"], page.context["running_count"]), (3, 1))
            self.assertNotContains(self.client.get(self.index, {"phase": "finished"}), "Old")
            self.assertEqual(self.client.get(self.status).status_code, 200)
        self.assertFalse(CatalogJob.objects.exists())
        self.assertTrue(contest_center.queue_source(contest_center.CALENDAR, platform))
        self.assertFalse(contest_center.queue_source(contest_center.CALENDAR, platform))
        self.run_next([SyncError("暂时不可读取")])
        row.refresh_from_db()
        self.assertEqual(row.items, [soon, second, overlap, running, past])
        self.assertEqual(row.updated_at, at)
        self.assertEqual(row.error, "暂时不可读取")

    def test_state_tabs_order_by_end_and_actions_keep_calendar_filters(self):
        at = timezone.now()
        now = int(at.timestamp())
        rows = [calendar_sources.event(Platform.ATCODER, key, key, now + start, duration=length)
                for key, start, length in [("long", -500, 1000), ("short", -100, 200),
                                           ("recent", -700, 680), ("older", -300, 150)]]
        ContestCenterSource.objects.create(kind=contest_center.CALENDAR, platform=Platform.ATCODER, items=rows)
        for phase, expected in [("running", ["short", "long"]), ("finished", ["recent", "older"])]:
            page = self.client.get(self.index, {"phase": phase})
            self.assertEqual([item["title"] for item in page.context["page_obj"]], expected)
            self.assertNotContains(page, '>已参加</a>')
        params = "phase=finished&platform=atcoder&q=recent&page=1"
        response = self.client.post(f"{self.action}?{params}", {"action": "calendar"})
        self.assertEqual(parse_qs(urlsplit(response.url).query), parse_qs(params))

    def test_timeline_shows_cross_day_end(self):
        closest = datetime(2025, 1, 31, 10, tzinfo=UTC)
        row = calendar_sources.event(Platform.CODEFORCES, 71, "跨日比赛", SECOND, duration=7200)
        ContestCenterSource.objects.create(kind=contest_center.CALENDAR, platform=Platform.CODEFORCES, items=[row])
        with patch("training.views.contest_center.timezone.now", return_value=closest):
            content = self.client.get(self.index)
        self.assertContains(content, "23:30")
        self.assertContains(content, "02-02 01:30")

    def test_link_requires_post_login_csrf_platform_and_matching_region(self):
        self.account(Platform.LEETCODE)
        self.account(Platform.LEETCODE_CN, owner=self.other)
        public = Client()
        self.assertRedirects(public.get(self.index), f"{reverse('login')}?next={self.index}", fetch_redirect_response=False)
        self.assertEqual(self.client.get(self.action).status_code, 405)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.owner)
        self.assertEqual(protected.post(self.action, {"action": "progress"}).status_code, 403)
        self.client.post(self.action, {"action": "verify", "url": "https://leetcode.cn/contest/weekly-contest-42/"})
        self.client.post(self.action, {"action": "verify", "url": "https://leetcode.com.bad.test/contest/weekly-contest-42"})
        self.assertFalse(CatalogJob.objects.exists())
        self.client.post(self.action, {"action": "verify", "url": "https://leetcode.com/contest/weekly-contest-42/"})
        job = CatalogJob.objects.get()
        self.assertEqual((job.owner_id, job.platform, job.key), (self.owner.pk, Platform.LEETCODE, "weekly-contest-42"))

    def test_codeforces_manual_link_separates_date_and_identity_evidence(self):
        account = self.account(Platform.CODEFORCES)
        self.client.post(self.action, {"action": "verify", "url": "https://codeforces.com/contest/12"})
        cf_items = {"result": [{"id": 12, "name": "Past Round", "startTimeSeconds": SECOND, "durationSeconds": 7200}]}
        roster = {"result": {"contest": {"id": 12}, "problems": [{"index": "A", "name": "Start"},
                                                               {"index": "B", "name": "End"},
                                                               {"index": "C", "name": "Missing"},
                                                               {"index": "D", "name": "Foreign"}]}}
        self.run_next([cf_items])
        self.run_next([roster])

        def submission(index, when, handle="solver", role="CONTESTANT", contest=12):
            return {"id": ord(index), "contestId": contest, "problem": {"contestId": contest, "index": index},
                    "creationTimeSeconds": when, "verdict": "OK",
                    "author": {"participantType": role, "members": [{"handle": handle}]}}
        self.run_next([{"status": "OK", "result": [
            submission("A", SECOND), submission("B", END), submission("C", None),
            submission("D", SECOND + 4, "other"), submission("D", SECOND + 5, role="VIRTUAL"),
            submission("D", SECOND + 6, contest=13),
        ]}])
        self.run_next([])
        participation = ContestParticipation.objects.get(account=account)
        self.assertEqual(participation.evidence, {"12:A": {"during": SECOND}, "12:B": {"after": END},
                                                  "12:C": {"unknown": True}})
        page = self.client.get(self.index, {"phase": "attended"})
        self.assertContains(page, "Past Round")
        self.assertContains(page, "赛内 AC 23:30")
        self.assertContains(page, "赛后 AC")
        self.assertContains(page, "赛内待核验")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.index, {"phase": "attended"}), "Past Round")
        self.assertNotContains(self.client.get(self.status), "solver")

    def test_retry_preserves_progress_cursor_and_stale_token_does_not_publish(self):
        account = self.account(Platform.CODEFORCES)
        contest_center.queue_progress(account, "12")
        self.run_next([{"result": [{"id": 12, "name": "Round C", "startTimeSeconds": SECOND, "durationSeconds": 7200}]}])
        job = CatalogJob.objects.get()
        self.assertEqual(job.state["roster_pending"], "12")
        claimed = catalog.claim_next()
        CatalogJob.objects.filter(pk=job.pk).update(attempt_id=uuid4())
        write = Mock()
        contest_center.finish_step(claimed, write, {"bad": True}, True)
        write.assert_not_called()
        CatalogJob.objects.filter(pk=job.pk).update(status=SyncJob.Status.QUEUED)
        self.run_next([SyncError("远端暂时失败", retryable=True)])
        job.refresh_from_db()
        self.assertEqual(job.state["roster_pending"], "12")
        self.assertGreater(job.next_attempt_at, timezone.now() + timedelta(minutes=4))
        self.assertIsNone(catalog.claim_next())
        CatalogJob.objects.filter(pk=job.pk).update(next_attempt_at=timezone.now())
        self.run_next([{"result": {"contest": {"id": 12}, "problems": [{"index": "A", "name": "Test"}]}}])
        job.refresh_from_db()
        self.assertEqual(job.state["hydrating"], "12")

    @patch("training.contests.contest_progress.HISTORY_COUNT", 2)
    def test_full_history_discovers_unrated_round_and_resumes_submission_page(self):
        account = self.account(Platform.CODEFORCES)
        contest_center.queue_progress(account)
        self.assertFalse(contest_center.queue_progress(account))
        headers = {"result": [{"id": 12, "name": "Unrated", "startTimeSeconds": SECOND,
                               "durationSeconds": 7200}]}
        response = lambda rows: {"status": "OK", "result": rows}
        self.run_next([headers, response([])])
        current = CatalogJob.objects.get()
        self.assertIsNone(current.state["since"])
        solved = {"id": 4, "contestId": 12, "creationTimeSeconds": SECOND + 1,
                  "verdict": "OK", "problem": {"index": "A"},
                  "author": {"participantType": "CONTESTANT", "members": [{"handle": "solver"}]}}
        self.run_next([response([solved, {**solved, "id": 3, "contestId": 77}])])
        current.refresh_from_db()
        self.assertEqual(current.state["history"]["position"], 3)
        self.run_next([])
        self.run_next([{"result": {"contest": {"id": 12}, "problems": [{"index": "A", "name": "First"}]}}])
        self.run_next([response([solved])])
        self.assertTrue(account.participations.get(key="12").attended)
        _, request = self.run_next([response([])])
        self.assertEqual(parse_qs(urlsplit(request.call_args.args[1]).query)["from"], ["3"])
        self.run_next([])
        current.refresh_from_db()
        self.assertEqual(current.status, SyncJob.Status.SUCCESS)
        self.assertEqual(current.fetched, 1)

    def test_auto_slots_use_shanghai_time_and_skip_qoj(self):
        account = self.account(Platform.ATCODER)
        self.account(Platform.QOJ)
        before = datetime(2025, 2, 1, 19, 59, tzinfo=UTC)
        contest_center.schedule_due(before)
        self.assertFalse(CatalogJob.objects.filter(kind=contest_center.PROGRESS).exists())
        at = before + timedelta(minutes=2)
        contest_center.schedule_due(at)
        contest_center.schedule_due(at)
        auto = CatalogJob.objects.get(kind=contest_center.PROGRESS)
        self.assertEqual((auto.account_id, str(auto.scheduled_for)), (account.pk, "2025-02-02"))
        self.assertEqual(ContestCenterSource.objects.count(), 13)
        six = before + timedelta(hours=2, minutes=2)
        contest_center.schedule_due(six)
        self.assertEqual(ContestCenterSource.objects.get(kind=contest_center.CALENDAR,
                         platform=Platform.CODEFORCES).scheduled_at, six - timedelta(minutes=1))
