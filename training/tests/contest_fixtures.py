from datetime import UTC, datetime
from unittest.mock import Mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from training.contests import catalog
from training.models import PlatformAccount


START = datetime(2025, 2, 1, 15, 30, tzinfo=UTC)
SECOND = int(START.timestamp())
END = SECOND + 7200


class ContestCase(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.owner = users.create_user(username="owner")
        self.other = users.create_user(username="other")
        self.client.force_login(self.owner)
        self.index = reverse("contest-center")
        self.tracker = reverse("tracker")
        self.action = reverse("contest-center-action")
        self.status = reverse("contest-center-status")

    def account(self, platform, handle="solver", owner=None):
        return PlatformAccount.objects.create(owner=owner or self.owner, platform=platform,
                                              handle=handle, handle_key=handle.casefold())

    def run_next(self, response):
        job = catalog.claim_next()
        self.assertIsNotNone(job)
        mock = Mock()
        mock.request.side_effect = response
        catalog.run_job(job, mock)
        return job, mock.request
