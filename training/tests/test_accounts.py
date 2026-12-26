from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from training.contests import catalog
from training.credentials import load_codeforces_credentials, load_session
from training.models import (
    AccountRating, CatalogJob, CatalogProblem, Contest, ContestParticipation, ContestProblem, Platform,
    PlatformAccount, Record, SyncJob,
)
from training.services.archive import get_account
from training.services.sync import claim_next, enqueue, run_job
from training.sync_adapters.codeforces import CodeforcesClient
from .helpers import archive_submission, KEY
from .sync_fixtures import PlatformSyncCase, atcoder_row


class AccountTests(PlatformSyncCase):
    def test_platform_groups_scope_counts_and_validation(self):
        other = get_user_model().objects.create_user(username="other")
        for owner, handle, key, verdict in [
            (self.owner, "alice", "42:A", "AC"), (self.owner, "bob", "42:A", "AC"),
            (self.owner, "alice", "42:B", "WA"), (other, "private-handle", "42:B", "AC"),
        ]:
            archive_submission(owner, platform="codeforces", handle=handle, key=key, verdict=verdict)
        page = self.client.get(reverse("accounts"))
        groups = list(page.context["groups"])
        self.assertEqual([g["platform"] for g in groups], Platform.values)
        self.assertEqual([a["solved"] for a in groups[0]["accounts"]], [1, 1])
        self.assertContains(page, "2 个账号")
        self.assertNotContains(page, "None")
        self.assertNotContains(page, "private-handle")
        self.assertEqual(self.client.get(reverse("dashboard")).context["total_stats"]["solved"], 1)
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
        other = self.account(Platform.ATCODER, "bob")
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
            archive_submission(
                owner, platform="codeforces", handle=handle, key=key, verdict=verdict, submitted_at=now.isoformat(),
            )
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
        stats = overview["total_stats"]
        self.assertEqual((stats["solved"], stats["submissions"]), (1, 1))
        self.assertEqual(overview["heatmap"]["selected"]["solved"], 1)
        self.assertEqual(self.client.get(tracker, {"kind": "codeforces"}).context["total_solved"], 1)

    def test_delete_empty_account_requires_owner_csrf_and_current_count(self):
        account = self.account("codeforces", "alice")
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
        record = archive_submission(self.owner, platform="qoj", key="42", handle="alice")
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

    def test_codeforces_credential_form_and_invalid_key_keep_authentication_optional(self):
        account = self.account(Platform.CODEFORCES, "alice")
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
