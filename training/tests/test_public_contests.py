from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import Client

from training.contests import calendar_sources, contest_center
from training.models import ContestCenterSource, ContestParticipation, Platform
from .contest_fixtures import ContestCase, SECOND, START


class PublicContestsTests(ContestCase):
    path = "/api/v1/contests/"

    def setUp(self):
        super().setUp()
        self.guest = Client(enforce_csrf_checks=True)
        clock = patch("training.views.contest_center.timezone.now", return_value=START)
        self.now = clock.start()
        self.addCleanup(clock.stop)

    def source(self, platform=Platform.CODEFORCES, items=(), **kwargs):
        kwargs.setdefault("updated_at", START - timedelta(hours=1))
        return ContestCenterSource.objects.create(
            kind=contest_center.CALENDAR, platform=platform, items=list(items), **kwargs)

    def event(self, key="12", offset=0, duration=7200, platform=Platform.CODEFORCES):
        return calendar_sources.event(platform, key, "Sample", SECOND + offset, duration=duration)

    def get(self, **params):
        response = self.guest.get(self.path, params)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["count"], len(data["results"]))
        return data

    def test_public_fields_only_and_one_read_for_both_clients(self):
        account = self.account(Platform.CODEFORCES, "secret-handle")
        ContestParticipation.objects.create(account=account, key="12", title="secret", attended=True,
                                            starts_at=START, ends_at=START + timedelta(hours=2),
                                            evidence={"private": "secret"})
        ContestCenterSource.objects.create(kind=contest_center.TRACKER, platform=Platform.CODEFORCES,
                                           updated_at=START, items=[{"secret": True}])
        self.source(items=[{**self.event(), "note": "secret", "url": "https://example.org/?token=secret"}])
        with patch.object(calendar_sources, "read_calendar") as fetch, \
                patch.object(contest_center, "queue_source") as queue, \
                patch("training.sync_adapters.transport.WebSyncClient.request") as network:
            with self.assertNumQueries(1):
                data = self.get(platform="codeforces")
            with self.assertNumQueries(1):
                self.assertEqual(self.client.get(self.path, {"platform": "codeforces"}).json(), data)
            fetch.assert_not_called()
            queue.assert_not_called()
            network.assert_not_called()
        self.assertEqual(data, {
            "version": 1, "timezone": "Asia/Shanghai", "generated_at": "2025-02-01T23:30:00+08:00",
            "start": "2025-02-01", "end": "2025-03-03", "count": 1,
            "sources": [{"platform": "codeforces", "name": "Codeforces",
                         "updated_at": "2025-02-01T22:30:00+08:00", "state": "ok"}],
            "results": [{"id": "codeforces:12", "platform": "codeforces", "platform_name": "Codeforces",
                         "contest_key": "12", "title": "Sample", "url": "https://codeforces.com/contest/12",
                         "start_time": "2025-02-01T23:30:00+08:00", "end_time": "2025-02-02T01:30:00+08:00",
                         "category": "其他", "duration_seconds": 7200, "status": "running"}],
        })

    def test_tracker_categories_from_public_snapshots(self):
        cases = [
            (Platform.CODEFORCES, "12", "Educational Codeforces Round 1 (Div. 2)", "Educational"),
            (Platform.ATCODER, "abc123", "Sample", "ABC"),
            (Platform.NOWCODER, "42", "牛客小白月赛", "小白月赛"),
            (Platform.LUOGU, "23", "Sample", "公开赛"),
            (Platform.LEETCODE_CN, "weekly-contest-123", "Sample", "周赛"),
            (Platform.LEETCODE, "biweekly-contest-45", "Sample", "双周赛"),
        ]
        for platform, key, title, _ in cases:
            self.source(platform, [calendar_sources.event(platform, key, title, SECOND, duration=7200)])
        with self.assertNumQueries(1):
            results = self.get()["results"]
        self.assertEqual({row["id"]: row["category"] for row in results},
                         {f"{platform}:{key}": label for platform, key, _, label in cases})

    def test_category_selection_combines_with_platform_and_status(self):
        self.source(Platform.ATCODER, [self.event(key, platform=Platform.ATCODER)
                                       for key in ("abc1", "arc1")])
        self.source(Platform.LEETCODE_CN, [self.event("weekly-contest-1", platform=Platform.LEETCODE_CN)])
        self.source(Platform.LEETCODE, [self.event("weekly-contest-2", 60, platform=Platform.LEETCODE)])
        with self.assertNumQueries(1):
            data = self.get(category=" ABC, 周赛,ABC ", status="running")
        self.assertEqual([row["id"] for row in data["results"]], ["atcoder:abc1", "leetcode-cn:weekly-contest-1"])
        self.assertEqual(self.get(platform="leetcode", category="周赛")["count"], 1)
        empty = self.get(platform="atcoder", category="周赛")
        self.assertEqual(empty["results"], [])
        self.assertEqual([row["platform"] for row in empty["sources"]], ["atcoder"])

    def test_encoded_plus_in_category(self):
        self.source(items=[{**self.event(), "title": "Round (Div. 1 + Div. 2)"}, self.event("13")])
        data = self.guest.get(self.path + "?category=Div.%201%20%2B%202").json()
        self.assertEqual([row["category"] for row in data["results"]], ["Div. 1 + 2"])

    def test_midnight_overlap_and_default_shanghai_day(self):
        self.source(items=[self.event(), self.event("2", 0, 1800), self.event("3", 1800),
                           self.event("4", 1800 + 86400), self.event("5", -86400, 3 * 86400)])
        self.now.return_value = START + timedelta(minutes=30)
        data = self.get(end="2025-02-02")
        self.assertEqual(data["start"], "2025-02-02")
        self.assertEqual([row["contest_key"] for row in data["results"]], ["5", "12", "3"])

    def test_status_at_exact_boundaries_and_stable_order(self):
        self.source(items=[self.event("9"), self.event("2"), self.event("3", 1), self.event("4", -7200)])
        self.source(Platform.ATCODER, [self.event("abc1", platform=Platform.ATCODER)])
        self.source(Platform.LUOGU, [self.event(platform=Platform.LUOGU)])
        for phase, ids in (("upcoming", ["codeforces:3"]), ("finished", ["codeforces:4"]),
                           ("running", ["atcoder:abc1", "codeforces:2", "codeforces:9"])):
            data = self.get(platform="codeforces,atcoder,codeforces", status=phase)
            self.assertEqual(len(data["sources"]), 2)
            self.assertEqual([row["id"] for row in data["results"]], ids)
            self.assertTrue(all(row["status"] == phase for row in data["results"]))
        self.assertEqual(self.get(platform="luogu")["count"], 1)

    def test_reschedule_rename_and_duration_keep_identity(self):
        source = self.source(items=[self.event()])
        before = self.get()["results"][0]
        source.items = [{**self.event(offset=86400, duration=3600), "title": "Renamed"}]
        source.save()
        after = self.get()["results"][0]
        self.assertEqual(after["id"], before["id"])
        self.assertEqual((after["title"], after["duration_seconds"], after["status"]), ("Renamed", 3600, "upcoming"))
        self.assertNotEqual(after["start_time"], before["start_time"])

    def test_missing_failed_and_empty_sources(self):
        self.assertEqual(self.get()["results"], [])
        self.source(items=[self.event()], error="secret credentials")
        self.source(Platform.ATCODER, updated_at=None, error="secret")
        self.source(Platform.NOWCODER)
        data = self.get()
        self.assertEqual(data["count"], 1)
        self.assertNotIn("secret", str(data))
        sources = {row["platform"]: row for row in data["sources"]}
        self.assertEqual(set(sources), set(calendar_sources.PLATFORMS))
        self.assertEqual(sources["codeforces"]["state"], "stale")
        self.assertEqual(sources["codeforces"]["updated_at"], "2025-02-01T22:30:00+08:00")
        self.assertEqual(sources["nowcoder"]["state"], "ok")
        for key in ("atcoder", "luogu", "leetcode-cn", "leetcode"):
            self.assertEqual(sources[key]["state"], "unavailable")
            self.assertIsNone(sources[key]["updated_at"])
        self.assertEqual(self.get(status="finished")["count"], 0)

    def test_full_180_day_window_returns_even_older_snapshot_entries_without_paging(self):
        self.source(items=[self.event(str(i), -10 * 86400 + i) for i in range(25)],
                    updated_at=START - timedelta(days=10), error="failed")
        self.assertEqual(self.get(start="2025-01-01", end="2025-06-29")["count"], 25)

    def test_parameter_errors(self):
        for params, code in [
            ({"start": "2025-02-29"}, "invalid_date"), ({"end": "20250201"}, "invalid_date"),
            ({"start": "2025-2-1"}, "invalid_date"), ({"end": ""}, "invalid_date"),
            ({"start": "2025-02-02", "end": "2025-02-01"}, "invalid_date_range"),
            ({"start": "2025-01-01", "end": "2025-06-30"}, "date_range_too_large"),
            ({"platform": "codeforces,qoj"}, "invalid_platform"), ({"platform": ""}, "invalid_platform"),
            ({"status": "attended"}, "invalid_status"), ({"status": ""}, "invalid_status"),
            ({"category": ""}, "invalid_category"), ({"category": "ABC, "}, "invalid_category"),
            ({"category": "ABC,unknown"}, "invalid_category"), ({"category": "abc"}, "invalid_category"),
            ({"category": ["ABC", "ARC"]}, "invalid_parameter"),
            ({"page": "1"}, "invalid_parameter"), ({"status": ["running", "finished"]}, "invalid_parameter"),
        ]:
            with self.subTest(params=params), self.assertNumQueries(0):
                response = self.guest.get(self.path, params)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"]["code"], code)
                self.assertTrue(response.json()["error"]["message"])

    def test_maintenance_returns_json_without_reading_snapshots(self):
        with TemporaryDirectory() as root, patch("training.services.site_updates.directory", return_value=Path(root)):
            (Path(root) / "maintenance").touch()
            with self.assertNumQueries(0):
                response = self.guest.get(self.path)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["error"]["code"], "maintenance")

    def test_get_only_even_without_csrf_token(self):
        for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"):
            with self.subTest(method=method), self.assertNumQueries(0):
                response = self.guest.generic(method, self.path)
                self.assertEqual(response.status_code, 405)
                self.assertEqual(response["Allow"], "GET")
                if method != "HEAD":
                    self.assertEqual(response.json()["error"]["code"], "method_not_allowed")
