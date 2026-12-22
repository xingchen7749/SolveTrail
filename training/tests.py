import re
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from io import StringIO
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from threading import Barrier
from unittest.mock import Mock, patch

from django.contrib.admin.models import ADDITION, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, connections, transaction
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from .archive import archive_entry, build_entry, lock_owner
from .forms import RegisterForm
from .models import AdminMemberLink, CatalogJob, CatalogProblem, Platform, PlatformAccount, Problem, Record, SyncJob
from .platforms import InputError, from_url, resolve_problem
from .sync import SYNC_PLATFORMS, claim_next, enqueue, expire_stale_jobs, run_job
from .sync_adapters.codeforces import CodeforcesClient
from .sync_adapters.common import SyncError


@transaction.atomic
def archive_synced_entry(owner, entry):
    lock_owner(owner)
    return archive_entry(owner, entry, entry.ref.platform)


def submission(pk, verdict="OK", index="A"):
    return {
        "id": pk, "verdict": verdict, "creationTimeSeconds": 1767240000,
        "problem": {"contestId": 2269, "index": index, "name": "Sample problem"},
    }


class PlatformTests(SimpleTestCase):
    def test_normalizes_supported_links(self):
        examples = [
            ("https://codeforces.com/problemset/problem/2269/a", "codeforces", "2269:A"),
            ("https://codeforces.com/gym/105979/problem/C1", "codeforces", "105979:C1"),
            ("https://codeforces.com/contest/921/problem/01", "codeforces", "921:01"),
            ("https://atcoder.jp/contests/abc001/tasks/abc001_1?lang=en", "atcoder", "abc001_1"),
            ("https://atcoder.jp/contests/joi2011ho/tasks/joi2011ho1", "atcoder", "joi2011ho1"),
            ("https://www.luogu.com.cn/problem/p1001", "luogu", "P1001"),
            ("https://ac.nowcoder.com/acm/contest/1123/A", "nowcoder", "1123:a"),
            ("https://ac.nowcoder.com/acm/problem/15553", "nowcoder", "15553"),
            ("https://leetcode.cn/problems/two-sum/description/", "leetcode-cn", "two-sum"),
            ("https://leetcode.com/problems/two-sum/", "leetcode", "two-sum"),
            ("https://qoj.ac/problem/23602", "qoj", "23602"),
        ]
        for link, platform, key in examples:
            with self.subTest(link=link):
                ref = from_url(link)
                self.assertEqual((ref.platform, ref.key, ref.original_url), (platform, key, link))
                self.assertEqual(from_url(ref.url).key, key)

    def test_rejects_other_hosts_and_mismatched_key(self):
        for link in ("https://codeforces.com.example.org/contest/1/problem/A",
                     "https://user@codeforces.com/contest/1/problem/A", "javascript:alert(1)"):
            with self.subTest(link=link), self.assertRaises(InputError):
                from_url(link)
        with self.assertRaises(InputError):
            resolve_problem("leetcode", "two-sum", "https://leetcode.cn/problems/two-sum/")
        with self.assertRaises(InputError):
            resolve_problem("codeforces", "2269B", "https://codeforces.com/contest/2269/problem/A")

    @patch("training.sync_adapters.codeforces.urlopen")
    @patch("training.sync_adapters.codeforces.time.sleep")
    @patch("training.sync_adapters.codeforces.time.monotonic", side_effect=[10.0, 10.0, 11.0, 12.1])
    def test_rate_limit_and_error_mapping(self, clock, sleep, open_url):
        body = open_url.return_value.__enter__.return_value
        body.read.side_effect = [b'{"status":"OK","result":[]}', b'{"status":"OK","result":[]}']
        client = CodeforcesClient()
        self.assertEqual(client.submissions("sample", 1, 500), [])
        self.assertEqual(client.submissions("sample", 500, 500), [])
        self.assertAlmostEqual(sleep.call_args.args[0], 1.1)
        with self.assertRaisesMessage(SyncError, "过于频繁"):
            client.read_response({"status": "FAILED", "comment": "Call limit exceeded"})
        with self.assertRaisesMessage(SyncError, "未找到"):
            client.read_response({"status": "FAILED", "comment": "handle not found"})


class RegistrationTests(TestCase):
    password = "Example-only-passphrase!237"

    def test_registration_entry_and_account_isolation(self):
        owner = get_user_model().objects.create_user(username="TrailUser")
        record, _ = archive_synced_entry(owner, build_entry(platform="qoj", key="23602"))
        client = Client(enforce_csrf_checks=True)
        login_url = reverse("login")
        register_url = reverse("register")
        dashboard_url = reverse("dashboard")

        self.assertContains(client.get(login_url), f'href="{register_url}">立即注册</a>')
        self.assertContains(client.get(register_url), f'href="{login_url}">返回登录</a>')
        self.assertEqual(get_user_model().objects.count(), 1)

        # A case variant of an existing username is a distinct account.
        response = client.post(register_url, {
            "username": "trailuser", "password1": self.password, "password2": self.password,
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
            "is_staff": "on", "is_superuser": "on",
        }, follow=True)
        self.assertRedirects(response, dashboard_url)
        self.assertContains(response, "训练总览")
        user = get_user_model().objects.get(username="trailuser")
        self.assertTrue(user.check_password(self.password))
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(response.wsgi_request.user.pk, user.pk)
        self.assertEqual(response.context["record_total"], 0)
        self.assertEqual(client.get(reverse("problem", args=[record.problem_id])).status_code, 404)
        self.assertRedirects(client.get(register_url), dashboard_url)
        self.assertRedirects(client.post(register_url, {
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }), dashboard_url)

        self.assertRedirects(client.post(reverse("logout"), {
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }), login_url)
        self.assertRedirects(client.post(login_url, {
            "username": user.username, "password": self.password,
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }), dashboard_url)

    def test_invalid_registration_shows_field_errors_without_echoing_passwords(self):
        get_user_model().objects.create_user(username="existing")
        cases = (
            ("existing", self.password, self.password, "username", "unique"),
            ("new", self.password, "A-different-password!726", "password2", "password_mismatch"),
            ("new", "123456", "123456", "password2", "password_too_short"),
        )
        for username, password1, password2, field, code in cases:
            with self.subTest(code=code):
                response = self.client.post(reverse("register"), {
                    "username": username, "password1": password1, "password2": password2,
                })
                self.assertEqual(response.status_code, 200)
                form = response.context["form"]
                self.assertTrue(form.has_error(field, code))
                self.assertContains(response, str(form.errors[field][0]))
                self.assertContains(response, f'value="{username}"')
                self.assertNotContains(response, f'value="{password1}"')
                self.assertNotContains(response, f'value="{password2}"')
                self.assertEqual(get_user_model().objects.count(), 1)
                self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_registration_requires_csrf_token(self):
        response = Client(enforce_csrf_checks=True).post(reverse("register"), {
            "username": "new", "password1": self.password, "password2": self.password,
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(get_user_model().objects.exists())


class UserAdminTests(TestCase):
    def test_bootstrap_admin_can_log_in_and_keeps_changed_password(self):
        users = get_user_model().objects
        call_command("init_local_admin", stdout=StringIO())
        call_command("init_local_admin", stdout=StringIO())
        self.assertEqual(users.filter(is_superuser=True).count(), 1)
        admin = users.get(username="admin")
        self.assertRedirects(self.client.post(reverse("login"), {
            "username": "admin", "password": "admin123", "next": reverse("dashboard"),
        }), reverse("dashboard"))
        self.assertEqual(self.client.get(reverse("admin-users")).status_code, 200)

        change = reverse("admin-user-edit", args=[admin.pk])
        self.assertRedirects(self.client.post(change, {
            "username": "owner",
        }), reverse("admin-users"))
        password_url = reverse("admin-user-password", args=[admin.pk])
        self.assertNotIn("usable_password", self.client.get(password_url).context["form"].fields)
        self.assertEqual(self.client.post(password_url, {
            "usable_password": "false", "unset-password": "1",
        }).status_code, 200)
        admin.refresh_from_db()
        self.assertTrue(admin.check_password("admin123"))
        self.assertRedirects(self.client.post(password_url, {
            "new_password1": "Changed-example!257", "new_password2": "Changed-example!257",
        }), change)
        self.assertEqual(self.client.get(reverse("admin-console")).status_code, 200)
        call_command("init_local_admin", stdout=StringIO())
        admin.refresh_from_db()
        self.assertEqual(admin.username, "owner")
        self.assertFalse(users.filter(username="admin").exists())
        self.assertEqual(users.filter(is_superuser=True).count(), 1)
        self.client.logout()
        self.assertFalse(self.client.login(username="admin", password="admin123"))
        self.assertFalse(self.client.login(username="owner", password="admin123"))
        self.assertTrue(self.client.login(username="owner", password="Changed-example!257"))
        self.assertEqual(self.client.get(reverse("admin-console")).status_code, 200)

    def test_bootstrap_skips_existing_superuser(self):
        users = get_user_model().objects
        users.create_superuser("site-owner")
        call_command("init_local_admin", stdout=StringIO())
        self.assertFalse(users.filter(username="admin").exists())

    def test_bootstrap_stops_on_conflicting_user(self):
        user = get_user_model().objects.create_user("admin", password="Existing-example!257")
        with self.assertRaisesMessage(CommandError, "admin 已被普通账号占用"):
            call_command("init_local_admin")
        user.refresh_from_db()
        self.assertFalse(user.is_superuser)
        self.assertFalse(user.is_staff)
        self.assertTrue(user.check_password("Existing-example!257"))

    def test_database_protects_single_admin_for_commands_and_bulk_writes(self):
        users = get_user_model().objects
        admin = users.create_superuser("owner")
        regular = users.create_user("regular")
        with self.assertRaises(IntegrityError), transaction.atomic():
            call_command("createsuperuser", username="another", email="", interactive=False, verbosity=0)
        for pk, changes in (
            (regular.pk, {"is_staff": True}),
            (regular.pk, {"is_superuser": True, "is_staff": True}),
            (admin.pk, {"is_staff": False, "is_superuser": False}),
            (admin.pk, {"is_active": False}),
        ):
            with self.subTest(changes=changes), self.assertRaises(IntegrityError), transaction.atomic():
                users.filter(pk=pk).update(**changes)
        with self.assertRaises(IntegrityError), transaction.atomic():
            users.all().delete()
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("TRUNCATE auth_user CASCADE")
        self.assertEqual(users.count(), 2)
        self.assertEqual(users.get(is_superuser=True).pk, admin.pk)

    def test_admin_cannot_delete_owner_or_grant_privileges_through_forms(self):
        users = get_user_model().objects
        owner = users.create_superuser("owner")
        regular = users.create_user("regular")
        self.client.force_login(owner)
        for user in (owner, regular):
            change = reverse("admin-user-edit", args=[user.pk])
            form = self.client.get(change).context["form"]
            self.assertNotIn("is_staff", form.fields)
            self.assertNotIn("is_superuser", form.fields)
            self.assertEqual("is_active" in form.fields, user == regular)
        self.assertEqual(self.client.post(change, {
            "username": regular.username, "is_staff": "on", "is_superuser": "on", "is_active": "on",
        }).status_code, 302)
        self.assertEqual(self.client.post(reverse("admin-user-delete", args=[owner.pk]), {
            "post": "yes",
        }).status_code, 403)
        self.assertEqual(self.client.post(reverse("admin-users"), {
            "action": "delete_selected", "_selected_action": [owner.pk, regular.pk], "post": "yes",
        }).status_code, 405)
        regular.refresh_from_db()
        self.assertFalse(regular.is_staff or regular.is_superuser)
        self.assertEqual(users.get(is_superuser=True).pk, owner.pk)

    def test_user_management_requires_owner(self):
        url = reverse("admin-users")
        login = f"{reverse('login')}?next={url}"
        self.assertRedirects(self.client.get(url), login)
        self.client.force_login(get_user_model().objects.create_user("trainee"))
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_admin_can_manage_login_and_preserve_training_records(self):
        users = get_user_model().objects
        admin = users.create_superuser("site-owner", password="Example-only-owner!384")
        self.assertRedirects(self.client.post(reverse("login"), {
            "username": admin.username, "password": "Example-only-owner!384",
            "next": reverse("dashboard"),
        }), reverse("dashboard"))
        password = "Example-only-passphrase!237"
        self.assertEqual(self.client.post(reverse("admin-user-add"), {
            "username": "trainee",
            "password1": password, "password2": password,
        }).status_code, 302)
        trainee = users.get(username="trainee")
        self.assertFalse(trainee.is_staff)
        self.assertFalse(trainee.is_superuser)
        learner = Client()
        self.assertTrue(learner.login(username=trainee.username, password=password))
        record, _ = archive_synced_entry(trainee, build_entry(platform="qoj", key="23602"))
        detail = reverse("problem", args=[record.problem_id])
        self.assertEqual(self.client.get(detail).status_code, 404)

        new_password = "Replacement-example!583"
        change = reverse("admin-user-edit", args=[trainee.pk])
        self.assertRedirects(self.client.post(reverse("admin-user-password", args=[trainee.pk]), {
            "new_password1": new_password, "new_password2": new_password,
        }), change)
        self.assertFalse(learner.login(username=trainee.username, password=password))
        self.assertTrue(learner.login(username=trainee.username, password=new_password))

        fields = {"username": trainee.username}
        self.assertEqual(self.client.post(change, fields).status_code, 302)
        self.assertFalse(learner.login(username=trainee.username, password=new_password))
        self.assertEqual(self.client.post(change, {**fields, "is_active": "on"}).status_code, 302)
        self.assertTrue(learner.login(username=trainee.username, password=new_password))
        self.assertEqual(learner.get(detail).status_code, 200)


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
        with patch("training.site_updates.summary", return_value={
            "connected": True, "current": "b" * 40, "latest": revision,
            "schedule": {"mode": "auto", "time": "04:00"},
        }), patch("training.site_updates.enqueue") as enqueue:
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

    def test_upgrade_history_legacy_and_pagination(self):
        from deploy.site_updater import Host, write
        self.client.force_login(self.owner)
        with TemporaryDirectory() as tmp:
            host = Host(Path(tmp))
            host.control.mkdir()
            original = "a" * 40
            host.state = {"current": original}
            write(host.status, host.state)
            with patch("training.site_updates.directory", return_value=host.control):
                url = reverse("site-updates")
                self.assertContains(self.client.get(url), "未记录")
                self.assertContains(self.client.get(url), "尚未检测", count=2)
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
        from deploy.site_updater import Host
        self.client.force_login(self.owner)
        with TemporaryDirectory() as tmp:
            host = Host(Path(tmp))
            (host.control / "requests").mkdir(parents=True)
            (host.control / "heartbeat").touch()
            sha = "a" * 40
            host.state = {}
            host.publish(current=sha, latest=sha, checked="previous", message="已是最新版本。")
            with patch("training.site_updates.directory", return_value=host.control):
                url = self.client.post(reverse("site-update-check")).url
                self.assertContains(self.client.get(url), "等待宿主机检查")
                self.assertNotContains(self.client.get(url), "previous")
                status = reverse("site-update-status") + "?" + url.split("?")[1]

                def fetch():
                    self.assertEqual(self.client.get(status).json()["check_phase"], "running")
                    return sha

                with patch.object(host, "fetch", side_effect=fetch), patch.object(host, "git"), patch.object(
                        host, "api_revision", return_value=sha), patch.object(host, "upgrade") as upgrade:
                    host.tick()
                    upgrade.assert_not_called()
                result = self.client.get(status).json()
                self.assertEqual(result["check_phase"], "done")
                self.assertEqual(result["message"], "已是最新版本。")
                self.assertEqual(len(result["routes"]), 2)
                host.publish(manual_check={}, routes=[])
                self.assertContains(self.client.get(url), "核对宿主机状态目录")

    def test_update_settings_are_delivered_to_host(self):
        from deploy.site_updater import Host, write
        self.client.force_login(self.owner)
        with TemporaryDirectory() as tmp:
            host = Host(Path(tmp))
            (host.control / "requests").mkdir(parents=True)
            host.state = {"schedule": {"time": "04:00", "mode": "auto"}}
            write(host.status, host.state)
            (host.control / "heartbeat").touch()
            with patch("training.site_updates.directory", return_value=host.control):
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
        record, _ = archive_synced_entry(trainee, build_entry(platform="qoj", key="23602"))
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


class RegistrationConcurrencyTests(TransactionTestCase):
    def test_concurrent_registrations_show_duplicate_username_error(self):
        ready_to_save = Barrier(2, timeout=10)
        save = RegisterForm.save

        def save_together(form):
            ready_to_save.wait()
            return save(form)

        def register():
            try:
                return Client().post(reverse("register"), {
                    "username": "same-user",
                    "password1": RegistrationTests.password,
                    "password2": RegistrationTests.password,
                })
            finally:
                connections.close_all()

        with patch.object(RegisterForm, "save", save_together), ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(register)
            second = executor.submit(register)
            rejected, created = sorted((first.result(), second.result()), key=lambda response: response.status_code)

        self.assertEqual(get_user_model().objects.filter(username="same-user").count(), 1)
        self.assertRedirects(created, reverse("dashboard"), fetch_redirect_response=False)
        self.assertContains(rejected, "该用户名已被使用")


class TrainingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="trail", password="example-only-LongPassword")
        cls.other = get_user_model().objects.create_user(username="other")
        cls.account = PlatformAccount.objects.create(
            owner=cls.owner, platform=Platform.CODEFORCES, handle="sample", handle_key="sample",
        )

    def setUp(self):
        self.client.force_login(self.owner)

    def test_removed_record_entry_points(self):
        for page in ("dashboard", "records"):
            response = self.client.get(reverse(page))
            self.assertNotContains(response, "/records/new/")
            self.assertNotContains(response, "/imports/")
        for path in ("/records/new/", "/imports/", "/imports/template.csv", "/imports/1/", "/imports/1/confirm/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
                self.assertEqual(self.client.post(path).status_code, 404)

    def test_dashboard_orders_heatmap_records_and_sync_top_to_bottom(self):
        content = self.client.get(reverse("dashboard")).content.decode()
        self.assertLess(content.index("平台分布"), content.index('id="rating-title"'))
        self.assertLess(content.index('id="rating-title"'), content.index("刷题热力图"))
        self.assertLess(content.index("刷题热力图"), content.index('id="day-records"'))
        self.assertLess(content.index('id="day-records"'), content.index("平台同步"))

    def test_dashboard_total_card_uses_owner_username(self):
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["total"], 0)
        self.assertEqual(response.context["record_total"], 0)
        self.assertEqual(response.context["total_stats"], {
            "label": "trail",
            "submissions": 0,
            "accepted": 0,
            "solved": 0,
            "ratio": "0.0%",
            "is_total": True,
        })
        self.assertNotContains(response, "累计过题")
        self.assertNotContains(response, "<dt>归档记录</dt>")
        content = response.content.decode()
        self.assertNotIn('class="training-summary"', content)
        self.assertLess(content.index("平台分布"), content.index('<span class="platform-name">trail</span>'))
        self.assertContains(response, '<span class="platform-name">trail</span>')

    def test_dashboard_sync_card_uses_compact_layout(self):
        SyncJob.objects.create(
            account=self.account, status=SyncJob.Status.SUCCESS,
            fetched=103, imported=103, skipped=2,
        )
        content = self.client.get(reverse("dashboard")).content.decode()
        self.assertLess(content.index('class="sync-platform"'), content.index('class="sync-handle"'))
        self.assertLess(content.index('class="sync-handle"'), content.index("data-sync-label"))
        self.assertNotIn('class="sync-stats"', content)
        self.assertNotIn("data-sync-read", content)
        self.assertNotIn("data-sync-imported", content)
        self.assertIn("跳过 2", content)

    def test_dashboard_sync_cards_show_all_bound_platforms_in_order(self):
        for value in SYNC_PLATFORMS:
            if value == Platform.CODEFORCES:
                continue
            PlatformAccount.objects.create(
                owner=self.owner, platform=value,
                handle=f"user-{value}", handle_key=f"user-{value}",
            )
        response = self.client.get(reverse("dashboard"))
        rows = response.context["accounts"]
        expected = [value for value, _ in Platform.choices if value in SYNC_PLATFORMS]
        self.assertEqual([row["account"].platform for row in rows], expected)
        self.assertEqual(len(rows), len(expected))
        for row in rows:
            self.assertContains(response, row["account"].handle)

    def test_dashboard_sync_actions_start_without_leaving_page(self):
        content = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn("data-sync-form", content)
        self.assertIn(f'data-status-url="{reverse("sync-status", args=[self.account.pk])}"', content)
        self.assertNotIn("data-sync-url", content)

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

    def test_dashboard_shows_sync_all_button(self):
        response = self.client.get(reverse("dashboard"))
        content = response.content.decode()
        self.assertIn("data-sync-all", content)
        self.assertIn(f'action="{reverse("start-all-sync")}"', content)
        self.assertIn("全部同步", content)

    def test_start_all_sync_fetch_enqueues_bound_accounts(self):
        PlatformAccount.objects.create(
            owner=self.owner, platform=Platform.ATCODER, handle="atcoder-user", handle_key="atcoder-user",
        )
        url = reverse("start-all-sync")
        response = self.client.post(url, headers={"X-Requested-With": "fetch"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {
            "message": "已发起 2 个账号的同步。", "started": 2, "reused": 0, "errors": [],
        })
        self.assertEqual(SyncJob.objects.count(), 2)
        again = self.client.post(url, headers={"X-Requested-With": "fetch"})
        self.assertEqual(again.status_code, 202)
        self.assertEqual(again.json(), {
            "message": "没有新发起的同步。2 个账号已有任务在运行。", "started": 0, "reused": 2, "errors": [],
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

    def test_same_problem_multiple_accounts_counts_once_and_filters(self):
        for handle in ["sample", "second"]:
            archive_synced_entry(self.owner, build_entry(platform="codeforces", key="2269A", handle=handle))
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["total"], 1)
        self.assertEqual(response.context["total_stats"], {
            "label": "trail",
            "submissions": 2,
            "accepted": 2,
            "solved": 1,
            "ratio": "100.0%",
            "is_total": True,
        })
        self.assertEqual(response.context["platform_stats"], [{
            "platform": "codeforces",
            "label": "Codeforces",
            "submissions": 2,
            "accepted": 2,
            "solved": 1,
            "ratio": "100.0%",
        }])
        filtered = self.client.get(reverse("records"), {"platform": "codeforces", "account": self.account.pk, "verdict": "AC"})
        self.assertEqual(len(filtered.context["entries"]), 1)
        self.assertEqual(Record.objects.count(), 2)

    def test_dashboard_platform_distribution_shows_bound_platforms_only(self):
        PlatformAccount.objects.create(owner=self.owner, platform=Platform.QOJ, handle="qoj-user")
        problem_a = Problem.objects.create(platform=Platform.CODEFORCES, key="900A")
        problem_b = Problem.objects.create(platform=Platform.CODEFORCES, key="900B")
        problem_c = Problem.objects.create(platform=Platform.CODEFORCES, key="900C")
        for identity, problem, verdict in [
            ("cf-1", problem_a, "AC"),
            ("cf-2", problem_a, "AC"),
            ("cf-3", problem_b, "WA"),
            ("cf-4", problem_c, "AC"),
        ]:
            Record.objects.create(
                owner=self.owner, account=self.account, problem=problem,
                verdict=verdict, identity=identity, submitted_at=timezone.now(),
            )
        luogu = Problem.objects.create(platform=Platform.LUOGU, key="P1001")
        Record.objects.create(
            owner=self.owner, problem=luogu, verdict="AC",
            identity="luogu-1", submitted_at=timezone.now(),
        )

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.context["total_stats"], {
            "label": "trail",
            "submissions": 5,
            "accepted": 4,
            "solved": 3,
            "ratio": "80.0%",
            "is_total": True,
        })
        stats = response.context["platform_stats"]
        self.assertEqual(
            [row["platform"] for row in stats],
            [Platform.CODEFORCES, Platform.QOJ],
        )
        self.assertEqual(stats[0], {
            "platform": "codeforces",
            "label": "Codeforces",
            "submissions": 4,
            "accepted": 3,
            "solved": 2,
            "ratio": "75.0%",
        })
        self.assertEqual(stats[1], {
            "platform": "qoj",
            "label": "QOJ",
            "submissions": 0,
            "accepted": 0,
            "solved": 0,
            "ratio": "0.0%",
        })
        self.assertContains(response, 'class="platform-stat"', count=2)
        self.assertContains(response, "platform-stat-total", count=1)
        content = response.content.decode()
        self.assertLess(content.index("平台分布"), content.index('<span class="platform-name">trail</span>'))
        self.assertLess(content.index('<span class="platform-name">trail</span>'), content.index("Codeforces"))
        self.assertLess(content.index("Codeforces"), content.index("QOJ"))

    def test_dashboard_platform_distribution_empty_without_accounts(self):
        user = get_user_model().objects.create_user("no-accounts")
        self.client.force_login(user)

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.context["platform_stats"], [])
        self.assertEqual(response.context["total_stats"]["label"], "no-accounts")
        self.assertEqual(response.context["total_stats"]["submissions"], 0)
        self.assertContains(response, "尚未绑定平台账号。")
        self.assertNotContains(response, "总计")

    def test_records_paginate_filtered_days_with_undated_group_last(self):
        url = reverse("records")
        for day in range(1, 9):
            archive_synced_entry(self.owner, build_entry(
                platform="qoj", key="23602", submitted_at=f"2028-03-{day:02d}T00:00:00+08:00",
            ))
        archive_synced_entry(self.owner, build_entry(
            platform="qoj", key="23602", verdict="WA", submitted_at="2028-03-02T15:59:00Z",
        ))
        archive_synced_entry(self.owner, build_entry(platform="qoj", key="23603"))
        for owner, platform, key in [(self.other, "qoj", "99999"), (self.owner, "luogu", "P1001")]:
            archive_synced_entry(owner, build_entry(platform=platform, key=key, submitted_at="2028-03-02T16:00:00Z"))

        first = self.client.get(url, {"platform": "qoj"})
        self.assertEqual(list(first.context["page_obj"]), [date(2028, 3, n) for n in range(8, 1, -1)])
        self.assertEqual([r.verdict for r in first.context["entries"]][-2:], ["WA", "AC"])
        self.assertContains(first, '<section class="panel record-day">', count=7)
        self.assertContains(first, "2 条", count=1)
        self.assertContains(first, "platform=qoj&amp;page=2")
        self.assertNotContains(first, "日期未知")
        self.assertNotContains(first, "99999")
        self.assertNotContains(first, "P1001")

        second = self.client.get(url, {"platform": "qoj", "page": 2})
        self.assertEqual(list(second.context["page_obj"]), [date(2028, 3, 1), None])
        self.assertContains(second, '<section class="panel record-day">', count=2)
        self.assertContains(second, "日期未知")
        self.assertContains(self.client.get(url, {"platform": "qoj", "verdict": "RE"}), "暂无符合条件的记录")

    def test_record_search_filters_before_pagination_and_counts_submissions(self):
        url = reverse("records")
        for day in range(1, 9):
            archive_synced_entry(self.owner, build_entry(
                platform="luogu", key="P1001", title="Sum Pair", handle="Practice",
                submitted_at=f"2028-03-{day:02d}T12:30:00+08:00",
            ))
        archive_synced_entry(self.owner, build_entry(platform="luogu", key="P1001", verdict="WA"))
        archive_synced_entry(self.other, build_entry(platform="luogu", key="P1002", title="Secret Pair", handle="Private"))
        archive_synced_entry(self.owner, build_entry(platform="qoj", key="23602"))
        for term, count in [("PAIR", 9), ("p1001", 9), ("洛谷", 9), ("LuOgU", 9), ("practice", 8)]:
            with self.subTest(term=term):
                response = self.client.get(url, {"q": term, "page": 2})
                self.assertEqual(len(response.context["entries"]), count - 7)
                self.assertContains(response, "2028年3月1日")
                self.assertNotContains(response, "Secret Pair")
                self.assertNotContains(response, "23602")
        filtered = self.client.get(url, {"q": "sum", "platform": "luogu", "account": "unassigned", "verdict": "WA"})
        self.assertContains(filtered, "<small>1 条</small>")
        self.assertContains(filtered, "日期未知")
        self.assertNotContains(filtered, "更多筛选")
        self.assertContains(filtered, '<option value="unassigned" selected>未关联</option>', html=True)
        self.assertContains(self.client.get(url, {"q": "private"}), "暂无符合条件的记录。")
        page = self.client.get(url)
        self.assertNotContains(page, "历史提交记录")
        self.assertNotContains(page, "共 10 条")
        other_account = PlatformAccount.objects.get(owner=self.other)
        self.assertEqual(self.client.get(url, {"q": "pair", "account": other_account.pk}).status_code, 404)

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 5, 31))
    def test_dashboard_heatmap_uses_local_dates_and_distinct_problems(self, localdate):
        for key, stamp, handle, verdict in [
            ("B", "2027-05-31T15:59:00Z", "sample", "AC"),
            ("C", "2027-05-31T16:00:00Z", "sample", "AC"),
            ("D", "2027-11-30T15:59:00Z", "sample", "AC"),
            ("E", "2027-11-30T16:00:00Z", "sample", "AC"),
            ("A", "2028-02-29T15:59:00Z", "sample", "AC"),
            ("A", "2028-02-29T16:00:00Z", "sample", "AC"),
            ("A", "2028-02-29T17:00:00Z", "second", "AC"),
            ("F", "2028-02-29T18:00:00Z", "sample", "WA"),
            ("G", "2028-05-31T15:59:00Z", "sample", "AC"),
            ("H", "2028-05-31T16:00:00Z", "sample", "AC"),
            ("I", "", "sample", "AC"),
        ]:
            archive_synced_entry(self.owner, build_entry(
                platform="codeforces", key=f"2269{key}", handle=handle, verdict=verdict, submitted_at=stamp,
            ))
        canonical = Problem.objects.get(platform=Platform.CODEFORCES, key="2269:A")
        alias = Problem.objects.create(platform=Platform.VJUDGE, key="CodeForces-2269A", canonical=canonical)
        Record.objects.create(owner=self.owner, problem=alias, identity="alias", verdict="AC",
                              submitted_at=datetime.fromisoformat("2028-02-29T19:00:00Z"))
        archive_synced_entry(self.other, build_entry(
            platform="codeforces", key="2269J", submitted_at="2028-02-29T20:00:00Z",
        ))

        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["total"], 8)
        self.assertContains(response, "刷题热力图")
        self.assertNotContains(response, "最近 7 天过题")
        heatmap = response.context["heatmap"]
        self.assertEqual(heatmap["selected"]["months"], 12)
        expected = [(date(2028, 3, 1), 2, 5), (date(2027, 12, 1), 3, 7), (date(2027, 6, 1), 5, 9)]
        for period, (start, solved, archived) in zip(heatmap["periods"], expected, strict=True):
            with self.subTest(months=period["months"]):
                self.assertEqual((period["start"], period["solved"], period["archived"]), (start, solved, archived))
                self.assertEqual(period["first_month"], start.month)
                self.assertEqual(period["first_week"] + period["week_count"], len(heatmap["weeks"]))
                week = heatmap["weeks"][period["first_week"]]
                self.assertEqual(week["days"][start.weekday()]["date"], start)
        days = {cell["date"]: cell for week in heatmap["weeks"] for cell in week["days"] if cell}
        self.assertEqual((min(days), max(days)), (date(2027, 6, 1), date(2028, 5, 31)))
        march_first = days[date(2028, 3, 1)]
        self.assertEqual((march_first["solved"], march_first["archived"], march_first["level"]), (1, 4, 1))
        self.assertEqual(heatmap["focus_date"], date(2028, 5, 31))
        for week in heatmap["weeks"]:
            self.assertEqual(len(week["days"]), 7)
            for row, day in enumerate(week["days"]):
                if day:
                    self.assertEqual(day["date"].weekday(), row)

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 2, 29))
    def test_dashboard_heatmap_renders_all_dates_with_empty_history(self, localdate):
        response = self.client.get(reverse("dashboard"))
        heatmap = response.context["heatmap"]
        annual = heatmap["selected"]
        days = [cell for week in heatmap["weeks"] for cell in week["days"] if cell]
        self.assertEqual((annual["solved"], annual["archived"]), (0, 0))
        self.assertEqual((days[0]["date"], days[-1]["date"], len(days)), (date(2027, 3, 1), date(2028, 2, 29), 366))
        self.assertTrue(all(day["level"] == 0 for day in days))
        rendered_dates = re.findall(rb'data-activity-date="([\d-]+)"', response.content)
        self.assertEqual(rendered_dates, [day["date"].isoformat().encode() for day in days])
        self.assertContains(response, 'aria-label="2028-02-29 星期二 · AC 0 题 · 归档 0 条"')
        self.assertContains(response, 'data-activity-tooltip aria-hidden="true" hidden')
        self.assertContains(response, '<form class="activity-scroll" method="get" action="/" data-activity-scroll>')
        self.assertNotContains(response, 'action="/#day-records"')

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 5, 31))
    def test_dashboard_heatmap_restricts_initial_calendar_to_requested_range(self, localdate):
        response = self.client.get(reverse("dashboard"), {"range": "3", "date": "2028-02-29"})
        heatmap = response.context["heatmap"]
        self.assertEqual(heatmap["selected"]["start"], date(2028, 3, 1))
        self.assertContains(response, 'class="activity-week" hidden', count=heatmap["selected"]["first_week"])
        self.assertContains(response, 'data-activity-date="2028-02-29" tabindex="-1" disabled aria-pressed="true"', count=1)
        self.assertContains(response, 'data-activity-date="2028-05-31" tabindex="0" aria-pressed="false"', count=1)
        self.assertContains(response, 'name="range" value="3"', count=1)
        self.assertContains(response, 'class="activity-month" data-month="3" aria-hidden="true">3月</span>')

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 3, 1))
    def test_dashboard_day_records_filter_and_paginate_all_dated_verdicts(self, localdate):
        dashboard = reverse("dashboard")
        today = []
        for minute in range(7):
            entry = build_entry(
                platform="codeforces", key="2269A", verdict="WA" if minute == 6 else "AC",
                submitted_at=f"2028-02-29T16:{minute:02d}:00Z",
            )
            today.append(archive_synced_entry(self.owner, entry)[0])
        previous = archive_synced_entry(self.owner, build_entry(
            platform="codeforces", key="2269B", submitted_at="2028-02-29T15:59:59Z",
        ))[0]
        for owner, key, stamp in [
            (self.owner, "2269C", "2028-03-01T16:00:00Z"),
            (self.owner, "2269D", ""),
            (self.other, "2269E", "2028-02-29T16:00:00Z"),
        ]:
            archive_synced_entry(owner, build_entry(platform="codeforces", key=key, submitted_at=stamp))

        response = self.client.get(dashboard)
        page = response.context["page_obj"]
        self.assertEqual(page.paginator.count, 7)
        self.assertEqual([row.pk for row in page], [row.pk for row in reversed(today[1:])])
        self.assertEqual(page[0].verdict, "WA")
        self.assertContains(response, 'data-day-records-content="2028-03-01"')
        self.assertContains(response, "今日记录")
        self.assertContains(response, '?date=2028-03-01&amp;range=12&amp;page=2#day-records')

        second = self.client.get(dashboard, {
            "date": "2028-03-01", "range": "3", "page": 2, "fragment": "day-records",
        })
        self.assertEqual([row.pk for row in second.context["page_obj"]], [today[0].pk])
        self.assertContains(second, '?date=2028-03-01&amp;range=3&amp;page=1#day-records')
        self.assertNotContains(second, "刷题热力图")
        self.assertNotContains(second, "fragment=day-records")

        historical = self.client.get(dashboard, {"date": "2028-02-29", "range": "6"})
        self.assertEqual([row.pk for row in historical.context["page_obj"]], [previous.pk])
        self.assertEqual(historical.context["heatmap"]["selected"]["months"], 6)
        self.assertContains(historical, 'data-day-records-content="2028-02-29"')
        self.assertContains(historical, "当日记录")

        archived = self.client.get(reverse("records"))
        self.assertContains(archived, "日期未知")
        self.assertEqual(list(archived.context["page_obj"]), [date(2028, 3, 2), date(2028, 3, 1), date(2028, 2, 29), None])

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 3, 1))
    def test_dashboard_day_records_invalid_dates_empty_state_and_login(self, localdate):
        dashboard = reverse("dashboard")
        for value in ("bad", "2028-2-29", "2028-02-30", "2028-03-02", "2027-03-01"):
            with self.subTest(value=value):
                response = self.client.get(dashboard, {"date": value, "fragment": "day-records"})
                self.assertContains(response, 'data-day-records-content="2028-03-01"')

        empty = self.client.get(dashboard, {"date": "2028-02-28", "range": "1"})
        self.assertContains(empty, "当天暂无归档记录。")
        self.assertEqual(empty.context["page_obj"].paginator.count, 0)
        self.assertEqual(empty.context["heatmap"]["selected"]["months"], 12)
        self.assertEqual(Client().get(dashboard, {"fragment": "day-records"}).status_code, 302)

    @patch("training.views.records.timezone.localdate", return_value=date(2028, 3, 1))
    def test_day_records_link_to_saved_problem_urls_and_use_page_fallbacks(self, localdate):
        original = Problem.objects.create(
            platform=Platform.CODEFORCES, key="2269:A", url="https://codeforces.com/contest/2269/problem/A",
        )
        missing_atcoder = Problem.objects.create(platform=Platform.ATCODER, key="arc001_a")
        old_atcoder = Problem.objects.create(platform=Platform.ATCODER, key="abc483_e")
        public_url = "https://atcoder.jp/contests/abc483/tasks/abc483_e"
        CatalogProblem.objects.create(source="a-old", problem=old_atcoder, title="Old title", url="javascript:void(0)")
        CatalogProblem.objects.create(source="b-bank", problem=old_atcoder, title="Public title", url=public_url)

        gym_url = "https://codeforces.com/gym/104001/problem/A"
        atcoder_url = "https://atcoder.jp/contests/abc042/tasks/arc058_b"
        qoj_url = "https://qoj.ac/contest/9/problem/42"
        vjudge_mapped = "https://vjudge.net/problem/CodeForces-2269A"
        vjudge_unmapped = "https://vjudge.net/problem/HDU-1000"
        vjudge_atcoder = "https://vjudge.net/problem/AtCoder-arc001_a"
        gym = Problem.objects.create(
            platform=Platform.CODEFORCES, key="104001:A", url="https://codeforces.com/contest/104001/problem/A",
        )
        atcoder = Problem.objects.create(platform=Platform.ATCODER, key="arc058_b")
        qoj = Problem.objects.create(platform=Platform.QOJ, key="42", url="https://qoj.ac/problem/42")
        mapped = Problem.objects.create(
            platform=Platform.VJUDGE, key="CodeForces-2269A", url=vjudge_mapped, canonical=original,
        )
        unmapped = Problem.objects.create(platform=Platform.VJUDGE, key="HDU-1000", url=vjudge_unmapped)
        atcoder_alias = Problem.objects.create(platform=Platform.VJUDGE, key="AtCoder-arc001_a", canonical=missing_atcoder)
        legacy = Problem.objects.create(platform=Platform.CODEFORCES, key="2269:B")
        urls = [
            (gym, gym_url, gym_url),
            (atcoder, atcoder_url, atcoder_url),
            (qoj, qoj_url, qoj_url),
            (mapped, vjudge_mapped, original.url),
            (unmapped, "HDU-1000", vjudge_unmapped),
            (atcoder_alias, vjudge_atcoder, vjudge_atcoder),
            (old_atcoder, "", public_url),
            (legacy, "javascript:void(0)", "https://codeforces.com/contest/2269/problem/B"),
            (missing_atcoder, "https://example.com/contests/arc001/tasks/arc001_a", ""),
        ]
        for index, (problem, stored_url, _) in enumerate(urls):
            Record.objects.create(
                owner=self.owner, problem=problem, identity=f"problem-link-{index}", verdict="AC",
                original_url=stored_url, submitted_at=datetime.fromisoformat(f"2028-03-01T12:{20 - index:02d}:00+08:00"),
            )

        for page_number, offset in enumerate((0, 6), start=1):
            response = self.client.get(reverse("dashboard"), {
                "date": "2028-03-01", "page": page_number, "fragment": "day-records",
            })
            expected = [url for _, _, url in urls[offset:offset + 6]]
            self.assertEqual([row.problem_link for row in response.context["page_obj"]], expected)
            for url in filter(None, expected):
                self.assertContains(response, f'href="{url}" target="_blank" rel="noopener noreferrer"')
            self.assertContains(response, "原题 ↗", count=sum(bool(url) for url in expected))
            self.assertNotContains(response, "javascript:void(0)")

        detail_url = reverse("problem", args=[missing_atcoder.pk])
        self.assertContains(response, f'href="{detail_url}"')
        archive = self.client.get(reverse("records"))
        for problem, _, url in urls:
            with self.subTest(problem=problem.key):
                detail = reverse("problem", args=[problem.pk])
                self.assertContains(archive, f'<a class="item-title" href="{detail}">{problem}</a>', html=True)
                if url:
                    self.assertContains(archive, (
                        f'<a class="button" href="{url}" target="_blank" rel="noopener noreferrer" '
                        f'aria-label="查看原题 {problem}">查看原题 ↗</a>'
                    ), html=True)
                else:
                    self.assertNotContains(archive, f'aria-label="查看原题 {problem}"')
        self.assertNotContains(archive, "javascript:void(0)")

    def test_sync_merges_existing_submission_and_rejudge(self):
        archive_synced_entry(self.owner, build_entry(
            platform="codeforces", key="2269A", handle=self.account.handle, external_id="42",
        ))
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
        archive_synced_entry(self.owner, build_entry(platform="qoj", key="23602"))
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

    def test_retired_catalog_and_list_routes(self):
        record, _ = archive_synced_entry(self.owner, build_entry(platform="codeforces", key="2269A", title="Demo"))
        for path in (
            "/catalog/", "/catalog/?scope=public", "/catalog/refresh/", "/catalog/metadata/",
            "/lists/", "/lists/1/", "/lists/1/add/", "/lists/1/rename/", "/lists/1/delete/",
            "/lists/1/bulk/", "/lists/1/bulk/1/", "/lists/1/bulk/1/confirm/", "/lists/1/remove/2/",
            "/lists/1/luogu-record/", f"/catalog/{record.problem_id}/save/",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
                self.assertEqual(self.client.post(path).status_code, 404)


    def test_csrf_and_owner_isolation(self):
        record, _ = archive_synced_entry(self.owner, build_entry(platform="qoj", key="23602"))
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("problem", args=[record.problem_id])).status_code, 404)
        self.assertEqual(self.client.get(reverse("sync-status", args=[self.account.pk])).status_code, 404)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.owner)
        self.assertEqual(protected.post(reverse("start-sync", args=[self.account.pk])).status_code, 403)
        self.assertEqual(Client().get(reverse("dashboard")).status_code, 302)
