from datetime import timedelta
from unittest.mock import Mock, patch

from django.urls import reverse
from django.utils import timezone

from training.models import Platform, PlatformAccount, Record, SyncJob
from training.services.sync import claim_next, enqueue, expire_stale_jobs, run_job
from training.sync_adapters.common import SyncError
from .helpers import archive_submission, TrainingCase


def submission(pk, verdict="OK", index="A"):
    return {
        "id": pk, "verdict": verdict, "creationTimeSeconds": 1767240000,
        "problem": {"contestId": 2269, "index": index, "name": "Sample problem"},
    }


class SyncTests(TrainingCase):
    def test_start_sync_fetch_returns_json(self):
        url = reverse("start-sync", args=[self.account.pk])
        response = self.client.post(url, headers={"X-Requested-With": "fetch"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"message": "已加入同步队列。", "created": True})
        again = self.client.post(url, {"mode": "full"}, headers={"X-Requested-With": "fetch"})
        self.assertEqual(again.status_code, 202)
        self.assertEqual(again.json(), {"message": "已有同步任务在运行。", "created": False})
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertEqual(SyncJob.objects.count(), 1)

    def test_start_sync_fetch_reports_input_error(self):
        account = PlatformAccount.objects.create(
            owner=self.owner, platform=Platform.LUOGU, handle="not-a-uid", handle_key="not-a-uid",
        )
        response = self.client.post(
            reverse("start-sync", args=[account.pk]), headers={"X-Requested-With": "fetch"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "请输入平台的数字 UID。"})
        self.assertFalse(SyncJob.objects.exists())

    def test_start_all_sync_fetch_enqueues_bound_accounts(self):
        PlatformAccount.objects.create(
            owner=self.owner, platform=Platform.ATCODER, handle="atcoder-user", handle_key="atcoder-user",
        )
        url = reverse("start-all-sync")
        for started, reused, message in (
            (2, 0, "已发起 2 个账号的同步。"),
            (0, 2, "没有新发起的同步。2 个账号已有任务在运行。"),
        ):
            with self.subTest(started=started):
                response = self.client.post(url, headers={"X-Requested-With": "fetch"})
                self.assertEqual(response.status_code, 202)
                self.assertEqual(response.json(), {
                    "message": message, "started": started, "reused": reused, "errors": [],
                })
                self.assertEqual(SyncJob.objects.count(), 2)

    def test_start_all_sync_reports_per_account_errors(self):
        PlatformAccount.objects.create(
            owner=self.owner, platform=Platform.LUOGU, handle="not-a-uid", handle_key="not-a-uid",
        )
        response = self.client.post(reverse("start-all-sync"), headers={"X-Requested-With": "fetch"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {
            "message": "已发起 1 个账号的同步。1 个账号暂不可同步。",
            "started": 1, "reused": 0,
            "errors": [{"account": "洛谷 · not-a-uid", "error": "请输入平台的数字 UID。"}],
        })
        self.assertEqual(SyncJob.objects.count(), 1)

    def test_start_all_sync_plain_post_redirects(self):
        response = self.client.post(reverse("start-all-sync"))
        self.assertRedirects(response, reverse("dashboard"))
        self.assertEqual(SyncJob.objects.count(), 1)
        self.assertEqual(self.client.get(reverse("start-all-sync")).status_code, 405)

    def test_start_all_sync_without_accounts(self):
        PlatformAccount.objects.all().delete()
        response = self.client.post(reverse("start-all-sync"), headers={"X-Requested-With": "fetch"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {
            "message": "尚无可同步的平台账号。", "started": 0, "reused": 0, "errors": [],
        })
        self.assertFalse(SyncJob.objects.exists())
        self.assertNotContains(self.client.get(reverse("dashboard")), "全部同步")

    def test_account_manage_dialog_keeps_sync_count(self):
        SyncJob.objects.create(
            account=self.account, status=SyncJob.Status.SUCCESS,
            fetched=103, imported=103, skipped=2,
        )
        response = self.client.get(reverse("accounts"), {"manage": self.account.pk})
        self.assertContains(response, "data-sync-count")
        self.assertNotContains(response, "data-sync-read")

    def test_sync_merges_existing_submission_and_rejudge(self):
        archive_submission(
            self.owner, platform="codeforces", key="2269A", handle=self.account.handle, external_id="42",
        )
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
        archive_submission(self.owner, platform="qoj", key="23602")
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
