from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from training.models import AdminMemberLink, CatalogJob, PlatformAccount, Problem, Record, SyncJob


class LinkedTrainingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("administrator")
        cls.first = get_user_model().objects.create_user("first-member")
        cls.second = get_user_model().objects.create_user("second-member")
        cls.accounts = {}
        cls.problems = {}
        for index, user in enumerate((cls.admin, cls.first, cls.second), start=1):
            handle = f"athlete{index}"
            account = PlatformAccount.objects.create(owner=user, platform="codeforces", handle=handle,
                                                     handle_key=handle, encrypted_api_credentials="private-value")
            problem = Problem.objects.create(platform="codeforces", key=f"{index}:A", title=f"Exercise {index}")
            Record.objects.create(owner=user, problem=problem, account=account, identity="one", verdict="AC",
                                  submitted_at=timezone.now())
            cls.accounts[user.pk] = account
            cls.problems[user.pk] = problem
        cls.job = CatalogJob.objects.create(owner=cls.first, account=cls.accounts[cls.first.pk], kind="progress",
                                            platform="codeforces", scope="first-scope")

    def setUp(self):
        self.client.force_login(self.admin)

    def link(self, member):
        response = self.client.post(reverse("admin-member-link"), {"member": member.pk if member else ""})
        self.assertRedirects(response, reverse("admin-console"))

    def test_switch_relogin_and_clear(self):
        self.link(self.first)
        self.client.logout()
        self.client.force_login(self.admin)
        problem = reverse("problem", args=[self.problems[self.first.pk].pk])
        catalog_job = reverse("catalog-job-status", args=[self.job.pk])
        sync_status = reverse("sync-status", args=[self.accounts[self.first.pk].pk])
        for route in ("dashboard", "records", "accounts", "contest-center", "tracker"):
            self.assertContains(self.client.get(reverse(route)), "正在查看：first-member · 只读")
        self.assertContains(self.client.get(reverse("dashboard")), '<span class="platform-name">first-member</span>')
        self.assertContains(self.client.get(reverse("dashboard"), {"fragment": "day-records"}), "Exercise 2")
        self.assertContains(self.client.get(reverse("records"), {"q": "Exercise", "page": 2}), "Exercise 2")
        for url in (problem, catalog_job, sync_status):
            self.assertEqual(self.client.get(url).status_code, 200)
        self.assertContains(self.client.get(reverse("contest-center-status")), "athlete2")
        self.link(self.second)
        for url in (problem, catalog_job, sync_status):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get(reverse("contest-center-status")), "athlete2")
        self.assertContains(self.client.get(reverse("records")), "Exercise 3")
        self.link(None)
        self.assertContains(self.client.get(reverse("records")), "Exercise 1")
        self.assertEqual(list(LogEntry.objects.filter(user=self.admin).order_by("pk").values_list(
            "object_id", "change_message")), [(str(self.first.pk), "关联成员"), (str(self.second.pk), "关联成员"),
                                               (str(self.second.pk), "解除成员关联")])

    def test_read_only_pages_and_writes(self):
        self.link(self.first)
        account = self.accounts[self.first.pk]
        for route, controls in (("dashboard", ["data-sync-button", "data-sync-all"]), ("tracker", ["刷新目录", "同步账号"]),
                                ("contest-center", ["提交核验", "刷新日程"]),
                                ("accounts", ["data-add-account", "data-delete-account", 'name="api_secret"'])):
            page = self.client.get(reverse(route))
            for control in controls + ["private-value"]:
                self.assertNotContains(page, control)
        for name, args, data in (
            ("accounts", [], {"platform": "codeforces", "handle": "new"}),
            ("delete-account", [account.pk], {"record_count": 1}),
            ("account-session", [account.pk], {"action": "clear"}),
            ("start-sync", [account.pk], {}),
            ("start-all-sync", [], {}),
            ("contest-center-action", [], {"action": "calendar"}),
        ):
            self.assertEqual(self.client.post(reverse(name, args=args), data).status_code, 403)
        self.assertEqual(PlatformAccount.objects.count(), 3)
        self.assertEqual(Record.objects.count(), 3)
        self.assertEqual(CatalogJob.objects.count(), 1)
        self.assertFalse(SyncJob.objects.exists())
        account.refresh_from_db()
        self.assertEqual(account.encrypted_api_credentials, "private-value")
        self.assertNotContains(self.client.get(reverse("sync-status", args=[account.pk])), "private-value")
        self.client.force_login(self.first)
        self.assertNotContains(self.client.get(reverse("accounts")), "· 只读")
        self.assertEqual(self.client.post(reverse("start-sync", args=[account.pk])).status_code, 302)
        self.assertTrue(SyncJob.objects.filter(account=account).exists())

    def test_member_lifecycle_and_permissions(self):
        url = reverse("admin-member-link")
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        self.assertEqual(csrf_client.post(url, {"member": self.first.pk}).status_code, 403)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {}).status_code, 400)
        self.assertEqual(self.client.post(url, {"member": self.admin.pk}).status_code, 404)
        self.link(self.first)
        users = get_user_model().objects.filter(pk=self.first.pk)
        users.update(username="renamed")
        self.assertContains(self.client.get(reverse("dashboard")), "正在查看：renamed · 只读")
        users.update(is_active=False)
        self.assertEqual(self.client.post(url, {"member": self.first.pk}).status_code, 404)
        users.update(is_active=True)
        self.assertFalse(AdminMemberLink.objects.exists())
        self.assertContains(self.client.get(reverse("records")), "Exercise 1")
        self.link(self.first)
        delete = reverse("admin-user-delete", args=[self.first.pk])
        key = self.client.get(delete).context["confirmation"]
        self.assertRedirects(self.client.post(delete, {"confirmation": key}), reverse("admin-users"))
        self.assertFalse(AdminMemberLink.objects.exists())
        self.client.force_login(self.second)
        self.assertEqual(self.client.post(url, {"member": self.second.pk}).status_code, 403)
        self.client.logout()
        self.assertRedirects(self.client.post(url), reverse("login") + "?next=" + url)
