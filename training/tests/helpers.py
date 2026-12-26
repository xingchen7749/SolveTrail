from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TestCase

from training.models import Platform, PlatformAccount
from training.services.archive import archive_entry, build_entry, lock_owner


KEY = Fernet.generate_key().decode()


@transaction.atomic
def archive_submission(owner, entry=None, **fields):
    if entry is None:
        entry = build_entry(**fields)
    lock_owner(owner)
    record, _ = archive_entry(owner, entry, entry.ref.platform)
    return record


class TrainingCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user(username="trail", password="example-only-LongPassword")
        cls.other = get_user_model().objects.create_user(username="other")
        cls.account = PlatformAccount.objects.create(
            owner=cls.owner, platform=Platform.CODEFORCES, handle="sample", handle_key="sample",
        )

    def setUp(self):
        self.client.force_login(self.owner)
