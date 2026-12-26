from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from training.contests import calendar_sources
from training.models import AdminMemberLink, CatalogJob, ContestCenterSource, SyncJob, UpdateSchedule
from training.services import update_schedules
from training.services.archive import get_account


class AutomaticUpdatesTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("site-admin")
        self.member = get_user_model().objects.create_user("member")
        self.client.force_login(self.admin)
        self.url = reverse("automatic-updates")

    def post(self, kind, action, **fields):
        return self.client.post(self.url, {"kind": kind, "action": action, **fields})

    def test_forms_and_manual_scope(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post("accounts", "run").status_code, 403)
        self.client.force_login(self.admin)
        AdminMemberLink.objects.create(administrator=self.admin, member=self.member)
        page = self.client.get(self.url)
        self.assertContains(page, 'value="06:00"')
        self.assertContains(page, 'value="18:00"')
        self.assertContains(self.post("accounts", "save", enabled="on"), "至少需要一个时间")
        self.assertContains(self.post("accounts", "save", times="24:00"), "请按 HH:mm")
        self.assertRedirects(self.post("accounts", "save", enabled="on", times="20:30, 08:00,08:00"), self.url)
        schedule = UpdateSchedule.objects.get(pk="accounts")
        self.assertEqual(schedule.times, ["08:00", "20:30"])
        next_at = schedule.next_at
        for person in (self.admin, self.member):
            get_account(person, "atcoder", "alice")
        get_account(self.member, "qoj", "alice")
        inactive = get_user_model().objects.create_user("inactive", is_active=False)
        get_account(inactive, "atcoder", "alice")
        self.post("accounts", "run")
        schedule.refresh_from_db()
        self.assertEqual(schedule.result, "入队 2 个账号，复用 0 个任务，跳过 1 个账号。")
        self.assertEqual(SyncJob.objects.filter(full=False).count(), 2)
        self.assertEqual(schedule.next_at, next_at)
        self.post("accounts", "save", times="00:00")
        self.post("accounts", "run")
        schedule.refresh_from_db()
        self.assertIsNone(schedule.next_at)
        self.assertIn("复用 2 个任务", schedule.result)
        self.assertEqual(schedule.trigger, "手动")
        self.assertEqual(LogEntry.objects.filter(user=self.admin).count(), 4)
        self.assertFalse(CatalogJob.objects.exists())

    def test_time_row_drafts_and_saved_slots(self):
        for kind in ("accounts", "calendar"):
            with self.subTest(kind=kind):
                schedule = UpdateSchedule.objects.get(pk=kind)
                original = (schedule.enabled, schedule.times, schedule.next_at)
                logs = LogEntry.objects.count()
                fields = {"times": ["21:30", "06:00"], "enabled": "on"}
                page = self.post(kind, "add", **fields)
                group = next(group for group in page.context["groups"] if group[0].pk == kind)
                self.assertEqual(group[-1], ["21:30", "06:00", ""])
                self.assertTrue(group[1]["enabled"].value())
                page = self.post(kind, "remove:0", **fields)
                self.assertEqual(next(g[-1] for g in page.context["groups"] if g[0].pk == kind), ["06:00"])
                self.assertEqual(self.post(kind, "remove:2", **fields).status_code, 400)
                self.assertContains(self.post(kind, "save", enabled="on", times=["", ""]), "至少需要一个时间")
                schedule.refresh_from_db()
                self.assertEqual((schedule.enabled, schedule.times, schedule.next_at), original)
                self.assertEqual(LogEntry.objects.count(), logs)
                self.assertRedirects(self.post(kind, "save", enabled="on", times=["21:30", "", "06:00", "06:00"]), self.url)
                schedule.refresh_from_db()
                self.assertEqual(schedule.times, ["06:00", "21:30"])
                self.assertIn(schedule.next_at.astimezone(update_schedules.SHANGHAI).strftime("%H:%M"), schedule.times)
                self.assertRedirects(self.post(kind, "save", times=[""]), self.url)
                schedule.refresh_from_db()
                self.assertFalse(schedule.enabled)
                self.assertEqual(schedule.times, [])
                self.assertIsNone(schedule.next_at)

    def test_calendar_catchup_and_manual_refresh(self):
        now = datetime(2026, 1, 2, 5, tzinfo=update_schedules.SHANGHAI)
        slot = now - timedelta(hours=11)
        first = calendar_sources.PLATFORMS[0]
        ContestCenterSource.objects.create(platform=first, kind="calendar", scheduled_at=slot)
        update_schedules.dispatch_due("calendar", now)
        self.assertEqual(CatalogJob.objects.count(), len(calendar_sources.PLATFORMS) - 1)
        self.post("calendar", "run")
        self.assertEqual(CatalogJob.objects.count(), len(calendar_sources.PLATFORMS))
        CatalogJob.objects.all().update(status="success")
        later = now + timedelta(days=6, hours=2)
        update_schedules.dispatch_due("calendar", later)
        update_schedules.dispatch_due("calendar", later)
        rows = ContestCenterSource.objects.filter(kind="calendar")
        self.assertEqual(rows.filter(scheduled_at=later.replace(hour=6)).count(), len(calendar_sources.PLATFORMS))
        self.assertEqual(CatalogJob.objects.filter(status="queued").count(), len(calendar_sources.PLATFORMS))
        self.assertEqual(UpdateSchedule.objects.get(pk="calendar").next_at, later.replace(hour=18))
        self.assertFalse(UpdateSchedule.objects.get(pk="accounts").enabled)


class ScheduleConcurrencyTests(TransactionTestCase):
    def test_due_slot_dispatches_once(self):
        now = datetime(2026, 1, 2, 8, tzinfo=update_schedules.SHANGHAI)
        UpdateSchedule.objects.update_or_create(pk="accounts", defaults={"enabled": True, "times": ["08:00"]})
        get_account(get_user_model().objects.create_user("member"), "atcoder", "alice")
        barrier = Barrier(2)

        def check():
            try:
                barrier.wait(timeout=10)
                update_schedules.dispatch_due("accounts", now)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(check) for _ in range(2)]
            for future in futures:
                future.result(timeout=15)
        self.assertEqual(SyncJob.objects.count(), 1)
        self.assertIn("入队 1 个账号", UpdateSchedule.objects.get(pk="accounts").result)
