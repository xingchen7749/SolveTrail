from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction
from django.test import Client, TestCase
from django.urls import reverse

from .helpers import archive_submission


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
        record = archive_submission(trainee, platform="qoj", key="23602")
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
