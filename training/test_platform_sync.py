import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connections
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import catalog
from .tests import archive_synced_entry
from .archive import build_entry, get_account
from .credentials import encrypt_session, load_codeforces_credentials, load_session
from .models import (
    AccountRating, AdminMemberLink, CatalogJob, CatalogProblem, Contest, ContestParticipation, ContestProblem,
    Platform, PlatformAccount, Record, SyncJob,
)
from .sync import RATING_READERS, claim_next, enqueue, run_job
from .sync_adapters.codeforces import CodeforcesClient, sign_codeforces
from .sync_adapters.common import SyncError
from .sync_adapters.transport import LEETCODE, LEETCODE_GLOBAL, QOJ, QojContestLoginRequired, WebSyncClient

KEY = Fernet.generate_key().decode()
STAMP = 1767225600
UUID = "abc123abc123abc123abc123abc123ab"


def atcoder_row(submission_id, seconds=0, verdict="AC"):
    return {
        "id": submission_id, "epoch_second": STAMP + seconds, "result": verdict,
        "problem_id": "abc001_1", "contest_id": "abc001",
    }


def luogu_row(submission_id, status=12, uid=72):
    return {"id": submission_id, "status": status, "submitTime": STAMP, "user": {"uid": uid},
            "problem": {"pid": "P1001", "title": "示例题"}}


def luogu_list(*rows):
    return {"code": 200, "data": {"records": {"result": list(rows)}}}


def luogu_public(*passed, uid=72):
    return json.dumps(luogu_public_payload(*passed, uid=uid))


def luogu_public_payload(*passed, uid=72):
    return {"status": 200, "data": {"user": {"uid": uid}, "passed": list(passed)}}


def leetcode_list(*ids, more=False):
    return {"data": {"submissionList": {"hasNext": more, "submissions": [
        {"id": str(value), "title": "示例题", "statusDisplay": "Accepted", "timestamp": str(STAMP),
         "url": f"/problems/two-sum/submissions/{value}/"} for value in ids
    ]}}}


def qoj_row(problem=42, user="alice", result="AC ✓", submission_id="1001", stamp="2026-01-01 08:00:00"):
    link = f'<a href="/submission/{submission_id}">#{submission_id}</a>' if submission_id else ""
    return (
        f'<tr><td>{link}</td><td><a href="/contest/9/problem/{problem}">示例题</a></td>'
        f'<td><span class="uoj-username" data-nickname="{user}">{user}</span><sup>#</sup></td>'
        f'<td>{result}</td><td>{stamp}</td></tr>'
    )


def qoj_table(*rows, next_page=False):
    header = "<tr><th>ID</th><th>题目</th><th>提交者</th><th>得分</th><th>提交时间</th></tr>"
    pagination = '<a href="/submissions?page=2">下一页</a>' if next_page else ""
    return f'<table><tr><td>无关表格</td></tr></table><table>{header}{"".join(rows)}</table>{pagination}'


def practice_page(*ids):
    rows = "".join(
        f'<tr><td>{value}</td><td><a href="/acm/problem/52">示例题</a></td><td>答案正确</td>'
        "<td></td><td></td><td></td><td></td><td></td><td>2026-01-01 08:00:00</td></tr>"
        for value in ids
    )
    return f"<table><tr><th>运行ID</th><th>提交时间</th></tr>{rows}</table>"


def nowcoder_reply(**data):
    return {"code": 0, "data": data}


@override_settings(SOLVETRAIL_CREDENTIAL_KEY=KEY)
class PlatformSyncTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="test-owner")
        self.client.force_login(self.owner)

    def run_sync(self, account, *responses):
        job, _ = enqueue(account)
        client = Mock()
        client.request.side_effect = responses[0] if len(responses) == 1 and callable(responses[0]) else responses
        claimed = claim_next()
        self.assertEqual(claimed.pk, job.pk)
        run_job(claimed, client)
        job.refresh_from_db()
        return job, client

    def test_rating_failure_preserves_last_success_and_archives(self):
        account, _ = get_account(self.owner, Platform.ATCODER, "alice")
        archive_client, profile_client = Mock(), Mock()
        profile_client.request.side_effect = [
            [{"IsRated": True, "NewRating": 900, "EndTime": "2026-01-01T20:00:00+09:00", "ContestName": "ABC"}],
            SyncError("资料连接超时"),
        ]
        for submission_id in (41, 42):
            archive_client.request.return_value = [atcoder_row(submission_id, seconds=submission_id)]
            enqueue(account, full=True)
            run_job(claim_next(), archive_client, profile_client=profile_client)
            account.refresh_from_db()
            if submission_id == 41:
                updated_at = account.rating.updated_at
        self.assertEqual(account.rating.updated_at, updated_at)
        self.assertEqual(account.rating.profile["rating"], 900)
        self.assertEqual(account.rating.profile["history"][0]["name"], "ABC")
        self.assertEqual(account.jobs.first().status, "success")
        self.assertEqual(Record.objects.filter(account=account).count(), 2)
        html = self.client.get(reverse("sync-status", args=[account.pk]), {"stats": "1"}).json()["stats_html"]
        self.assertIn("比赛资料更新失败 · 资料连接超时", html)
        self.assertIn("<dd>1</dd>", html)

    def test_dashboard_rating_history_membership_and_legacy_accounts(self):
        account, _ = get_account(self.owner, Platform.CODEFORCES, "chart")
        legacy, _ = get_account(self.owner, Platform.CODEFORCES, "old")
        history = [{"name": f"Round {i}", "rating": 1400 + i, "time": STAMP + i, "key": str(i)}
                   for i in range(25, 0, -1)]
        history[0]["key"] = ""
        AccountRating.objects.create(account=account, profile={"history": history}, updated_at=timezone.now())
        AccountRating.objects.create(account=legacy, profile={"history": [{"name": "B", "rating": 1}]},
                                     updated_at=timezone.now())
        start = datetime.fromtimestamp(STAMP, UTC)
        for key, title, seconds, attended in [
            ("1", "Other title", 0, True), ("25", "Round 25", 25, True),
            ("26", "Other round", 26, True), ("27", "Only registered", 27, False),
        ]:
            ContestParticipation.objects.create(account=account, key=key, title=title, attended=attended,
                                               starts_at=start + timedelta(seconds=seconds), ends_at=start + timedelta(hours=1))
        admin = get_user_model().objects.create_superuser("chart-admin")
        get_account(admin, Platform.CODEFORCES, "private-admin")
        AdminMemberLink.objects.create(administrator=admin, member=self.owner)
        self.client.force_login(admin)
        page = self.client.get(reverse("dashboard"))
        chart, old = page.context["rating_series"]
        self.assertEqual([row["name"] for row in chart["rated"]],
                         ["Other title"] + [f"Round {i}" for i in range(2, 26)])
        self.assertTrue(all(row["url"] == f"https://codeforces.com/contest/{row['key']}"
                            for row in chart["rated"][:-1]))
        self.assertNotIn("url", chart["rated"][-1])
        self.assertEqual(chart["other"], [{"name": "Other round", "time": STAMP + 26, "status": "暂无评分",
                                          "url": "https://codeforces.com/contest/26"}])
        self.assertFalse(old["ready"])
        self.assertNotContains(page, "private-admin")
        cards = self.client.get(reverse("accounts"))
        self.assertContains(cards, "Round 6</span>")
        self.assertNotContains(cards, "Round 5</span>")

    def test_dashboard_rating_uses_tracker_title_and_link(self):
        account, _ = get_account(self.owner, Platform.ATCODER, "chart-atcoder")
        history = [
            {"name": "ABC124", "rating": 1050, "time": STAMP + 1, "key": "abc124"},
            {"name": "ABC123", "rating": 1000, "time": STAMP, "key": "abc123"},
        ]
        AccountRating.objects.create(account=account, profile={
            "history": history,
            "other": [{"name": "ABC125", "time": STAMP + 2, "key": "abc125", "status": "未计分"}],
        }, updated_at=timezone.now())
        for key, title in [
            ("abc123", "AtCoder Beginner Contest 123"),
            ("abc125", "AtCoder Beginner Contest 125"),
        ]:
            Contest.objects.create(
                platform=Platform.ATCODER, key=key, title=title,
                url=f"https://atcoder.jp/contests/{key}", tracker_category="ABC",
            )
        original = json.loads(json.dumps(account.rating.profile))
        chart = self.client.get(reverse("dashboard")).context["rating_series"][0]
        self.assertEqual(chart["rated"][0]["name"], "AtCoder Beginner Contest 123")
        self.assertEqual(chart["rated"][0]["url"], "https://atcoder.jp/contests/abc123")
        self.assertEqual(chart["rated"][1]["name"], "ABC124")
        self.assertEqual(chart["rated"][1]["url"], "https://atcoder.jp/contests/abc124")
        self.assertEqual(chart["other"][0]["name"], "AtCoder Beginner Contest 125")
        self.assertEqual(chart["other"][0]["url"], "https://atcoder.jp/contests/abc125")
        self.assertEqual(account.rating.profile, original)

    def test_dashboard_rating_falls_back_and_skips_missing_keys(self):
        account, _ = get_account(self.owner, Platform.CODEFORCES, "chart-fallback")
        AccountRating.objects.create(account=account, profile={"history": [
            {"name": "CF 100", "rating": 1500, "time": STAMP + 1, "key": "100"},
            {"name": "CF 99", "rating": 1490, "time": STAMP, "key": ""},
        ]}, updated_at=timezone.now())
        start = datetime.fromtimestamp(STAMP, UTC)
        ContestParticipation.objects.create(
            account=account, key="100", title="Codeforces Round 100 (Div. 2)", attended=True,
            starts_at=start, ends_at=start + timedelta(hours=1),
        )
        chart = self.client.get(reverse("dashboard")).context["rating_series"][0]
        rated = {row["name"]: row for row in chart["rated"]}
        self.assertEqual(rated["Codeforces Round 100 (Div. 2)"]["url"],
                         "https://codeforces.com/contest/100")
        self.assertNotIn("url", rated["CF 99"])
        self.assertEqual(chart["other"], [])

    def test_platform_groups_scope_counts_and_validation(self):
        other = get_user_model().objects.create_user(username="other")
        for owner, handle, key, verdict in [
            (self.owner, "alice", "42:A", "AC"), (self.owner, "bob", "42:A", "AC"),
            (self.owner, "alice", "42:B", "WA"), (other, "private-handle", "42:B", "AC"),
        ]:
            archive_synced_entry(owner, build_entry(platform="codeforces", handle=handle, key=key, verdict=verdict))
        page = self.client.get(reverse("accounts"))
        groups = list(page.context["groups"])
        self.assertEqual([g["platform"] for g in groups], Platform.values)
        self.assertEqual([a["solved"] for a in groups[0]["accounts"]], [1, 1])
        self.assertContains(page, "2 个账号")
        self.assertNotContains(page, "None")
        self.assertNotContains(page, "private-handle")
        self.assertEqual(self.client.get(reverse("dashboard")).context["total"], 1)
        invalid = self.client.post(reverse("accounts"), {"platform": "luogu", "handle": "bad"})
        forms = {g["platform"]: g["form"] for g in invalid.context["groups"] if g["form"]}
        self.assertEqual(list(forms), ["luogu"])
        self.assertEqual(forms["luogu"]["handle"].value(), "bad")
        self.assertContains(invalid, "请输入平台的数字 UID")

    def test_add_account_with_credentials_and_duplicate(self):
        url = reverse("accounts")
        data = {"platform": "codeforces", "handle": "Alice", "api_key": "fixture-key", "api_secret": "fixture-secret"}
        page = self.client.post(url, data, follow=True)
        account = PlatformAccount.objects.get(owner=self.owner, platform="codeforces")
        self.assertContains(page, "已保存 API 凭据")
        self.assertNotContains(page, data["api_secret"])
        self.assertEqual(load_codeforces_credentials(account)["api_key"], data["api_key"])
        original = account.encrypted_api_credentials
        duplicate = self.client.post(url, {**data, "handle": "alice", "api_secret": "replacement"}, follow=True)
        self.assertContains(duplicate, "请点击「修改」")
        account.refresh_from_db()
        self.assertEqual(account.encrypted_api_credentials, original)

        page = self.client.post(url, {"platform": "luogu", "handle": "72", "_uid": "72",
                                      "__client_id": "fixture-cookie"}, follow=True)
        account = PlatformAccount.objects.get(owner=self.owner, platform="luogu")
        self.assertEqual(load_session(account).value("__client_id"), "fixture-cookie")
        self.assertContains(page, "已保存登录会话")
        self.assertNotContains(page, "fixture-cookie")

    def test_binding_queues_only_new_account_and_worker_archives(self):
        other, _ = get_account(self.owner, Platform.ATCODER, "bob")
        data = {"platform": "atcoder", "handle": "alice"}
        url = reverse("accounts")
        self.assertContains(self.client.post(url, data, follow=True), "已排队完整重扫")
        self.client.post(url, data)
        account = PlatformAccount.objects.get(owner=self.owner, handle="alice")
        job = account.jobs.get()
        self.assertTrue(job.full)
        self.assertFalse(other.jobs.exists())
        client = Mock()
        client.request.return_value = [atcoder_row(41)]
        run_job(claim_next(), client)
        job.refresh_from_db()
        self.assertEqual(job.status, SyncJob.Status.SUCCESS)
        self.assertEqual(Record.objects.get(account=account).verdict, "AC")
        self.assertContains(self.client.get(url), "已完成")
        self.client.post(url, data)
        self.assertEqual(account.jobs.count(), 1)

    def test_binding_session_modes(self):
        url = reverse("accounts")
        for platform, fields, full in [
            ("leetcode", {}, False),
            ("leetcode", {"LEETCODE_SESSION": "fixture", "csrftoken": "fixture"}, True),
            ("qoj", {"__Host-UOJSESSID": "fixture"}, True),
        ]:
            with self.subTest(platform=platform, full=full):
                handle = "alice" if full else "bob"
                page = self.client.post(url, {"platform": platform, "handle": handle, **fields}, follow=True)
                account = PlatformAccount.objects.get(owner=self.owner, platform=platform, handle=handle)
                self.assertEqual(account.jobs.get().full, full)
                self.assertContains(page, "已排队完整重扫" if full else "已排队同步最近最多 20 条公开 AC")

    def test_delete_account_removes_its_history_and_recounts_shared_ac(self):
        other = get_user_model().objects.create_user(username="other-owner")
        now = timezone.now()
        for owner, handle, key, verdict in [
            (self.owner, "alice", "42:A", "AC"), (self.owner, "alice", "42:B", "AC"),
            (self.owner, "alice", "42:C", "WA"), (self.owner, "bob", "42:A", "AC"),
            (other, "alice", "42:B", "AC"),
        ]:
            archive_synced_entry(owner, build_entry(platform="codeforces", handle=handle, key=key,
                                                    verdict=verdict, submitted_at=now.isoformat()))
        account = PlatformAccount.objects.get(owner=self.owner, handle="alice")
        public = Contest.objects.create(platform="codeforces", key="42", tracker_category="Div. 1")
        for index, record in enumerate(Record.objects.filter(account=account)):
            CatalogProblem.objects.create(source="cf", problem=record.problem)
            ContestProblem.objects.create(contest=public, position=index, label=record.problem.key, problem=record.problem)
        Contest.objects.create(platform="codeforces", key="43", account=account)
        AccountRating.objects.create(account=account)
        ContestParticipation.objects.create(account=account, key="42", starts_at=now, ends_at=now)
        SyncJob.objects.create(account=account, next_attempt_at=now + timedelta(minutes=5))
        CatalogJob.objects.create(account=account, platform=account.platform, kind="progress", scope="test")
        tracker = reverse("tracker")
        self.assertEqual(self.client.get(tracker, {"kind": "codeforces"}).context["total_solved"], 2)
        url = reverse("delete-account", args=[account.pk])
        self.assertRedirects(self.client.post(url, {"record_count": 3}), reverse("accounts"))
        self.assertFalse(PlatformAccount.objects.filter(pk=account.pk).exists())
        for model in (Record, Contest, AccountRating, ContestParticipation, SyncJob, CatalogJob):
            self.assertFalse(model.objects.filter(account=account).exists(), model.__name__)
        self.assertEqual(Record.objects.get(owner=self.owner).account.handle, "bob")
        self.assertEqual(Record.objects.get(owner=other).account.handle, "alice")
        self.assertEqual(CatalogProblem.objects.count(), 3)
        self.assertEqual(public.tasks.count(), 3)
        overview = self.client.get(reverse("dashboard")).context
        self.assertEqual((overview["total"], overview["record_total"]), (1, 1))
        self.assertEqual(overview["heatmap"]["selected"]["solved"], 1)
        self.assertEqual(self.client.get(tracker, {"kind": "codeforces"}).context["total_solved"], 1)

    def test_delete_empty_account_requires_owner_csrf_and_current_count(self):
        account, _ = get_account(self.owner, "codeforces", "alice")
        url = reverse("delete-account", args=[account.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(Client().post(url).status_code, 302)
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.owner)
        self.assertEqual(secure.post(url, {"record_count": 0}).status_code, 403)
        for data in ({}, {"record_count": 1}):
            self.assertContains(self.client.post(url, data, follow=True), "核对最新的提交条数")
        self.client.force_login(get_user_model().objects.create_user(username="other-owner"))
        self.assertEqual(self.client.post(url, {"record_count": 0}).status_code, 404)
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.post(url, {"record_count": 0}), reverse("accounts"))
        self.assertEqual(self.client.post(url, {"record_count": 0}).status_code, 404)

    def test_delete_blocked_by_running_sync_or_catalog_job(self):
        record, _ = archive_synced_entry(self.owner, build_entry(platform="qoj", key="42", handle="alice"))
        account = record.account
        url = reverse("delete-account", args=[account.pk])
        sync = SyncJob.objects.create(account=account, status="running", heartbeat_at=timezone.now())
        catalog = CatalogJob.objects.create(account=account, platform="qoj", kind="tracker", scope="private")
        for job in (sync, catalog):
            job.status = "running"
            job.save(update_fields=["status"])
            self.assertContains(self.client.post(url, {"record_count": 1}, follow=True), "任务正在执行")
            self.assertTrue(Record.objects.filter(pk=record.pk).exists())
            job.status = "success"
            job.save(update_fields=["status"])
        self.assertRedirects(self.client.post(url, {"record_count": 1}), reverse("accounts"))

    def test_add_invalid_credentials_reopens_form_without_storing_account(self):
        url = reverse("accounts")
        for platform, handle, fields, message in (
            ("codeforces", "alice", {"api_secret": "sensitive-fixture"}, "请成对填写"),
            ("luogu", "72", {"_uid": "73", "__client_id": "sensitive-fixture"}, "UID 与绑定账号不一致"),
            ("leetcode", "alice", {"csrftoken": "sensitive-fixture"}, "Cookie 值无效"),
        ):
            with self.subTest(platform=platform):
                page = self.client.post(url, {"platform": platform, "handle": handle, **fields})
                self.assertContains(page, message)
                self.assertContains(page, f'data-platform="{platform}" open data-open')
                self.assertContains(page, f'value="{handle}"')
                self.assertNotContains(page, "sensitive-fixture")
                self.assertFalse(PlatformAccount.objects.exists())

    @override_settings(SOLVETRAIL_CREDENTIAL_KEY="")
    def test_add_without_encryption_key(self):
        url = reverse("accounts")
        data = {"platform": "qoj", "handle": "alice"}
        page = self.client.post(url, {**data, "__Host-UOJSESSID": "fixture-cookie"})
        self.assertContains(page, "尚未配置有效的会话加密密钥")
        self.assertNotContains(page, 'name="__Host-UOJSESSID"')
        self.assertNotContains(page, "fixture-cookie")
        self.assertFalse(PlatformAccount.objects.exists())
        self.assertRedirects(self.client.post(url, data), url)
        self.assertFalse(PlatformAccount.objects.get().encrypted_session)

    def test_qoj_session_full_score_and_resume(self):
        page = self.client.post(reverse("accounts"), {"platform": "qoj", "handle": "alice"}, follow=True)
        self.assertContains(page, "保存登录会话后将自动完整重扫")
        account = PlatformAccount.objects.get(owner=self.owner, platform=Platform.QOJ)
        status_url = reverse("sync-status", args=[account.pk])
        self.assertFalse(self.client.get(status_url).json()["available"])
        self.assertContains(self.client.get(reverse("accounts")), 'name="__Host-UOJSESSID"')
        self.client.post(reverse("start-sync", args=[account.pk]))
        self.assertFalse(account.jobs.exists())

        value = "qoj-fixture-session"
        self.client.post(reverse("account-session", args=[account.pk]), {
            "action": "save", "__Host-UOJSESSID": value,
        })
        account.refresh_from_db()
        self.assertTrue(account.jobs.get().full)
        self.client.post(reverse("account-session", args=[account.pk]), {
            "action": "save", "__Host-UOJSESSID": value,
        })
        self.assertEqual(account.jobs.count(), 1)
        self.assertNotIn(value, account.encrypted_session)
        self.assertTrue(self.client.get(status_url).json()["available"])
        self.assertNotContains(self.client.get(reverse("accounts")), value)

        first = qoj_table(
            qoj_row(result="100.0"), qoj_row(43, result="WA", submission_id="1002"),
            qoj_row(44, user="someone-else", submission_id="1003"), next_page=True,
        )
        job, client = self.run_sync(account, first, '<form><input name="password"></form>')
        self.assertEqual((job.status, job.imported, job.skipped), ("failed", 1, 1))
        self.assertIn("登录会话已失效", self.client.get(status_url).json()["error"])
        record = Record.objects.get(account=account)
        self.assertEqual((record.problem.key, record.problem.url, record.external_id),
                         ("42", f"{QOJ}/problem/42", "1001"))
        self.assertEqual(record.original_url, f"{QOJ}/contest/9/problem/42")
        self.assertEqual(record.submitted_at.timestamp(), STAMP)
        for index, call in enumerate(client.request.call_args_list, 1):
            parts = urlsplit(call.args[1])
            self.assertEqual(f"{parts.scheme}://{parts.netloc}{parts.path}", f"{QOJ}/submissions")
            self.assertEqual(parse_qs(parts.query), {
                "submitter": ["alice"], "min_score": ["100"], "max_score": ["100"], "page": [str(index)],
            })
            self.assertTrue(call.kwargs["text"])
            self.assertEqual(call.kwargs["session"].cookie, f"__Host-UOJSESSID={value}")

        # The compact QOJ table provides a verified account but may omit IDs and timestamps.
        second = ("<table><tr><td><a href='/problem/45'>示例题</a></td>"
                  "<td><a href='/user/profile/alice'>alice</a></td><td>Accepted</td></tr></table>")
        resumed, retry_client = self.run_sync(account, first, second)
        self.assertEqual((resumed.pk, resumed.status, resumed.imported), (job.pk, "success", 2))
        self.assertEqual(retry_client.request.call_count, 2)
        record_without_time = Record.objects.get(account=account, problem__key="45")
        self.assertEqual(record_without_time.external_id, "")
        self.assertIsNone(record_without_time.submitted_at)
        repeated, _ = self.run_sync(account, first, second)
        self.assertEqual((repeated.status, repeated.imported, Record.objects.count()), ("success", 0, 2))

    def test_qoj_rejects_unverified_pages_and_accepts_a_known_empty_table(self):
        account, _ = get_account(self.owner, Platform.QOJ, "alice")
        account.encrypted_session = encrypt_session(account, {"__Host-UOJSESSID": "fake-session"})
        account.save(update_fields=["encrypted_session"])
        for html, reason in (
            (qoj_table(qoj_row(user="someone-else")), "绑定账号不一致"),
            ("<title>Just a moment...</title>" + qoj_table(), "访问验证"),
            ("<table><tr><th>Unknown</th></tr></table>", "未识别到 QOJ 提交记录表"),
        ):
            with self.subTest(reason=reason):
                job, _ = self.run_sync(account, html)
                self.assertEqual(job.status, "failed")
                self.assertIn(reason, job.error)
        empty, _ = self.run_sync(account, qoj_table())
        self.assertEqual((empty.status, empty.fetched, Record.objects.count()), ("success", 0, 0))

    def test_leetcode_global_public_then_login_merges_provenance_and_keeps_regions_separate(self):
        account, _ = get_account(self.owner, Platform.LEETCODE, "alice")
        page = self.client.get(reverse("accounts"))
        self.assertContains(page, "可同步最近 20 条公开 AC")
        self.assertNotContains(page, "完整重扫")
        public_entry = {"titleSlug": "two-sum", "title": "Two Sum", "timestamp": str(STAMP)}
        public = {"data": {"recentAcSubmissionList": [public_entry]}}
        with self.settings(SOLVETRAIL_CREDENTIAL_KEY=""):
            public_job, client = self.run_sync(account, public)
        self.assertEqual((public_job.status, public_job.imported), ("success", 1))
        req = client.request.call_args
        self.assertEqual(req.args, (Platform.LEETCODE, f"{LEETCODE_GLOBAL}/graphql/"))
        self.assertIsNone(req.kwargs["session"])
        self.assertIn("recentAcSubmissionList", req.kwargs["data"]["query"])
        self.assertEqual(req.kwargs["data"]["variables"], {"username": "alice"})
        account.refresh_from_db()
        self.assertEqual(set(account.sync_watermarks), {"leetcode-public"})

        fields = {"LEETCODE_SESSION": "fake-global-session", "csrftoken": "fake-global-csrf"}
        session_url = reverse("account-session", args=[account.pk])
        self.client.post(session_url, {"action": "save", **fields})
        self.assertContains(self.client.get(reverse("accounts")), "完整重扫")
        identity = {"data": {"userStatus": {"isSignedIn": True, "username": "DisplayName", "userSlug": "Alice"}}}
        ac = {**public_entry, "statusDisplay": "Accepted"}
        wa = {**public_entry, "timestamp": str(STAMP - 1), "statusDisplay": "Wrong Answer"}
        first = {"data": {"submissionList": {"hasNext": True, "submissions": [ac]}}}
        second = {"data": {"submissionList": {"hasNext": False, "submissions": [wa]}}}
        private_job, client = self.run_sync(account, identity, first, second)
        self.assertEqual((private_job.status, private_job.fetched, private_job.imported), ("success", 2, 1))
        calls = client.request.call_args_list
        self.assertIn("userStatus", calls[0].kwargs["data"]["query"])
        self.assertEqual([call.kwargs["data"]["variables"] for call in calls[1:]],
                         [{"offset": 0, "limit": 20}, {"offset": 20, "limit": 20}])
        self.assertTrue(all(call.args[1] == f"{LEETCODE_GLOBAL}/graphql/" for call in calls))
        self.assertEqual(calls[0].kwargs["headers"]["x-csrftoken"], fields["csrftoken"])
        record = Record.objects.get(account=account, verdict="AC")
        self.assertEqual(record.sources, ["leetcode-public", "leetcode"])
        self.assertEqual(record.original_url, f"{LEETCODE_GLOBAL}/problems/two-sum/")
        self.assertEqual(Record.objects.get(account=account, verdict="WA").sources, ["leetcode"])
        account.refresh_from_db()
        self.assertEqual(set(account.sync_watermarks), {"leetcode-public", "leetcode"})

        cn, _ = get_account(self.owner, Platform.LEETCODE_CN, "alice")
        cn.encrypted_session = encrypt_session(cn, {"LEETCODE_SESSION": "fake-cn-session", "csrftoken": "fake-cn-csrf"})
        cn.save(update_fields=["encrypted_session"])
        cn_job, cn_client = self.run_sync(
            cn, {"data": {"userStatus": {"isSignedIn": True, "username": "alice"}}}, leetcode_list(42),
        )
        self.assertEqual(cn_job.status, "success")
        self.assertEqual(cn_client.request.call_args.args[1], f"{LEETCODE}/graphql")
        self.assertNotEqual(Record.objects.get(account=cn).problem_id, record.problem_id)
        self.assertNotIn(fields["LEETCODE_SESSION"], cn_client.request.call_args.kwargs["session"].cookie)

        self.client.post(session_url, {"action": "clear"})
        repeated, client = self.run_sync(account, public)
        self.assertEqual((repeated.status, repeated.imported, Record.objects.count()), ("success", 0, 3))
        self.assertIsNone(client.request.call_args.kwargs["session"])

    def test_leetcode_global_limits_public_window_and_does_not_scan_on_invalid_login(self):
        account, _ = get_account(self.owner, Platform.LEETCODE, "alice")
        job, _ = enqueue(account, full=True)
        self.assertFalse(job.full)
        rows = [{"titleSlug": "two-sum", "title": "Two Sum", "timestamp": str(STAMP + second)}
                for second in range(21)]
        public, _ = self.run_sync(account, {"data": {"recentAcSubmissionList": rows}})
        self.assertEqual((public.status, public.fetched, public.imported), ("success", 20, 20))

        account.encrypted_session = encrypt_session(
            account, {"LEETCODE_SESSION": "fake-global-session", "csrftoken": "fake-global-csrf"},
        )
        account.save(update_fields=["encrypted_session"])
        for identity, reason in (
            ({"isSignedIn": False}, "登录会话已失效"),
            ({"isSignedIn": True, "username": "other", "userSlug": "other"}, "绑定账号不一致"),
        ):
            with self.subTest(reason=reason):
                job, client = self.run_sync(account, {"data": {"userStatus": identity}})
                self.assertEqual(job.status, "failed")
                self.assertIn(reason, job.error)
                self.assertEqual(client.request.call_count, 1)
        self.assertEqual(Record.objects.filter(account=account).count(), 20)

    @patch("training.sync_adapters.atcoder.ATCODER_PAGE_SIZE", 3)
    def test_atcoder_pagination_retry_rejudge_and_distinct_problem(self):
        account, _ = get_account(self.owner, Platform.ATCODER, "alice")
        first = [atcoder_row(1, 0), atcoder_row(2, 1), atcoder_row(3, 2, "WA")]
        job, client = self.run_sync(account, first, SyncError("超时"))
        self.assertEqual((job.status, job.fetched, job.imported), ("failed", 3, 3))
        self.assertEqual(Record.objects.count(), 3)
        self.assertIn(f"from_second={STAMP + 2}", client.request.call_args.args[1])

        first[-1] = atcoder_row(3, 2)
        job, client = self.run_sync(account, [first[-1], atcoder_row(4, 3)])
        self.assertEqual((job.status, job.fetched, job.imported), ("success", 4, 4))
        self.assertIn(f"from_second={STAMP + 2}", client.request.call_args.args[1])
        self.assertEqual(Record.objects.get(external_id="3").verdict, "AC")
        other, _ = get_account(self.owner, Platform.ATCODER, "bob")
        self.run_sync(other, [atcoder_row(5, 4)])
        dashboard = self.client.get(reverse("dashboard"))
        self.assertEqual(dashboard.context["total"], 1)
        self.assertEqual(dashboard.context["record_total"], 5)
        self.assertEqual(Record.objects.get(external_id="5").source_labels, ["AtCoder 同步"])

    @patch("training.sync_adapters.nowcoder.NOWCODER_PAGE_SIZE", 2)
    def test_nowcoder_continues_after_one_source_fails_and_merges_verified_alias(self):
        account, _ = get_account(self.owner, Platform.NOWCODER, "72")
        old_link = "https://ac.nowcoder.com/acm/contest/900/A"
        old_record, _ = archive_synced_entry(self.owner, build_entry(url=old_link, handle="72", external_id="11"))
        old_problem_id = old_record.problem_id

        def response(platform, url, **kwargs):
            parts = urlsplit(url)
            page = parse_qs(parts.query).get("page", ["1"])[0]
            if parts.path.endswith("practice-coding"):
                return practice_page(11, 12) if page == "1" else practice_page()
            if parts.path.endswith("submission-history"):
                raise SyncError("请求过于频繁")
            if parts.path.endswith("contest-joined-history"):
                return nowcoder_reply(dataList=[{"contestId": 900}], pageInfo={"pageCount": 1})
            return nowcoder_reply(data=[{
                "userId": 72, "submissionId": 11, "problemId": 52, "index": "A",
                "statusMessage": "答案正确", "submitTime": STAMP * 1000,
            }], basicInfo={"pageCount": 1})

        job, client = self.run_sync(account, response)
        self.assertEqual(job.status, "failed")
        self.assertIn("在线编程", job.error)
        old_record.refresh_from_db()
        self.assertEqual(old_record.problem.key, "52")
        self.assertEqual(old_record.sources, ["nowcoder"])
        self.assertEqual(old_record.original_url, old_link)
        self.assertRedirects(self.client.get(reverse("problem", args=[old_problem_id])),
                             reverse("problem", args=[old_record.problem_id]))
        self.assertEqual(Record.objects.count(), 2)
        self.assertEqual(client.request.call_count, 5)

    def test_nowcoder_community_uses_uuid_and_distinct_submission_identity(self):
        account, _ = get_account(self.owner, Platform.NOWCODER, "72")
        job, _ = self.run_sync(
            account, practice_page(11),
            nowcoder_reply(records=[{
                "problem": {"questionUuid": UUID, "title": "在线题"},
                "submission": {"id": 11, "createdDate": STAMP * 1000},
                "status": {"desc": "答案错误"},
            }]),
            nowcoder_reply(dataList=[], pageInfo={"pageCount": 0}),
        )
        self.assertEqual((job.status, job.imported), ("success", 2))
        record = Record.objects.get(external_id="community:11")
        self.assertEqual((record.problem.key, record.verdict), (UUID, "WA"))

    def test_luogu_session_endpoint_requires_owner_and_csrf_and_never_echoes_cookie(self):
        account, _ = get_account(self.owner, Platform.LUOGU, "72")
        path = reverse("account-session", args=[account.pk])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        secret = "sample-fake-luogu-cookie"
        values = {"action": "save", "_uid": "72", "__client_id": secret}
        self.assertEqual(client.post(path, values).status_code, 403)
        client.get(reverse("accounts"))
        values["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        wrong = client.post(path, {**values, "_uid": "73"}, follow=True)
        self.assertContains(wrong, "UID 与绑定账号不一致")
        self.assertFalse(SyncJob.objects.exists())
        response = client.post(path, values, follow=True)
        self.assertContains(response, "已保存登录会话")
        self.assertContains(response, 'class="sync-session-actions"')
        self.assertNotContains(response, secret)
        account.refresh_from_db()
        self.assertNotIn(secret, account.encrypted_session)
        self.assertIn(secret, load_session(account).cookie)
        self.assertNotIn(secret, client.get(reverse("sync-status", args=[account.pk])).content.decode())

        other = Client()
        other.force_login(get_user_model().objects.create_user(username="other"))
        self.assertEqual(other.post(path, {"action": "clear"}).status_code, 404)
        self.assertEqual(other.get(reverse("sync-status", args=[account.pk])).status_code, 404)
        client.post(path, {**values, "action": "clear"})
        account.refresh_from_db()
        self.assertEqual(account.encrypted_session, "")

    def test_luogu_pagination_pending_and_schema_change(self):
        account, _ = get_account(self.owner, Platform.LUOGU, "72")
        account.encrypted_session = encrypt_session(account, {"_uid": "72", "__client_id": "sample-fake"})
        account.save()
        job, client = self.run_sync(
            account, luogu_public(), luogu_list(luogu_row(1), luogu_row(2, status=1)),
            luogu_list(luogu_row(3, status=6)), luogu_list(),
        )
        self.assertEqual((job.status, job.fetched, job.imported, job.skipped), ("success", 3, 2, 1))
        self.assertIn("user=72&page=2", client.request.call_args_list[2].args[1])
        self.assertEqual(Record.objects.get(external_id="3").verdict, "WA")
        failed, _ = self.run_sync(account, luogu_public(), {"code": 200, "data": {}})
        self.assertEqual(failed.status, "failed")
        self.assertIn("格式", failed.error)
        self.assertEqual(Record.objects.count(), 2)

    def test_luogu_submission_resume_replays_boundary_and_skips_public_feed(self):
        account, _ = get_account(self.owner, Platform.LUOGU, "72")
        account.encrypted_session = encrypt_session(account, {"_uid": "72", "__client_id": "fake-cookie"})
        account.save(update_fields=["encrypted_session"])
        job, _ = self.run_sync(account, luogu_public("P1001"), luogu_list(luogu_row(11)), SyncError("故障"))
        self.assertEqual((job.status, job.imported), ("failed", 2))
        first = luogu_list(luogu_row(11), luogu_row(12))
        result, client = self.run_sync(account, first, luogu_list(luogu_row(13)), luogu_list())
        self.assertEqual((result.status, result.imported), ("success", 4))
        self.assertEqual([parse_qs(urlsplit(call.args[1]).query)["page"][0]
                          for call in client.request.call_args_list], ["1", "2", "3"])
        self.assertEqual(Record.objects.count(), 4)

    def test_leetcode_validates_account_before_loading_paginated_submissions(self):
        account, _ = get_account(self.owner, Platform.LEETCODE_CN, "alice")
        account.encrypted_session = encrypt_session(account, {
            "LEETCODE_SESSION": "sample-fake-session", "csrftoken": "sample-fake-csrf",
        })
        account.save()
        for signed_in, username, reason in [(False, "", "已过期"), (True, "bob", "不一致")]:
            with self.subTest(reason=reason):
                job, client = self.run_sync(account, {
                    "data": {"userStatus": {"isSignedIn": signed_in, "username": username}},
                })
                self.assertEqual(job.status, "failed")
                self.assertIn(reason, job.error)
                self.assertEqual(client.request.call_count, 1)
                self.assertFalse(Record.objects.exists())
        job, client = self.run_sync(
            account, {"data": {"userStatus": {"isSignedIn": True, "username": "alice"}}},
            leetcode_list(21, more=True), leetcode_list(22),
        )
        self.assertEqual((job.status, job.imported), ("success", 2))
        self.assertEqual(client.request.call_args.kwargs["data"]["variables"]["offset"], 40)
        self.assertEqual(Record.objects.get(external_id="22").original_url,
                         "https://leetcode.cn/problems/two-sum/submissions/22/")

    def test_leetcode_resumes_persisted_offset(self):
        account, _ = get_account(self.owner, Platform.LEETCODE_CN, "alice")
        account.encrypted_session = encrypt_session(account, {
            "LEETCODE_SESSION": "fake-key", "csrftoken": "fake-csrf",
        })
        account.save(update_fields=["encrypted_session"])
        identity = {"data": {"userStatus": {"isSignedIn": True, "username": "alice"}}}
        pages = [leetcode_list(21, more=True), leetcode_list(22, more=True)]
        job, _ = self.run_sync(account, identity, *pages, SyncError("接口暂不可读"))
        self.assertEqual((job.status, job.imported), ("failed", 2))
        result, client = self.run_sync(account, identity, leetcode_list(22, 24, more=True), leetcode_list(23))
        self.assertEqual((result.status, result.imported), ("success", 4))
        offsets = [call.kwargs["data"]["variables"]["offset"] for call in client.request.call_args_list[1:]]
        self.assertEqual(offsets, [40, 80])

    @patch("training.sync_adapters.transport.time.sleep")
    @patch("training.sync_adapters.transport.build_opener")
    @patch("training.management.commands.sync_worker.close_old_connections")
    def test_configured_account_post_worker_and_status_end_to_end(self, close_connections, opener, sleep):
        account, _ = get_account(self.owner, Platform.LUOGU, "72")
        secret = "sample-fake-private-session"
        response = self.client.post(reverse("account-session", args=[account.pk]), {
            "action": "save", "_uid": "72", "__client_id": secret,
        })
        self.assertRedirects(response, reverse("accounts") + f"?manage={account.pk}")
        response = self.client.post(reverse("start-sync", args=[account.pk]))
        self.assertRedirects(response, reverse("accounts") + f"?manage={account.pk}")
        status_url = reverse("sync-status", args=[account.pk])
        self.assertEqual(self.client.get(status_url).json()["status"], "queued")

        send = opener.return_value.open
        send.side_effect = [
            BytesIO(json.dumps(payload).encode())
            for payload in [luogu_public_payload(), luogu_list(luogu_row(31)), luogu_list(),
                            {"data": {"user": {"uid": 72}, "elo": []}}]
        ]
        call_command("sync_worker", once=True)
        status = self.client.get(status_url)
        self.assertEqual((status.json()["status"], status.json()["imported"]), ("success", 1))
        self.assertNotContains(status, secret)
        self.assertEqual(send.call_args_list[-2].args[0].get_header("Cookie"), f"_uid=72; __client_id={secret}")
        self.assertIsNone(send.call_args.args[0].get_header("Cookie"))
        self.assertContains(self.client.get(reverse("accounts")), "0 场 Rated 比赛")
        record = Record.objects.get()
        detail = self.client.get(reverse("problem", args=[record.problem_id]))
        self.assertContains(detail, "<td>72</td>", html=True)
        self.assertNotContains(detail, "洛谷 同步")

        self.client.post(reverse("start-sync", args=[account.pk]))
        send.side_effect = RuntimeError(secret)
        with self.assertLogs("training.management.commands.sync_worker", level="ERROR") as logs:
            call_command("sync_worker", once=True)
        self.assertNotIn(secret, "\n".join(logs.output))
        self.assertNotContains(self.client.get(status_url), secret)

    @override_settings(SOLVETRAIL_CREDENTIAL_KEY="")
    def test_public_platforms_work_without_a_session_key(self):
        public, _ = get_account(self.owner, Platform.ATCODER, "alice")
        luogu, _ = get_account(self.owner, Platform.LUOGU, "72")
        private, _ = get_account(self.owner, Platform.LEETCODE_CN, "alice")
        job, _ = self.run_sync(public, [atcoder_row(1)])
        self.assertEqual(job.status, "success")
        job, client = self.run_sync(luogu, luogu_public("P1001", {"pid": "P1002", "title": "示例题"}))
        self.assertEqual((job.status, job.imported), ("success", 2))
        self.assertIsNone(client.request.call_args.kwargs["session"])
        response = self.client.post(reverse("start-sync", args=[private.pk]), follow=True)
        self.assertContains(response, "尚未配置有效的会话加密密钥")
        self.assertFalse(private.jobs.exists())

    def test_luogu_public_proof_is_distinct_from_submissions_and_survives_expired_cookie(self):
        account, _ = get_account(self.owner, Platform.LUOGU, "72")
        result, _ = self.run_sync(account, luogu_public("P1001", "P1001"))
        self.assertEqual(result.imported, 1)
        self.assertIsNone(Record.objects.get().submitted_at)
        dashboard = self.client.get(reverse("dashboard")).context
        self.assertEqual(dashboard["total"], 1)
        self.assertEqual(dashboard["heatmap"]["selected"]["solved"], 0)
        self.run_sync(account, luogu_public("P1001"))
        self.assertEqual(Record.objects.count(), 1)
        wrong, _ = self.run_sync(account, luogu_public("P1002", uid=999))
        self.assertEqual(wrong.status, "failed")

        account.encrypted_session = encrypt_session(account, {"_uid": "72", "__client_id": "fake-cookie"})
        account.save(update_fields=["encrypted_session"])
        failed, _ = self.run_sync(account, luogu_public("P1001"), SyncError("Cookie 已过期"))
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.source_state["luogu-public"]["status"], "done")
        self.assertEqual(failed.source_state["luogu"]["status"], "failed")
        real = luogu_row(1)
        real["submitTime"] = int(timezone.now().timestamp())
        result, client = self.run_sync(account, luogu_list(real), luogu_list())
        self.assertEqual(result.status, "success")
        self.assertEqual(client.request.call_count, 2)
        dashboard = self.client.get(reverse("dashboard")).context
        self.assertEqual(dashboard["total"], 1)
        yearly = dashboard["heatmap"]["selected"]
        self.assertEqual((yearly["solved"], yearly["archived"]), (1, 1))
        self.assertEqual(Record.objects.filter(problem__key="P1001").count(), 2)

    @patch("training.sync_adapters.atcoder.ATCODER_PAGE_SIZE", 2)
    def test_temporary_failure_requeues_with_backoff_and_old_attempt_cannot_write(self):
        account, _ = get_account(self.owner, Platform.ATCODER, "alice")
        queued, _ = enqueue(account)
        claim = claim_next()
        client = Mock()
        client.request.side_effect = [
            [atcoder_row(1), atcoder_row(2, 1)], SyncError("限流", retryable=True),
        ]
        run_job(claim, client)
        queued.refresh_from_db()
        self.assertEqual((queued.status, queued.imported), ("queued", 2))
        self.assertGreater(queued.next_attempt_at, timezone.now())
        self.assertIsNone(claim_next())
        other, _ = get_account(self.owner, Platform.ATCODER, "bob")
        other_job, _ = self.run_sync(other, [])
        self.assertEqual(other_job.status, "success")

        for delay in (30, 60, None):
            previous = claim
            queued.next_attempt_at = timezone.now() - timedelta(seconds=1)
            queued.source_state["atcoder"]["retry_at"] = queued.next_attempt_at.isoformat()
            queued.save(update_fields=["next_attempt_at", "source_state"])
            claim = claim_next()
            self.assertNotEqual(claim.attempt_id, previous.attempt_id)
            stale_client = Mock()
            run_job(previous, stale_client)
            stale_client.request.assert_not_called()
            client.request.side_effect = SyncError("限流", retryable=True)
            run_job(claim, client)
            queued.refresh_from_db()
            self.assertIn(f"from_second={STAMP + 1}", client.request.call_args.args[1])
            if delay:
                delta = (queued.next_attempt_at - timezone.now()).total_seconds()
                self.assertGreater(delta, delay - 5)
                self.assertLessEqual(delta, delay)
            else:
                self.assertEqual(queued.status, "failed")
                self.assertIsNone(queued.next_attempt_at)
        self.assertEqual(Record.objects.count(), 2)
        result, _ = self.run_sync(account, [atcoder_row(2, 1)])
        self.assertEqual((result.pk, result.status), (queued.pk, "success"))

    def test_incremental_and_full_rescan_use_different_cursors(self):
        account, _ = get_account(self.owner, Platform.ATCODER, "alice")
        account.sync_watermarks = {"atcoder": {"revision": "", "started": STAMP + 10 * 86400}}
        account.save(update_fields=["sync_watermarks"])
        _, client = self.run_sync(account, [])
        self.assertIn(f"from_second={STAMP + 3 * 86400}", client.request.call_args.args[1])
        post = self.client.post(reverse("start-sync", args=[account.pk]), {"mode": "full"})
        self.assertEqual(post.status_code, 302)
        job, client = self.run_sync(account, [])
        self.assertTrue(job.full)
        self.assertIn("from_second=0", client.request.call_args.args[1])

    def test_nowcoder_resumes_current_contest_without_rereading_completed_sources(self):
        account, _ = get_account(self.owner, Platform.NOWCODER, "72")
        entry = {"userId": 72, "submissionId": 11, "problemId": 52, "index": "A",
                 "statusMessage": "答案正确", "submitTime": STAMP * 1000}
        first = nowcoder_reply(data=[entry], basicInfo={"pageCount": 2})
        job, _ = self.run_sync(
            account, practice_page(), nowcoder_reply(records=[]),
            nowcoder_reply(dataList=[{"contestId": 900}], pageInfo={"pageCount": 1}),
            first, SyncError("比赛接口异常"),
        )
        self.assertEqual((job.status, job.imported), ("failed", 1))
        job, client = self.run_sync(
            account, first, nowcoder_reply(data=[{**entry, "submissionId": 12}], basicInfo={"pageCount": 2}),
        )
        self.assertEqual((job.status, job.imported), ("success", 2))
        self.assertEqual(client.request.call_count, 2)
        for call in client.request.call_args_list:
            self.assertIn("status-list?id=900", call.args[1])

    def test_codeforces_credential_form_and_invalid_key_keep_authentication_optional(self):
        account, _ = get_account(self.owner, Platform.CODEFORCES, "alice")
        path = reverse("account-session", args=[account.pk])
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        self.assertEqual(browser.post(path, {"action": "save"}).status_code, 403)
        browser.get(reverse("accounts"))
        form = {"action": "save", "csrfmiddlewaretoken": browser.cookies["csrftoken"].value,
                "api_key": "example-key", "api_secret": "example-secret"}
        self.assertContains(browser.post(path, {**form, "api_secret": ""}, follow=True), "成对填写")
        saved = browser.post(path, form, follow=True)
        self.assertContains(saved, "已保存 API 凭据")
        self.assertContains(saved, 'class="sync-session-actions"')
        self.assertContains(saved, "formnovalidate")
        for secret in (form["api_key"], form["api_secret"]):
            self.assertNotContains(saved, secret)
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="another"))
        self.assertEqual(other.post(path, {"action": "clear"}).status_code, 404)

        account.refresh_from_db()
        self.assertNotIn(form["api_secret"], account.encrypted_api_credentials)
        job, _ = enqueue(account)
        signed = CodeforcesClient()
        signed.signed_opener.open = Mock(return_value=BytesIO(b'{"status":"FAILED","comment":"apiKey invalid"}'))
        run_job(claim_next(), signed)
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")
        self.assertIn("签名", job.error)
        self.assertNotIn(form["api_key"], browser.get(reverse("sync-status", args=[account.pk])).content.decode())
        browser.post(path, {**form, "action": "clear"})
        account.refresh_from_db()
        self.assertFalse(account.encrypted_api_credentials)
        job, _ = enqueue(account)
        client = Mock()
        client.submissions.return_value = []
        run_job(claim_next(), client)
        client.submissions.assert_called_once_with("alice", 1, 500)
        job.refresh_from_db()
        self.assertEqual(job.status, "success")


class AccountDeletionConcurrencyTests(TransactionTestCase):
    @override_settings(SOLVETRAIL_CREDENTIAL_KEY=KEY)
    def test_session_save_and_manual_sync_share_job(self):
        owner = get_user_model().objects.create_user(username="test-owner")
        account, _ = get_account(owner, "qoj", "alice")
        self.client.force_login(owner)
        second = Client()
        second.force_login(owner)

        def submit(client, route, data):
            try:
                return client.post(reverse(route, args=[account.pk]), data).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            save = pool.submit(submit, self.client, "account-session", {"action": "save", "__Host-UOJSESSID": "fixture"})
            sync = pool.submit(submit, second, "start-sync", {})
            self.assertEqual((save.result(timeout=10), sync.result(timeout=10)), (302, 302))
        self.assertTrue(account.jobs.get().full)

    def test_worker_skips_account_jobs_during_deletion(self):
        owner = get_user_model().objects.create_user(username="test-owner")
        account, _ = get_account(owner, "qoj", "alice")
        SyncJob.objects.create(account=account)
        CatalogJob.objects.create(owner=owner, account=account, platform="qoj", kind="tracker", scope="private")
        self.client.force_login(owner)
        delete = PlatformAccount.delete

        def claim_jobs():
            try:
                return claim_next(), catalog.claim_next()
            finally:
                connections.close_all()

        def delete_while_worker_claims(instance):
            with ThreadPoolExecutor(max_workers=1) as worker:
                self.assertEqual(worker.submit(claim_jobs).result(timeout=10), (None, None))
            return delete(instance)

        with patch.object(PlatformAccount, "delete", delete_while_worker_claims):
            response = self.client.post(reverse("delete-account", args=[account.pk]), {"record_count": 0})
        self.assertRedirects(response, reverse("accounts"))
        self.assertFalse(PlatformAccount.objects.filter(pk=account.pk).exists())


class RatingProfileTests(SimpleTestCase):
    def test_leetcode_unrated_and_incomplete_history(self):
        for platform in (Platform.LEETCODE_CN, Platform.LEETCODE):
            read = RATING_READERS[platform]
            for ranking in (None, {"attendedContestsCount": 0}):
                result = {"userContestRanking": ranking, "userContestRankingHistory": None}
                profile = read(Mock(return_value={"data": result}), handle="alice")
                self.assertEqual((profile["contests"], profile["rating"], profile["history"]), (0, None, []))
            for response in (
                {"data": {"userContestRanking": None}},
                {"data": {"userContestRankingHistory": None}},
                {"data": {"userContestRanking": {"attendedContestsCount": 2}, "userContestRankingHistory": None}},
                {"data": {"userContestRanking": None, "userContestRankingHistory": None}, "errors": [{"message": "error"}]},
            ):
                with self.subTest(platform=platform, response=response), self.assertRaises(SyncError):
                    read(Mock(return_value=response), handle="alice")

    def test_all_sources_keep_full_history_and_contest_identifiers(self):
        indices = list(range(25))
        cf = [{"contestId": i + 1, "contestName": f"Round {i}", "newRating": i,
               "ratingUpdateTimeSeconds": STAMP + i} for i in indices]
        lc = {"data": {"userContestRankingHistory": [
            {"attended": True, "rating": i, "contest": {"title": f"Weekly Contest {i + 1}", "startTime": STAMP + i}}
            for i in indices]}}
        fixtures = {
            Platform.CODEFORCES: [{"status": "OK", "result": [{"handle": "72"}]}, {"status": "OK", "result": cf}],
            Platform.ATCODER: [[{"IsRated": True, "ContestName": f"ABC {i}", "EndTime": STAMP + i, "NewRating": i,
                                 "ContestScreenName": f"abc{i}.contest.atcoder.jp"} for i in indices]],
            Platform.LUOGU: [json.dumps({"data": {"user": {"uid": 72}, "elo": [
                {"time": STAMP + i, "contest": {"name": f"Round {i}", "id": i + 1}, "rating": i} for i in indices]}})],
            Platform.NOWCODER: [{"code": 0, "data": [
                {"contestId": i + 1, "contestName": f"Round {i}", "time": STAMP + i, "rating": i} for i in indices]}],
            Platform.LEETCODE_CN: [lc], Platform.LEETCODE: [lc],
        }
        for platform, responses in fixtures.items():
            with self.subTest(platform=platform):
                profile = RATING_READERS[platform](Mock(side_effect=responses), handle="72")
                self.assertEqual([row["rating"] for row in profile["history"]], indices[::-1])
                self.assertEqual([row["time"] for row in profile["history"]], [STAMP + i for i in reversed(indices)])
                self.assertEqual(len({row["key"] for row in profile["history"]}), 25)

    def test_codeforces_official_fields_and_recent_history(self):
        rows = [{"ratingUpdateTimeSeconds": STAMP + i, "contestName": f"Round {i}", "newRating": 900 + i,
                 "oldRating": 899 + i, "contestId": i + 1}
                for i in range(25)]
        request = Mock(side_effect=[
            {"status": "OK", "result": [{"handle": "Alice", "rating": 924, "maxRating": 1000, "rank": "newbie"}]},
            {"status": "OK", "result": rows},
        ])
        profile = RATING_READERS[Platform.CODEFORCES](request, handle="alice")
        self.assertEqual((profile["rating"], profile["max_rating"], profile["rank"]), (924, 1000, "newbie"))
        self.assertEqual(profile["contests"], 25)
        self.assertEqual([r["name"] for r in profile["history"]], [f"Round {i}" for i in range(24, -1, -1)])
        self.assertEqual(profile["history"][-1], {"time": STAMP, "key": "1", "rating": 900,
                                                "previous": 899, "name": "Round 0"})

    def test_rated_filter_and_regional_sources(self):
        for platform, rows in [
            (Platform.ATCODER, [{"IsRated": False, "EndTime": STAMP, "ContestName": "Practice",
                                 "ContestScreenName": "abc001.contest.atcoder.jp"}, {"IsRated": True, "NewRating": 800,
              "EndTime": "2026-01-01T00:00:00+09:00", "ContestName": "A"}]),
            (Platform.LUOGU, json.dumps({"data": {"user": {"uid": 72},
              "elo": [{"time": STAMP, "contest": {"name": "A"}, "rating": 800}]}})),
            (Platform.NOWCODER, {"code": 0, "data": {"ratingList": [
              {"contestId": 1, "contestName": "A", "time": STAMP, "rating": 800}] * 2}}),
            *((p, {"data": {"userContestRankingHistory": [{"attended": False},
              {"attended": True, "rating": 800.2, "contest": {"title": "A", "startTime": STAMP}}]}})
              for p in (Platform.LEETCODE_CN, Platform.LEETCODE)),
        ]:
            with self.subTest(platform=platform):
                request = Mock(return_value=rows)
                profile = RATING_READERS[platform](request, handle="72")
                self.assertEqual((profile["rating"], profile["max_rating"], profile["contests"]), (800, 800, 1))
                time = STAMP - 9 * 3600 if platform == Platform.ATCODER else STAMP
                self.assertEqual(profile["history"], [{"name": "A", "rating": 800, "time": time,
                                                       "key": "1" if platform == Platform.NOWCODER else ""}])
                if platform == Platform.ATCODER:
                    self.assertEqual(profile["other"], [{"name": "Practice", "key": "abc001", "time": STAMP,
                                                         "status": "未计分"}])
                if platform in (Platform.LEETCODE_CN, Platform.LEETCODE):
                    china = platform == Platform.LEETCODE_CN
                    self.assertEqual(request.call_args.args[0], "https://leetcode.cn/graphql/noj-go/" if china
                                     else "https://leetcode.com/graphql/")
                    self.assertIn("userSlug" if china else "username", request.call_args.kwargs["data"]["query"])


class SyncTransportTests(SimpleTestCase):
    def test_qoj_contest_distinguishes_same_origin_login_from_other_redirects(self):
        client = WebSyncClient()
        url = f"{QOJ}/contest/845"
        with patch.object(client.opener, "open") as send, patch("training.sync_adapters.transport.time.sleep"):
            for target in ("/login?redirect=%2Fcontest%2F845", f"{QOJ}/login"):
                send.side_effect = HTTPError(url, 302, "Found", {"Location": target}, BytesIO())
                with self.assertRaises(QojContestLoginRequired):
                    client.request(Platform.QOJ, url, before_request=Mock(), text=True)
            for target in ("https://another.example/login", "/contest/7", "/login-again"):
                send.side_effect = HTTPError(url, 302, "Found", {"Location": target}, BytesIO())
                with self.assertRaises(SyncError) as result:
                    client.request(Platform.QOJ, url, before_request=Mock(), text=True)
                self.assertNotIsInstance(result.exception, QojContestLoginRequired)
            self.assertEqual(send.call_count, 5)

    def test_new_sessions_are_only_sent_to_their_platform_origin(self):
        client = WebSyncClient()
        session = Mock(cookie="fake-cookie=value")
        before = Mock()
        with patch.object(client.opener, "open") as send, patch("training.sync_adapters.transport.time.sleep"):
            for platform, url in (
                (Platform.QOJ, f"{LEETCODE_GLOBAL}/graphql/"),
                (Platform.LEETCODE, f"{LEETCODE}/graphql"),
                (Platform.LEETCODE_CN, f"{LEETCODE_GLOBAL}/graphql/"),
                (Platform.LEETCODE, f"{QOJ}/submissions"),
            ):
                with self.subTest(platform=platform, url=url), self.assertRaisesMessage(SyncError, "地址不受支持"):
                    client.request(platform, url, session=session, before_request=before)
            send.assert_not_called()
            for platform, url in ((Platform.QOJ, f"{QOJ}/submissions"), (Platform.LEETCODE, f"{LEETCODE_GLOBAL}/graphql/")):
                response = send.return_value.__enter__.return_value
                response.read.return_value = b"{}"
                self.assertEqual(client.request(platform, url, session=session, before_request=before), {})
                self.assertEqual(send.call_args.args[0].get_header("Cookie"), session.cookie)

    def test_codeforces_signature_matches_official_query_order(self):
        sign_input = "123456/user.status?apiKey=example-key&count=2&from=1&handle=alice&time=1000000000#example-secret"
        expected = "123456" + hashlib.sha512(sign_input.encode()).hexdigest()
        query = sign_codeforces(
            {"handle": "alice", "from": 1, "count": 2},
            {"api_key": "example-key", "api_secret": "example-secret"}, now=1000000000, prefix="123456",
        )
        self.assertEqual(parse_qs(query)["apiSig"], [expected])
        self.assertNotIn("example-secret", query)

    def test_rate_limit_and_redirect_are_sanitized_and_hosts_restricted(self):
        client = WebSyncClient()
        session = Mock()
        session.cookie = "LEETCODE_SESSION=sample-fake-secret"
        before = Mock()
        with patch.object(client.opener, "open") as send, patch("training.sync_adapters.transport.time.sleep"):
            for status, reason in [(429, "请求过于频繁"), (302, "更新登录会话")]:
                with self.subTest(status=status):
                    send.side_effect = HTTPError(
                        f"{LEETCODE}/graphql", status, "do not expose upstream error", {}, BytesIO(),
                    )
                    with self.assertRaisesMessage(SyncError, reason):
                        client.request(Platform.LEETCODE_CN, f"{LEETCODE}/graphql",
                                       session=session, before_request=before)
            with self.assertRaisesMessage(SyncError, "地址不受支持"):
                client.request(Platform.LEETCODE_CN, "https://example.com/", session=session, before_request=before)
            self.assertEqual(send.call_count, 2)
