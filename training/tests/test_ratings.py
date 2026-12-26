import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from training.models import AccountRating, AdminMemberLink, Contest, ContestParticipation, Platform, Record
from training.services.archive import get_account
from training.services.sync import RATING_READERS, claim_next, enqueue, run_job
from training.sync_adapters.common import SyncError
from .sync_fixtures import PlatformSyncCase, STAMP, atcoder_row


class RatingSyncTests(PlatformSyncCase):
    def test_rating_failure_preserves_last_success_and_archives(self):
        account = self.account(Platform.ATCODER, "alice")
        archive_client, profile_client = Mock(), Mock()
        profile_client.request.side_effect = [
            [{"IsRated": True, "NewRating": 900, "EndTime": "2026-01-01T20:00:00+09:00", "ContestName": "ABC"}],
            SyncError("资料连接超时"),
        ]
        for submission_id in (41, 42):
            archive_client.request.return_value = [atcoder_row(submission_id, seconds=submission_id)]
            enqueue(account, full=True)
            run_job(claim_next(), archive_client, profile_client=profile_client)
            account.refresh_from_db()
            if submission_id == 41:
                updated_at = account.rating.updated_at
        self.assertEqual(account.rating.updated_at, updated_at)
        self.assertEqual(account.rating.profile["rating"], 900)
        self.assertEqual(account.rating.profile["history"][0]["name"], "ABC")
        self.assertEqual(account.jobs.first().status, "success")
        self.assertEqual(Record.objects.filter(account=account).count(), 2)
        html = self.client.get(reverse("sync-status", args=[account.pk]), {"stats": "1"}).json()["stats_html"]
        self.assertIn("比赛资料更新失败 · 资料连接超时", html)
        self.assertIn("<dd>1</dd>", html)

    def test_dashboard_rating_history_membership_and_legacy_accounts(self):
        account = self.account(Platform.CODEFORCES, "chart")
        legacy = self.account(Platform.CODEFORCES, "old")
        history = [{"name": f"Round {i}", "rating": 1400 + i, "time": STAMP + i, "key": str(i)}
                   for i in range(25, 0, -1)]
        history[0]["key"] = ""
        AccountRating.objects.create(account=account, profile={"history": history}, updated_at=timezone.now())
        AccountRating.objects.create(account=legacy, profile={"history": [{"name": "B", "rating": 1}]},
                                     updated_at=timezone.now())
        start = datetime.fromtimestamp(STAMP, UTC)
        for key, title, seconds, attended in [
            ("1", "Other title", 0, True), ("25", "Round 25", 25, True),
            ("26", "Other round", 26, True), ("27", "Only registered", 27, False),
        ]:
            ContestParticipation.objects.create(account=account, key=key, title=title, attended=attended,
                                               starts_at=start + timedelta(seconds=seconds), ends_at=start + timedelta(hours=1))
        admin = get_user_model().objects.create_superuser("chart-admin")
        get_account(admin, Platform.CODEFORCES, "private-admin")
        AdminMemberLink.objects.create(administrator=admin, member=self.owner)
        self.client.force_login(admin)
        page = self.client.get(reverse("dashboard"))
        chart, old = page.context["rating_series"]
        self.assertEqual([row["name"] for row in chart["rated"]],
                         ["Other title"] + [f"Round {i}" for i in range(2, 26)])
        self.assertTrue(all(row["url"] == f"https://codeforces.com/contest/{row['key']}"
                            for row in chart["rated"][:-1]))
        self.assertNotIn("url", chart["rated"][-1])
        self.assertEqual(chart["other"], [{"name": "Other round", "time": STAMP + 26, "status": "暂无评分",
                                          "url": "https://codeforces.com/contest/26"}])
        self.assertFalse(old["ready"])
        self.assertNotContains(page, "private-admin")
        cards = self.client.get(reverse("accounts"))
        self.assertContains(cards, "Round 6</span>")
        self.assertNotContains(cards, "Round 5</span>")

    def test_dashboard_rating_uses_tracker_title_and_link(self):
        account = self.account(Platform.ATCODER, "chart-atcoder")
        history = [
            {"name": "ABC124", "rating": 1050, "time": STAMP + 1, "key": "abc124"},
            {"name": "ABC123", "rating": 1000, "time": STAMP, "key": "abc123"},
        ]
        AccountRating.objects.create(account=account, profile={
            "history": history,
            "other": [{"name": "ABC125", "time": STAMP + 2, "key": "abc125", "status": "未计分"}],
        }, updated_at=timezone.now())
        for key, title in [
            ("abc123", "AtCoder Beginner Contest 123"),
            ("abc125", "AtCoder Beginner Contest 125"),
        ]:
            Contest.objects.create(
                platform=Platform.ATCODER, key=key, title=title,
                url=f"https://atcoder.jp/contests/{key}", tracker_category="ABC",
            )
        original = json.loads(json.dumps(account.rating.profile))
        chart = self.client.get(reverse("dashboard")).context["rating_series"][0]
        self.assertEqual(chart["rated"][0]["name"], "AtCoder Beginner Contest 123")
        self.assertEqual(chart["rated"][0]["url"], "https://atcoder.jp/contests/abc123")
        self.assertEqual(chart["rated"][1]["name"], "ABC124")
        self.assertEqual(chart["rated"][1]["url"], "https://atcoder.jp/contests/abc124")
        self.assertEqual(chart["other"][0]["name"], "AtCoder Beginner Contest 125")
        self.assertEqual(chart["other"][0]["url"], "https://atcoder.jp/contests/abc125")
        self.assertEqual(account.rating.profile, original)

    def test_dashboard_rating_falls_back_and_skips_missing_keys(self):
        account = self.account(Platform.CODEFORCES, "chart-fallback")
        AccountRating.objects.create(account=account, profile={"history": [
            {"name": "CF 100", "rating": 1500, "time": STAMP + 1, "key": "100"},
            {"name": "CF 99", "rating": 1490, "time": STAMP, "key": ""},
        ]}, updated_at=timezone.now())
        start = datetime.fromtimestamp(STAMP, UTC)
        ContestParticipation.objects.create(
            account=account, key="100", title="Codeforces Round 100 (Div. 2)", attended=True,
            starts_at=start, ends_at=start + timedelta(hours=1),
        )
        chart = self.client.get(reverse("dashboard")).context["rating_series"][0]
        rated = {row["name"]: row for row in chart["rated"]}
        self.assertEqual(rated["Codeforces Round 100 (Div. 2)"]["url"],
                         "https://codeforces.com/contest/100")
        self.assertNotIn("url", rated["CF 99"])
        self.assertEqual(chart["other"], [])


class RatingProfileTests(SimpleTestCase):
    def test_leetcode_unrated_and_incomplete_history(self):
        for platform in (Platform.LEETCODE_CN, Platform.LEETCODE):
            read = RATING_READERS[platform]
            for ranking in (None, {"attendedContestsCount": 0}):
                result = {"userContestRanking": ranking, "userContestRankingHistory": None}
                profile = read(Mock(return_value={"data": result}), handle="alice")
                self.assertEqual((profile["contests"], profile["rating"], profile["history"]), (0, None, []))
            for response in (
                {"data": {"userContestRanking": None}},
                {"data": {"userContestRankingHistory": None}},
                {"data": {"userContestRanking": {"attendedContestsCount": 2}, "userContestRankingHistory": None}},
                {"data": {"userContestRanking": None, "userContestRankingHistory": None}, "errors": [{"message": "error"}]},
            ):
                with self.subTest(platform=platform, response=response), self.assertRaises(SyncError):
                    read(Mock(return_value=response), handle="alice")

    def test_all_sources_keep_full_history_and_contest_identifiers(self):
        indices = list(range(25))
        cf = [{"contestId": i + 1, "contestName": f"Round {i}", "newRating": i,
               "ratingUpdateTimeSeconds": STAMP + i} for i in indices]
        lc = {"data": {"userContestRankingHistory": [
            {"attended": True, "rating": i, "contest": {"title": f"Weekly Contest {i + 1}", "startTime": STAMP + i}}
            for i in indices]}}
        fixtures = {
            Platform.CODEFORCES: [{"status": "OK", "result": [{"handle": "72"}]}, {"status": "OK", "result": cf}],
            Platform.ATCODER: [[{"IsRated": True, "ContestName": f"ABC {i}", "EndTime": STAMP + i, "NewRating": i,
                                 "ContestScreenName": f"abc{i}.contest.atcoder.jp"} for i in indices]],
            Platform.LUOGU: [json.dumps({"data": {"user": {"uid": 72}, "elo": [
                {"time": STAMP + i, "contest": {"name": f"Round {i}", "id": i + 1}, "rating": i} for i in indices]}})],
            Platform.NOWCODER: [{"code": 0, "data": [
                {"contestId": i + 1, "contestName": f"Round {i}", "time": STAMP + i, "rating": i} for i in indices]}],
            Platform.LEETCODE_CN: [lc], Platform.LEETCODE: [lc],
        }
        for platform, responses in fixtures.items():
            with self.subTest(platform=platform):
                profile = RATING_READERS[platform](Mock(side_effect=responses), handle="72")
                self.assertEqual([row["rating"] for row in profile["history"]], indices[::-1])
                self.assertEqual([row["time"] for row in profile["history"]], [STAMP + i for i in reversed(indices)])
                self.assertEqual(len({row["key"] for row in profile["history"]}), 25)

    def test_codeforces_official_fields_and_recent_history(self):
        rows = [{"ratingUpdateTimeSeconds": STAMP + i, "contestName": f"Round {i}", "newRating": 900 + i,
                 "oldRating": 899 + i, "contestId": i + 1}
                for i in range(25)]
        request = Mock(side_effect=[
            {"status": "OK", "result": [{"handle": "Alice", "rating": 924, "maxRating": 1000, "rank": "newbie"}]},
            {"status": "OK", "result": rows},
        ])
        profile = RATING_READERS[Platform.CODEFORCES](request, handle="alice")
        self.assertEqual((profile["rating"], profile["max_rating"], profile["rank"]), (924, 1000, "newbie"))
        self.assertEqual(profile["contests"], 25)
        self.assertEqual([r["name"] for r in profile["history"]], [f"Round {i}" for i in range(24, -1, -1)])
        self.assertEqual(profile["history"][-1], {"time": STAMP, "key": "1", "rating": 900,
                                                "previous": 899, "name": "Round 0"})

    def test_rated_filter_and_regional_sources(self):
        for platform, rows in [
            (Platform.ATCODER, [{"IsRated": False, "EndTime": STAMP, "ContestName": "Practice",
                                 "ContestScreenName": "abc001.contest.atcoder.jp"}, {"IsRated": True, "NewRating": 800,
              "EndTime": "2026-01-01T00:00:00+09:00", "ContestName": "A"}]),
            (Platform.LUOGU, json.dumps({"data": {"user": {"uid": 72},
              "elo": [{"time": STAMP, "contest": {"name": "A"}, "rating": 800}]}})),
            (Platform.NOWCODER, {"code": 0, "data": {"ratingList": [
              {"contestId": 1, "contestName": "A", "time": STAMP, "rating": 800}] * 2}}),
            *((p, {"data": {"userContestRankingHistory": [{"attended": False},
              {"attended": True, "rating": 800.2, "contest": {"title": "A", "startTime": STAMP}}]}})
              for p in (Platform.LEETCODE_CN, Platform.LEETCODE)),
        ]:
            with self.subTest(platform=platform):
                request = Mock(return_value=rows)
                profile = RATING_READERS[platform](request, handle="72")
                self.assertEqual((profile["rating"], profile["max_rating"], profile["contests"]), (800, 800, 1))
                time = STAMP - 9 * 3600 if platform == Platform.ATCODER else STAMP
                self.assertEqual(profile["history"], [{"name": "A", "rating": 800, "time": time,
                                                       "key": "1" if platform == Platform.NOWCODER else ""}])
                if platform == Platform.ATCODER:
                    self.assertEqual(profile["other"], [{"name": "Practice", "key": "abc001", "time": STAMP,
                                                         "status": "未计分"}])
                if platform in (Platform.LEETCODE_CN, Platform.LEETCODE):
                    china = platform == Platform.LEETCODE_CN
                    self.assertEqual(request.call_args.args[0], "https://leetcode.cn/graphql/noj-go/" if china
                                     else "https://leetcode.com/graphql/")
                    self.assertIn("userSlug" if china else "username", request.call_args.kwargs["data"]["query"])
