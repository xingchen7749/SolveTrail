from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from training.credentials import encrypt_session, load_session
from training.models import Platform, PlatformAccount, Record, SyncJob
from training.services.sync import enqueue
from training.sync_adapters.common import SyncError
from training.sync_adapters.transport import LEETCODE, LEETCODE_GLOBAL, QOJ
from .helpers import archive_submission
from .sync_fixtures import (
    PlatformSyncCase, STAMP, UUID, atcoder_row, luogu_row, luogu_list, luogu_public, leetcode_list, qoj_row,
    qoj_table, practice_page, nowcoder_reply,
)


class PlatformSyncTests(PlatformSyncCase):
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
        account = self.account(Platform.QOJ, "alice", **{"__Host-UOJSESSID": "fake-session"})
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
        account = self.account(Platform.LEETCODE, "alice")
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

        cn = self.account(Platform.LEETCODE_CN, "alice", LEETCODE_SESSION="fake-cn-session", csrftoken="fake-cn-csrf")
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
        account = self.account(Platform.LEETCODE, "alice")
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
        account = self.account(Platform.ATCODER, "alice")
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
        other = self.account(Platform.ATCODER, "bob")
        self.run_sync(other, [atcoder_row(5, 4)])
        dashboard = self.client.get(reverse("dashboard"))
        self.assertEqual(dashboard.context["total_stats"]["solved"], 1)
        self.assertEqual(dashboard.context["total_stats"]["submissions"], 5)
        self.assertEqual(Record.objects.get(external_id="5").sources, ["atcoder"])

    @patch("training.sync_adapters.nowcoder.NOWCODER_PAGE_SIZE", 2)
    def test_nowcoder_continues_after_one_source_fails_and_merges_verified_alias(self):
        account = self.account(Platform.NOWCODER, "72")
        old_link = "https://ac.nowcoder.com/acm/contest/900/A"
        old_record = archive_submission(self.owner, url=old_link, handle="72", external_id="11")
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
        account = self.account(Platform.NOWCODER, "72")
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
        account = self.account(Platform.LUOGU, "72")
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
        account = self.account(Platform.LUOGU, "72", **{"_uid": "72", "__client_id": "sample-fake"})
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
        account = self.account(Platform.LUOGU, "72", **{"_uid": "72", "__client_id": "fake-cookie"})
        job, _ = self.run_sync(account, luogu_public("P1001"), luogu_list(luogu_row(11)), SyncError("故障"))
        self.assertEqual((job.status, job.imported), ("failed", 2))
        first = luogu_list(luogu_row(11), luogu_row(12))
        result, client = self.run_sync(account, first, luogu_list(luogu_row(13)), luogu_list())
        self.assertEqual((result.status, result.imported), ("success", 4))
        self.assertEqual([parse_qs(urlsplit(call.args[1]).query)["page"][0]
                          for call in client.request.call_args_list], ["1", "2", "3"])
        self.assertEqual(Record.objects.count(), 4)

    def test_leetcode_validates_account_before_loading_paginated_submissions(self):
        account = self.account(Platform.LEETCODE_CN, "alice", LEETCODE_SESSION="sample-fake-session", csrftoken="sample-fake-csrf")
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
        account = self.account(Platform.LEETCODE_CN, "alice", LEETCODE_SESSION="fake-key", csrftoken="fake-csrf")
        identity = {"data": {"userStatus": {"isSignedIn": True, "username": "alice"}}}
        pages = [leetcode_list(21, more=True), leetcode_list(22, more=True)]
        job, _ = self.run_sync(account, identity, *pages, SyncError("接口暂不可读"))
        self.assertEqual((job.status, job.imported), ("failed", 2))
        result, client = self.run_sync(account, identity, leetcode_list(22, 24, more=True), leetcode_list(23))
        self.assertEqual((result.status, result.imported), ("success", 4))
        offsets = [call.kwargs["data"]["variables"]["offset"] for call in client.request.call_args_list[1:]]
        self.assertEqual(offsets, [40, 80])

    def test_luogu_public_proof_is_distinct_from_submissions_and_survives_expired_cookie(self):
        account = self.account(Platform.LUOGU, "72")
        result, _ = self.run_sync(account, luogu_public("P1001", "P1001"))
        self.assertEqual(result.imported, 1)
        self.assertIsNone(Record.objects.get().submitted_at)
        dashboard = self.client.get(reverse("dashboard")).context
        self.assertEqual(dashboard["total_stats"]["solved"], 1)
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
        self.assertEqual(dashboard["total_stats"]["solved"], 1)
        yearly = dashboard["heatmap"]["selected"]
        self.assertEqual((yearly["solved"], yearly["archived"]), (1, 1))
        self.assertEqual(Record.objects.filter(problem__key="P1001").count(), 2)

    def test_nowcoder_resumes_current_contest_without_rereading_completed_sources(self):
        account = self.account(Platform.NOWCODER, "72")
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
