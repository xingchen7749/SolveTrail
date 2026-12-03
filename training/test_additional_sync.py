from unittest.mock import Mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .tests import archive_synced_entry
from .archive import build_entry, get_account, remember_nowcoder_alias
from .credentials import encrypt_session
from .models import Platform, Record
from .sync import claim_next, enqueue, run_job
from .sync_adapters.common import SyncError
from .sync_adapters.transport import PtaLoginRequired
from .test_platform_sync import KEY

STAMP = 1767225600


@override_settings(SOLVETRAIL_CREDENTIAL_KEY=KEY)
class AdditionalSyncTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="reader")
        self.client.force_login(self.owner)

    def account(self, platform, handle, **cookies):
        account = get_account(self.owner, platform, handle)[0]
        if cookies:
            account.encrypted_session = encrypt_session(account, cookies)
            account.save(update_fields=["encrypted_session"])
        return account

    def sync(self, account, *responses):
        job, _ = enqueue(account)
        client = Mock()
        client.request.side_effect = responses
        run_job(claim_next(), client)
        job.refresh_from_db()
        return job, client

    def test_hydro_records_keep_domains_separate_and_import_once(self):
        first = self.account(Platform.DAIMAYUAN, "alice", sid="fixture")
        second = self.account(Platform.DASHOJ, "alice")
        row = {"_id": f"{STAMP:08x}" + "a" * 16, "pid": 42, "status": 1}
        data = {"rdocs": [row], "pdict": {"42": {"pid": "P42", "title": "Example"}}}
        for account in (first, second, first):
            job, client = self.sync(account, data)
            self.assertEqual(job.status, "success")
            request = client.request.call_args
            self.assertIn("/record?uidOrName=alice&page=1", request.args[1])
            self.assertEqual(bool(request.kwargs["session"]), account == first)
        self.assertEqual(set(Record.objects.values_list("problem__platform", flat=True)), {"dashoj", "daimayuan"})
        self.assertEqual(Record.objects.count(), 2)

    def test_jisuanke_identity_and_independent_practice_source(self):
        account = self.account(Platform.JISUANKE, "练习号", s="session", JSKUSS="fixture")
        uid = {"uuid": "stable-id"}
        item = {"problemId": 5, "problemIdentifier": "T1001", "title": "Example"}
        job, _ = self.sync(
            account, uid, [{"contestId": 9}], [],
            [{"problemId": 1, "status": "AC", "hashId": "contest-1", "time": STAMP}],
            uid, {"problems": [item], "total": 1}, {"problems": [], "total": 0},
            {"submissions": [{"status": "AC", "hashId": "practice-1", "time": STAMP}], "total": 1},
        )
        self.assertEqual(job.status, "success")
        self.assertEqual(set(Record.objects.values_list("problem__key", flat=True)), {"9-1", "t1001"})
        account.refresh_from_db()
        self.assertEqual(account.remote_identity, "stable-id")
        job, _ = self.sync(account, {"uuid": "other"}, {"uuid": "other"})
        self.assertEqual(job.status, "failed")
        self.assertIn("与已绑定账号不一致", job.error)
        self.assertEqual(Record.objects.count(), 2)

    def test_pta_resumes_before_cursor_and_keeps_public_on_session_failure(self):
        account = self.account(Platform.PTA, "123", PTASession="fixture")
        directory = {"problemSets": [{"id": "11"}]}
        entry = {"id": "50", "userId": "123", "problemSetProblemId": "20", "status": "ACCEPTED",
                 "submitAt": "2026-01-01T00:00:00Z"}
        first = {"submissions": [entry], "hasBefore": True}
        second = {"submissions": [{**entry, "id": "49", "status": "WRONG_ANSWER"}], "hasBefore": False}
        job, _ = self.sync(account, directory, first, SyncError("分页不可用"), directory, {"id": "999"})
        self.assertEqual(job.status, "failed")
        self.assertEqual(Record.objects.count(), 1)
        job, client = self.sync(account, directory, second, directory, {"id": "123"}, {"problemSets": []})
        self.assertEqual(job.status, "success")
        self.assertIn("before=50", client.request.call_args_list[1].args[1])
        self.assertIsNone(client.request.call_args_list[1].kwargs["session"])
        self.assertEqual(set(Record.objects.values_list("verdict", flat=True)), {"AC", "WA"})
        self.assertTrue(Record.objects.first().problem.url.endswith("?problemSetProblemId=20"))

    def test_pta_public_403_retries_same_page_after_identity_check(self):
        account = self.account(Platform.PTA, "123", PTASession="fixture")
        directory = {"problemSets": [{"id": "11"}]}
        row = {"id": "50", "userId": "123", "problemSetProblemId": "20", "status": "ACCEPTED",
               "submitAt": "2026-01-01T00:00:00Z"}
        job, client = self.sync(account, directory, PtaLoginRequired(), {"id": "123"},
                                {"submissions": [row], "hasBefore": True}, {"submissions": []},
                                directory, {"id": "123"}, directory)
        self.assertEqual(job.status, "success")
        self.assertEqual(Record.objects.count(), 1)
        calls = client.request.call_args_list
        self.assertEqual(calls[1].args, calls[3].args)
        self.assertIsNone(calls[1].kwargs["session"])
        self.assertTrue(calls[2].args[1].endswith("/api/u/current"))
        self.assertIn("before=50", calls[4].args[1])
        self.assertTrue(all(call.kwargs["session"] for call in calls[2:5]))

    def test_pta_public_403_blocks_without_matching_session(self):
        account = self.account(Platform.PTA, "123")
        directory = {"problemSets": [{"id": "11"}]}
        job, client = self.sync(account, directory, PtaLoginRequired())
        self.assertIn("PTASession", job.error)
        self.assertEqual(client.request.call_count, 2)
        account.encrypted_session = encrypt_session(account, {"PTASession": "fixture"})
        account.save(update_fields=["encrypted_session"])
        job, client = self.sync(account, directory, PtaLoginRequired(), {"id": "999"}, directory, {"id": "999"})
        self.assertIn("不一致", job.source_state["pta-public"]["error"])
        self.assertEqual(client.request.call_count, 5)
        self.assertFalse(Record.objects.exists())

    def test_vjudge_and_original_problem_share_solved_count(self):
        native = archive_synced_entry(self.owner, build_entry(platform=Platform.CODEFORCES, key="1234A"))[0]
        account = self.account(Platform.VJUDGE, "Alice")
        row = {"runId": 31, "oj": "CodeForces", "probNum": "1234A", "userName": "alice",
               "time": STAMP, "status": "Accepted"}
        job, _ = self.sync(account, {"data": [row, {**row, "runId": 32, "oj": "HDU", "probNum": "1000"}]})
        self.assertEqual(job.status, "success")
        mirror = Record.objects.get(account=account, external_id="31")
        self.assertEqual(mirror.problem.canonical_id, native.problem_id)
        self.assertIsNone(Record.objects.get(account=account, external_id="32").problem.canonical_id)
        self.assertEqual(self.client.get(reverse("dashboard")).context["total"], 2)
        detail = self.client.get(reverse("problem", args=[native.problem_id]))
        self.assertEqual(detail.context["page_obj"].paginator.count, 2)
        self.assertEqual(mirror.sources, ["vjudge"])
        self.assertEqual(Record.objects.count(), 3)

    def test_vjudge_reports_restricted_endpoint(self):
        account = self.account(Platform.VJUDGE, "alice")
        job, _ = self.sync(account, SyncError("HTTP 403"))
        self.assertEqual(job.status, "failed")
        self.assertIn("HTTP 403", job.error)

    def test_vjudge_association_follows_later_nowcoder_alias(self):
        mirror = archive_synced_entry(self.owner, build_entry(platform=Platform.VJUDGE, key="牛客-100:C", handle="alice"))[0]
        original = build_entry(platform=Platform.NOWCODER, key="52", handle="72")
        native = archive_synced_entry(self.owner, original)[0]
        self.assertNotEqual(mirror.problem.canonical_id, native.problem_id)
        remember_nowcoder_alias(original, "100:c")
        mirror.problem.refresh_from_db()
        self.assertEqual(mirror.problem.canonical_id, native.problem_id)
        self.assertEqual(self.client.get(reverse("dashboard")).context["total"], 1)
