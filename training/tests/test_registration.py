from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from training.forms import RegisterForm
from .helpers import archive_submission


class RegistrationTests(TestCase):
    password = "Example-only-passphrase!237"

    def test_registration_entry_and_account_isolation(self):
        owner = get_user_model().objects.create_user(username="TrailUser")
        record = archive_submission(owner, platform="qoj", key="23602")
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
        self.assertEqual(response.context["total_stats"]["submissions"], 0)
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
