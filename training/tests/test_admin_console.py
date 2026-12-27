import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.admin.models import ADDITION, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.test import Client, TestCase
from django.urls import reverse

from deploy.site_updater import Host, write
from training.models import AdminMemberLink, PlatformAccount, Problem, Record, SyncJob
from .helpers import archive_submission


class AdminConsoleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_superuser("owner", password="Example-owner!928")

    def test_removed_domain_routes(self):
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(reverse("admin-console")), "/admin-console/domains/")
        for path in ("/admin-console/domains/", "/admin-console/domains/status/", "/.well-known/solvetrail-site"):
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.post("/admin-console/domains/add/").status_code, 404)

    def test_update_console_uses_login_identity_and_checked_revision(self):
        member = get_user_model().objects.create_user("sample")
        url = reverse("site-updates")
        self.assertRedirects(self.client.get(url), reverse("login") + "?next=" + url)
        self.client.force_login(member)
        for name in ("site-updates", "site-update-status", "site-update-apply"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)
        AdminMemberLink.objects.create(administrator=self.owner, member=member)
        self.client.force_login(self.owner)
        revision = "a" * 40
        with patch("training.services.site_updates.summary", return_value={
            "connected": True, "current": "b" * 40, "latest": revision,
            "schedule": {"mode": "auto", "time": "04:00"},
        }), patch("training.services.site_updates.enqueue") as enqueue:
            self.assertContains(self.client.get(url), "升级到此版本")
            self.assertEqual(self.client.get(reverse("site-update-status")).json()["latest"], revision)
            apply = reverse("site-update-apply")
            self.assertEqual(self.client.get(apply).status_code, 405)
            self.assertEqual(self.client.post(apply, {"revision": "c" * 40}).status_code, 409)
            client = Client(enforce_csrf_checks=True)
            client.force_login(self.owner)
            self.assertEqual(client.post(apply, {"revision": revision}).status_code, 403)
            self.assertRedirects(self.client.post(apply, {"revision": revision}), url)
            enqueue.assert_called_once_with("upgrade", {"revision": revision}, self.owner.pk)

    def update_host(self, *, connected=True):
        self.client.force_login(self.owner)
        host = Host(Path(self.enterContext(TemporaryDirectory())))
        (host.control / "requests").mkdir(parents=True)
        if connected:
            (host.control / "heartbeat").touch()
        self.enterContext(patch("training.services.site_updates.directory", return_value=host.control))
        return host

    def test_upgrade_history_legacy_and_pagination(self):
        host = self.update_host(connected=False)
        original = "a" * 40
        host.state = {"current": original}
        write(host.status, host.state)
        url = reverse("site-updates")
        page = self.client.get(url)
        self.assertContains(page, "未记录")
        self.assertContains(page, "尚未检测", count=2)
        routes = [{"name": "GitHub Git 直连", "ok": True, "seconds": 0.8},
                  {"name": "GitHub API 直连", "ok": False}]
        host.publish(routes=routes)
        offline = self.client.get(url)
        self.assertContains(offline, "宿主机未连接")
        self.assertContains(offline, "GitHub Git 直连：可用 · 0.8 秒")
        self.assertContains(offline, "GitHub API 直连：暂不可用")
        self.assertEqual(self.client.get(reverse("site-update-status")).json()["routes"], routes)
        for index in range(20):
            host.record_version(f"{index:040x}")
        page = self.client.get(url)
        self.assertContains(page, "下一页")
        self.assertContains(page, "<strong>当前版本</strong>", count=1)
        self.assertNotContains(page, original)
        self.assertContains(self.client.get(url, {"page": 2}), original)
        rows = self.client.get(reverse("site-update-status")).json()["history"]
        self.assertEqual(rows[-1], {"revision": original, "installed_at": None})
        self.assertEqual(rows[0]["revision"], host.state["current"])

    def test_manual_check_displays_only_requested_results(self):
        host = self.update_host()
        sha = "a" * 40
        host.state = {}
        host.publish(current=sha, latest=sha, checked="previous", message="已是最新版本。")
        url = self.client.post(reverse("site-update-check")).url
        waiting = self.client.get(url)
        self.assertContains(waiting, "等待宿主机检查")
        self.assertNotContains(waiting, "previous")
        status = reverse("site-update-status") + "?" + url.split("?")[1]

        def fetch():
            self.assertEqual(self.client.get(status).json()["check_phase"], "running")
            return sha

        with patch.object(host, "sync_android") as sync, patch.object(host, "fetch", side_effect=fetch), patch.object(host, "git"), patch.object(
                host, "api_revision", return_value=sha), patch.object(host, "upgrade") as upgrade:
            host.tick()
            sync.assert_called_once_with(apply=False)
            upgrade.assert_not_called()
        result = self.client.get(status).json()
        self.assertEqual(result["check_phase"], "done")
        self.assertEqual(result["message"], "已是最新版本。")
        self.assertEqual(len(result["routes"]), 2)
        host.publish(manual_check={}, routes=[])
        self.assertContains(self.client.get(url), "核对宿主机状态目录")

    def test_manual_android_sync_uses_host_queue_and_recovery_guard(self):
        url = reverse("site-update-android")
        host = self.update_host()
        host.state = {}
        host.publish(android_protocol=1, android={"current": "2026.12.27", "message": "安装包已发布。"})
        self.assertContains(self.client.get(reverse("site-updates")), "安装包已发布。")
        self.assertEqual(self.client.get(url).status_code, 405)
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.owner)
        self.assertEqual(secure.post(url).status_code, 403)
        self.assertEqual(self.client.post(url).status_code, 302)
        with patch.object(host, "sync_android") as sync:
            host.tick()
            sync.assert_called_once_with(apply=True)
        host.publish(recovery=True)
        self.assertEqual(self.client.post(url).status_code, 409)
        self.client.force_login(get_user_model().objects.create_user("reader"))
        self.assertEqual(self.client.post(url).status_code, 403)

    def test_update_settings_are_delivered_to_host(self):
        host = self.update_host()
        host.state = {"schedule": {"time": "04:00", "mode": "auto"}}
        write(host.status, host.state)
        payload = {"mode": "notify", "time": "06:30"}
        self.assertEqual(self.client.post(reverse("site-update-settings"), payload).status_code, 302)
        request_file, = (host.control / "requests").glob("*.json")
        self.assertEqual(json.loads(request_file.read_text())["administrator"], self.owner.pk)
        host.tick()
        response = self.client.get(reverse("site-update-status"))
        self.assertEqual(response.json()["schedule"], payload)
        (host.control / "heartbeat").unlink()
        self.assertEqual(self.client.post(reverse("site-update-check")).status_code, 503)

    def test_login_destinations(self):
        credentials = {"username": self.owner.username, "password": "Example-owner!928"}
        self.assertRedirects(self.client.post(reverse("login"), credentials), reverse("dashboard"))
        for target in ("admin-users", "admin-user-add"):
            self.client.logout()
            url = reverse(target)
            response = self.client.get(url, follow=True)
            self.assertEqual(response.context["next"], url)
            self.assertRedirects(self.client.post(reverse("login"), {
                **credentials, "next": response.context["next"],
            }), url)

    def test_retired_routes_and_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        for url in ("/admin/", "/admin/login/", "/admin/auth/user/add/", "/admin/auth/group/",
                    "/admin-console/groups/", "/admin-console/groups/new/",
                    "/admin-console/groups/1/", "/admin-console/groups/1/delete/"):
            self.assertEqual(client.get(url).status_code, 404)
            self.assertEqual(client.post(url).status_code, 404)
        self.assertEqual(client.post(reverse("admin-user-add"), {}).status_code, 403)

    def test_edit_preserves_group_membership_and_updates_direct_permissions(self):
        self.client.force_login(self.owner)
        trainee = get_user_model().objects.create_user("trainee")
        group = Group.objects.create(name="Practice")
        trainee.groups.add(group)
        perm = Permission.objects.get(content_type__app_label="auth", codename="change_user")
        url = reverse("admin-user-edit", args=[trainee.pk])
        self.assertNotContains(self.client.get(url), 'name="groups"')
        self.assertRedirects(self.client.post(url, {
            "username": "renamed", "is_active": "on", "user_permissions": [perm.pk],
        }), reverse("admin-users"))
        trainee.refresh_from_db()
        self.assertEqual(trainee.username, "renamed")
        self.assertEqual(list(trainee.groups.all()), [group])
        self.assertEqual(list(trainee.user_permissions.all()), [perm])
        self.client.force_login(trainee)
        for name in ("admin-console", "admin-users", "admin-user-add"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_user_delete_previews_records_and_blocks_running_jobs(self):
        self.client.force_login(self.owner)
        trainee = get_user_model().objects.create_user("trainee")
        account = PlatformAccount.objects.create(owner=trainee, platform="qoj", handle="sample", handle_key="sample")
        record = archive_submission(trainee, platform="qoj", key="23602")
        record.account = account
        record.save(update_fields=["account"])
        url = reverse("admin-user-delete", args=[trainee.pk])
        initial = self.client.get(url)
        self.assertContains(initial, "sample · 1 条提交")
        job = SyncJob.objects.create(account=account, status=SyncJob.Status.RUNNING)
        stale = self.client.post(url, {"confirmation": initial.context["confirmation"]})
        self.assertEqual(stale.status_code, 409)
        data = {"confirmation": stale.context["confirmation"]}
        self.assertContains(self.client.post(url, data), "任务正在执行", status_code=409)
        self.assertTrue(Record.objects.filter(pk=record.pk).exists())
        job.status = SyncJob.Status.SUCCESS
        job.save(update_fields=["status"])
        self.assertRedirects(self.client.post(url, data), reverse("admin-users"))
        self.assertFalse(PlatformAccount.objects.filter(pk=account.pk).exists())
        self.assertFalse(Record.objects.filter(pk=record.pk).exists())
        self.assertFalse(get_user_model().objects.filter(pk=trainee.pk).exists())
        self.assertTrue(LogEntry.objects.filter(object_repr="trainee", action_flag=3).exists())

    def test_dialog_create_edit_filter_delete_and_errors(self):
        self.client.force_login(self.owner)
        headers = {"X-SolveTrail-Dialog": "1"}
        users_url = reverse("admin-users")
        get_list = self.client.get(users_url, headers=headers)
        self.assertContains(get_list, 'data-console-pane="list"')
        self.assertNotContains(get_list, 'class="rail"')
        new = self.client.post(reverse("admin-user-add"), {
            "username": "practice", "password1": "Example-user!928", "password2": "Example-user!928",
        }, headers=headers)
        user = get_user_model().objects.get(username="practice")
        edit = reverse("admin-user-edit", args=[user.pk])
        self.assertRedirects(new, edit, fetch_redirect_response=False)
        invalid = self.client.post(edit, {"username": ""}, headers=headers)
        self.assertContains(invalid, 'data-console-pane="detail"')
        self.assertTrue(invalid.context["form"].errors)
        self.client.post(edit, {"username": "Renamed"}, headers=headers)
        filtered = self.client.get(users_url, {"q": "Practice"}, headers=headers)
        self.assertContains(filtered, 'data-total="2"')
        self.assertEqual(filtered.context["page_obj"].paginator.count, 0)
        url = reverse("admin-user-delete", args=[user.pk])
        stale = self.client.post(url, {}, headers=headers)
        self.assertContains(stale, "请核对当前删除范围", status_code=409)
        self.client.post(url, {"confirmation": stale.context["confirmation"]}, headers=headers)
        self.assertEqual(LogEntry.objects.filter(user=self.owner).count(), 3)
        self.assertFalse(get_user_model().objects.filter(pk=user.pk).exists())

    def test_search_user_pagination_preserves_filter(self):
        users = get_user_model()
        users.objects.bulk_create([users(username=f"runner{i:02}") for i in range(31)])
        self.client.force_login(self.owner)
        url = reverse("admin-users")
        page = self.client.get(url, {"q": "runner"})
        self.assertContains(page, "q=runner&amp;page=2")
        last = self.client.get(url, {"q": "runner", "page": 2}).context["page_obj"]
        self.assertEqual([row.username for row in last], ["runner30"])

    def test_navigation_and_permissions(self):
        url = reverse("admin-console")
        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}")
        self.client.force_login(get_user_model().objects.create_user("regular"))
        dashboard = self.client.get(reverse("dashboard"))
        self.assertNotContains(dashboard, "管理员控制台")
        self.assertContains(dashboard, f'class="profile-link" href="{reverse("profile")}"', count=2)
        self.assertContains(dashboard, f'href="{reverse("dashboard")}" aria-current="page"')
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("dashboard")), f'href="{url}"')
        page = self.client.get(url)
        self.assertContains(page, f'href="{url}" aria-current="page"')
        self.assertContains(page, "管理全部账号")
        self.assertContains(page, reverse("admin-users"))
        group_page = self.client.get(url, {"section": "groups"})
        self.assertContains(group_page, "管理全部账号")
        self.assertEqual(group_page.context["section"], "users")
        self.assertNotContains(page, "权限组")
        self.assertContains(self.client.get(url, {"section": "activity"}), "暂无管理操作")
        self.assertEqual(self.client.post(url).status_code, 405)

    def test_recent_actions_only_include_own_user_and_group_entries(self):
        self.client.force_login(self.owner)
        other = get_user_model().objects.create_user("other")
        entries = []
        for index in range(12):
            model = Group if index % 2 else get_user_model()
            entry = LogEntry.objects.create(user=self.owner, action_flag=ADDITION,
                                            content_type=ContentType.objects.get_for_model(model),
                                            object_repr=f"entry-{index}")
            entries.append(entry)
        for actor, model in ((other, Group), (self.owner, Problem)):
            LogEntry.objects.create(user=actor, action_flag=ADDITION,
                                    content_type=ContentType.objects.get_for_model(model), object_repr="excluded")
        page = self.client.get(reverse("admin-console"), {"section": "activity"})
        self.assertEqual(list(page.context["entries"]), entries[::-1][:10])
        self.assertContains(page, "entry-11")
        self.assertNotContains(page, "excluded")
