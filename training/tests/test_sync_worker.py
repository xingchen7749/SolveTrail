import json
from datetime import timedelta
from io import BytesIO
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from training.models import Platform, Record
from training.services.sync import claim_next, enqueue, run_job
from training.sync_adapters.common import SyncError
from .sync_fixtures import (
    PlatformSyncCase, STAMP, atcoder_row, luogu_row, luogu_list, luogu_public, luogu_public_payload,
)


class SyncWorkerTests(PlatformSyncCase):
    @patch("training.sync_adapters.transport.time.sleep")
    @patch("training.sync_adapters.transport.build_opener")
    @patch("training.management.commands.sync_worker.close_old_connections")
    def test_configured_account_post_worker_and_status_end_to_end(self, close_connections, opener, sleep):
        account = self.account(Platform.LUOGU, "72")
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
        public = self.account(Platform.ATCODER, "alice")
        luogu = self.account(Platform.LUOGU, "72")
        private = self.account(Platform.LEETCODE_CN, "alice")
        job, _ = self.run_sync(public, [atcoder_row(1)])
        self.assertEqual(job.status, "success")
        job, client = self.run_sync(luogu, luogu_public("P1001", {"pid": "P1002", "title": "示例题"}))
        self.assertEqual((job.status, job.imported), ("success", 2))
        self.assertIsNone(client.request.call_args.kwargs["session"])
        response = self.client.post(reverse("start-sync", args=[private.pk]), follow=True)
        self.assertContains(response, "尚未配置有效的会话加密密钥")
        self.assertFalse(private.jobs.exists())

    @patch("training.sync_adapters.atcoder.ATCODER_PAGE_SIZE", 2)
    def test_temporary_failure_requeues_with_backoff_and_old_attempt_cannot_write(self):
        account = self.account(Platform.ATCODER, "alice")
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
        other = self.account(Platform.ATCODER, "bob")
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
        account = self.account(Platform.ATCODER, "alice")
        account.sync_watermarks = {"atcoder": {"revision": "", "started": STAMP + 10 * 86400}}
        account.save(update_fields=["sync_watermarks"])
        _, client = self.run_sync(account, [])
        self.assertIn(f"from_second={STAMP + 3 * 86400}", client.request.call_args.args[1])
        post = self.client.post(reverse("start-sync", args=[account.pk]), {"mode": "full"})
        self.assertEqual(post.status_code, 302)
        job, client = self.run_sync(account, [])
        self.assertTrue(job.full)
        self.assertIn("from_second=0", client.request.call_args.args[1])
