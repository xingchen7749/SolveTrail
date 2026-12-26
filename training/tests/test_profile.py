from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from threading import Barrier
from unittest.mock import patch

from PIL import Image
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from training.forms import UsernameChangeForm
from training.models import AdminMemberLink, PlatformAccount, Problem, ProfileChangeVerification, Record


def verify(client, action, password):
    response = client.post(reverse(f"profile-{action}"), {"step": "verify", "old_password": password})
    return {"step": "save", "verification": response.context["verification"]}


def picture(fmt="JPEG", color="red", size=(80, 120)):
    data = BytesIO()
    Image.new("RGB", size, color).save(data, fmt)
    return SimpleUploadedFile("photo.jpg", data.getvalue(), content_type="image/jpeg")


class ProfileTests(TestCase):
    old_password = "former-trail-secret!"
    new_password = "updated-trail-secret!"

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("viewer", password=cls.old_password)
        cls.other = get_user_model().objects.create_user("other")

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("profile")
        self.photo = reverse("profile-avatar")

    def test_rename_preserves_login_archive_and_binding(self):
        account = PlatformAccount.objects.create(owner=self.user, platform="atcoder", handle="a", handle_key="a")
        problem = Problem.objects.create(platform="atcoder", key="abc", title="Sample")
        record = Record.objects.create(owner=self.user, account=account, problem=problem, verdict="AC", identity="1")
        url = reverse("profile-username")
        proof = verify(self.client, "username", self.old_password)
        for name in ("other", "invalid name"):
            error = self.client.post(url, {**proof, "username": name})
            self.assertTrue(error.context["form"].has_error("username"))
            self.assertContains(error, 'title="viewer"')
        self.assertRedirects(self.client.post(url, {**proof, "username": "renamed"}), self.url)
        self.assertContains(self.client.get(reverse("dashboard")), "renamed")
        record.refresh_from_db()
        self.assertEqual(record.owner.username, "renamed")
        self.assertEqual(record.account.owner_id, self.user.pk)
        self.assertFalse(Client().login(username="viewer", password=self.old_password))
        self.assertTrue(Client().login(username="renamed", password=self.old_password))

    def test_password_validation_and_sessions(self):
        device = Client()
        device.force_login(self.user)
        url = reverse("profile-password")
        data = {**verify(self.client, "password", self.old_password),
                "new_password1": self.new_password, "new_password2": self.new_password}
        for changes in ({"new_password2": "different"},
                        {"new_password1": "123", "new_password2": "123"}):
            page = self.client.post(url, {**data, **changes})
            self.assertTrue(page.context["form"].errors)
            self.user.refresh_from_db()
            self.assertTrue(self.user.check_password(self.old_password))
        self.assertRedirects(self.client.post(url, data), self.url)
        self.assertEqual(device.get(self.url).status_code, 302)
        self.assertFalse(device.login(username="viewer", password=self.old_password))
        self.assertTrue(device.login(username="viewer", password=self.new_password))

    def test_separate_verification_step_and_legacy_posts(self):
        for action, new_field in (("username", "新用户名"), ("password", "new_password1")):
            url = reverse(f"profile-{action}")
            old = self.client.post(self.url, {"action": action, "username": "changed",
                                              "old_password": self.old_password, "new_password1": self.new_password,
                                              "new_password2": self.new_password})
            self.assertRedirects(old, url)
            page = self.client.get(url)
            self.assertContains(page, "当前密码")
            self.assertNotContains(page, new_field)
            wrong = self.client.post(url, {"step": "verify", "old_password": "wrong"})
            self.assertTrue(wrong.context["form"].has_error("old_password"))
            self.assertNotContains(wrong, new_field)
            skipped = self.client.post(url, {"step": "save", "username": "changed"})
            self.assertContains(skipped, "请重新验证当前密码")
            self.assertNotContains(skipped, new_field)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "viewer")
        self.assertTrue(self.user.check_password(self.old_password))

    def test_session_action_expiry_and_replay(self):
        url = reverse("profile-username")
        proof = verify(self.client, "username", self.old_password)
        device = Client()
        device.force_login(self.user)
        for client, path in ((device, url), (self.client, reverse("profile-password"))):
            page = client.post(path, {**proof, "username": "changed",
                                      "new_password1": self.new_password, "new_password2": self.new_password})
            self.assertContains(page, "请重新验证当前密码")
        ProfileChangeVerification.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertContains(self.client.post(url, {**proof, "username": "changed"}), "请重新验证当前密码")
        valid = verify(self.client, "username", self.old_password)
        self.assertRedirects(self.client.post(url, {**valid, "username": "saved"}), self.url)
        self.assertContains(self.client.post(url, {**valid, "username": "changed"}), "请重新验证当前密码")
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "saved")

    def test_avatar_editor_entry_and_access(self):
        url = reverse("profile-avatar-change")
        overview = self.client.get(self.url)
        self.assertContains(overview, f'href="{url}">换头像')
        self.assertNotContains(overview, 'type="file"')
        editor = self.client.get(url)
        self.assertContains(editor, 'type="file"')
        self.assertContains(editor, f'href="{self.url}">取消')
        self.assertEqual(Client().get(url).status_code, 302)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(url, {"avatar": picture()}).status_code, 403)

    def test_avatar_upload_cache_validation_and_replacement(self):
        self.assertEqual(self.client.get(self.photo).status_code, 404)
        for fmt in ("JPEG", "WEBP"):
            self.assertRedirects(self.client.post(self.url, {"action": "avatar", "avatar": picture(fmt)}), self.url)
        first = self.client.get(self.photo)
        self.assertEqual(first["Content-Type"], "image/png")
        image = Image.open(BytesIO(first.content))
        self.assertEqual((image.format, image.size), ("PNG", (256, 256)))
        self.assertIn("private", first["Cache-Control"])
        self.assertIn("no-cache", first["Cache-Control"])
        self.assertIn("Cookie", first["Vary"])
        conditional = {"HTTP_IF_NONE_MATCH": first["ETag"]}
        self.assertEqual(self.client.get(self.photo, **conditional).status_code, 304)
        for invalid in (picture("GIF"), SimpleUploadedFile("bad.png", b"invalid"),
                        SimpleUploadedFile("big.jpg", b"x" * (5 * 1024 * 1024 + 1)),
                        picture("PNG", size=(4001, 4000))):
            page = self.client.post(self.url, {"action": "avatar", "avatar": invalid})
            self.assertTrue(page.context["avatar_form"].has_error("avatar"))
            self.assertEqual(self.client.get(self.photo, **conditional).status_code, 304)
        self.client.post(self.url, {"action": "avatar", "avatar": picture("PNG", "blue")})
        new = self.client.get(self.photo, **conditional)
        self.assertEqual(new.status_code, 200)
        self.assertNotEqual(first["ETag"], new["ETag"])
        self.assertContains(self.client.get(self.url), f'src="{self.photo}"', count=3)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.photo, **conditional).status_code, 404)

    def test_avatar_crops_selected_area_after_orientation(self):
        image = Image.new("RGB", (200, 100), "red")
        image.paste("blue", (150, 0, 200, 100))
        exif = Image.Exif()
        exif[274] = 6  # Rotate clockwise: the blue strip appears at the bottom.
        data = BytesIO()
        image.save(data, "JPEG", exif=exif)
        for crop, expected in (({}, "red"), ({"crop_zoom": 200, "crop_x": 0, "crop_y": 100}, "blue")):
            upload = SimpleUploadedFile("oriented.jpg", data.getvalue(), content_type="image/jpeg")
            response = self.client.post(reverse("profile-avatar-change"), {"avatar": upload, **crop})
            self.assertRedirects(response, self.url)
            saved = Image.open(BytesIO(self.client.get(self.photo).content))
            self.assertEqual(saved.size, (256, 256))
            red, _, blue, _ = saved.getpixel((128, 128))
            self.assertGreater(red if expected == "red" else blue, 245)
            self.assertLess(blue if expected == "red" else red, 10)

    def test_invalid_crop_preserves_avatar(self):
        self.client.post(self.url, {"action": "avatar", "avatar": picture()})
        original = self.client.get(self.photo).content
        for field, value in (("crop_x", "NaN"), ("crop_y", "-1"), ("crop_zoom", "401")):
            response = self.client.post(reverse("profile-avatar-change"), {"avatar": picture(color="blue"), field: value})
            self.assertTrue(response.context["avatar_form"].has_error(field))
            self.assertEqual(self.client.get(self.photo).content, original)

    def test_linked_admin_updates_self_and_remains_admin_after_init(self):
        admin_password = "admin-only-passphrase"
        admin = get_user_model().objects.create_superuser("admin", password=admin_password)
        AdminMemberLink.objects.create(administrator=admin, member=self.user)
        self.client.force_login(admin)
        self.client.post(reverse("profile-avatar-change"), {"avatar": picture()})
        wrong = self.client.post(reverse("profile-username"), {"step": "verify", "old_password": self.old_password})
        self.assertTrue(wrong.context["form"].has_error("old_password"))
        proof = verify(self.client, "username", admin_password)
        self.client.post(reverse("profile-username"), {**proof, "username": "owner"})
        proof = verify(self.client, "password", admin_password)
        self.client.post(reverse("profile-password"), {**proof, "new_password1": self.new_password,
                                                      "new_password2": self.new_password})
        call_command("init_local_admin")
        admin.refresh_from_db()
        self.assertEqual(admin.username, "owner")
        self.assertTrue(admin.check_password(self.new_password))
        self.assertEqual(get_user_model().objects.get(is_superuser=True).pk, admin.pk)
        self.assertEqual(self.client.get(self.photo).status_code, 200)
        self.client.force_login(self.user)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "viewer")
        self.assertTrue(self.user.check_password(self.old_password))
        self.assertEqual(self.client.get(self.photo).status_code, 404)

    def test_auth_csrf_and_invalid_action(self):
        for url in (self.url, self.photo, reverse("profile-password"), reverse("profile-username")):
            self.assertEqual(Client().get(url).status_code, 302)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(self.url, {"action": "username", "username": "changed"}).status_code, 403)
        for action in ("username", "password"):
            self.assertEqual(csrf.post(reverse(f"profile-{action}"), {"step": "verify"}).status_code, 403)
            self.assertEqual(csrf.post(reverse(f"profile-{action}"), {"step": "save"}).status_code, 403)
        self.assertEqual(self.client.post(self.url, {"action": "unknown"}).status_code, 400)


class RenameConcurrencyTests(TransactionTestCase):
    def test_two_accounts_claim_one_name(self):
        clients = [Client(), Client()]
        proofs = {}
        for idx, client in enumerate(clients):
            client.force_login(get_user_model().objects.create_user(f"user{idx}", password="test-password"))
            proofs[client] = verify(client, "username", "test-password")
        ready = Barrier(2, timeout=10)
        validate = UsernameChangeForm.is_valid

        def validate_together(form):
            valid = validate(form)
            ready.wait()
            return valid

        def rename(client):
            try:
                return client.post(reverse("profile-username"), {**proofs[client], "username": "claimed"})
            finally:
                connections.close_all()

        with patch.object(UsernameChangeForm, "is_valid", validate_together), ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(rename, clients))
        rejected, saved = sorted(responses, key=lambda response: response.status_code)
        self.assertContains(rejected, "该用户名已被使用")
        self.assertRedirects(saved, reverse("profile"), fetch_redirect_response=False)

    def test_same_verification_can_only_save_once(self):
        user = get_user_model().objects.create_user("viewer", password="test-password")
        self.client.force_login(user)
        url = reverse("profile-username")
        proof = verify(self.client, "username", "test-password")
        ready = Barrier(2, timeout=10)

        def submit(name):
            device = Client()
            device.cookies.update(self.client.cookies)
            try:
                ready.wait()
                return device.post(url, {**proof, "username": name})
            finally:
                connections.close_all()

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(submit, ("first", "second")))
        rejected, saved = sorted(responses, key=lambda response: response.status_code)
        self.assertContains(rejected, "请重新验证当前密码")
        self.assertRedirects(saved, reverse("profile"), fetch_redirect_response=False)
