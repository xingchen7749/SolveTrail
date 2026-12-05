from datetime import timedelta
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.management import get_commands
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from . import catalog
from .models import AppearancePreference, CatalogJob, CatalogProblem, Contest, Platform, PlatformAccount, Problem, Record


class DiscoveryTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="reader")
        self.other = get_user_model().objects.create_user(username="other")
        self.client.force_login(self.owner)

    def finish(self, *payloads, expected_urls=None):
        job = catalog.claim_next()
        client = Mock()
        client.request.side_effect = payloads
        catalog.run_job(job, client)
        job.refresh_from_db()
        if expected_urls is not None:
            self.assertEqual(
                [call.args for call in client.request.call_args_list],
                [(job.platform, url) for url in expected_urls],
            )
        return job

    def test_queued_atcoder_contest_jobs_use_resource_snapshots(self):
        resource = "https://kenkoooo.com/atcoder/resources"
        problems = [
            {"id": "abc100_a", "contest_id": "abc100", "name": "First", "problem_index": "A"},
            {"id": "abc100_b", "contest_id": "abc100", "name": "Second", "problem_index": "B"},
        ]
        contests = [{"id": "abc100", "title": "AtCoder Beginner Contest 100"}]
        pairs = [
            {"contest_id": "abc100", "problem_id": "abc100_b", "problem_index": "B"},
            {"contest_id": "abc101", "problem_id": "abc100_b", "problem_index": "A"},
            {"contest_id": "abc100", "problem_id": "abc100_a", "problem_index": "A"},
        ]

        catalog.enqueue(self.owner, CatalogJob.Kind.CONTESTS, Platform.ATCODER)
        job = self.finish(contests, expected_urls=[f"{resource}/contests.json"])
        self.assertEqual((job.status, job.fetched), ("success", 1))
        contest = Contest.objects.get(platform=Platform.ATCODER, key="abc100")
        self.assertEqual(contest.title, contests[0]["title"])

        catalog.enqueue(self.owner, CatalogJob.Kind.CONTEST, Platform.ATCODER, contest.key)
        job = self.finish(contests, problems, pairs, expected_urls=[
            f"{resource}/contests.json", f"{resource}/problems.json", f"{resource}/contest-problem.json",
        ])
        self.assertEqual((job.status, job.fetched), ("success", 2))
        expected_tasks = [("A", "abc100_a"), ("B", "abc100_b")]
        self.assertEqual(list(contest.tasks.values_list("label", "problem__key")), expected_tasks)

        catalog.enqueue(self.owner, CatalogJob.Kind.CONTEST, Platform.ATCODER, contest.key)
        job = self.finish(contests, {"invalid": []}, expected_urls=[
            f"{resource}/contests.json", f"{resource}/problems.json",
        ])
        self.assertEqual(job.status, "failed")
        self.assertEqual(list(contest.tasks.values_list("label", "problem__key")), expected_tasks)

    def test_queued_legacy_contest_reads_ordered_tasks(self):
        catalog.enqueue(self.owner, CatalogJob.Kind.CONTEST, Platform.LEETCODE, "weekly-contest-1")
        job = self.finish({"contest": {"title": "示例周赛"}, "questions": [
            {"title_slug": "first", "title": "第一题"}, {"title_slug": "second", "title": "第二题"},
        ]})
        self.assertEqual(job.status, "success")
        contest = Contest.objects.get()
        self.assertEqual(list(contest.tasks.values_list("label", flat=True)), ["Q1", "Q2"])
        self.assertEqual(list(contest.tasks.values_list("title", flat=True)), ["第一题", "第二题"])
        self.assertEqual(Record.objects.count(), 0)

    def test_site_pk_validation_preserves_view_responses(self):
        account = PlatformAccount.objects.create(owner=self.owner, platform=Platform.LUOGU,
                                                 handle="123", handle_key="123")
        for value, status in [("１", 404), (f"{account.pk:019d}", 404), (f"{account.pk:018d}", 200)]:
            with self.subTest(value=value):
                self.assertEqual(self.client.get(reverse("records"), {"account": value}).status_code, status)

    def test_retired_bank_and_archived_problem_visibility(self):
        self.assertNotIn("import_catalog", get_commands())
        problem = Problem.objects.create(platform="codeforces", key="12:A")
        CatalogProblem.objects.create(source="codeforces", problem=problem, title="Public")
        url = reverse("problem", args=[problem.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        for handle, verdict in [("first", "WA"), ("second", "AC")]:
            account = PlatformAccount.objects.create(owner=self.owner, platform=problem.platform,
                                                     handle=handle, handle_key=handle)
            Record.objects.create(owner=self.owner, account=account, problem=problem, identity=handle,
                                  verdict=verdict, submitted_at=timezone.now())
            page = self.client.get(url)
            self.assertContains(page, "未通过" if verdict == "WA" else "已通过")
            self.assertContains(page, handle)
        self.assertContains(page, "first")
        self.assertContains(page, reverse("records"))
        self.assertNotContains(page, 'href="/catalog/"')
        for name in ("records", "dashboard"):
            self.assertContains(self.client.get(reverse(name)), f'href="{url}"')
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)


class RemovePersonalListsMigrationTests(TransactionTestCase):
    # Historical schemas predate access analytics, appearance preferences, and avatars.
    @patch("training.views.profile.UserAvatar.objects.filter", new=Mock(**{"return_value.exists.return_value": False}))
    @patch("training.analytics.record_activity", new=lambda *args, **kwargs: None)
    @patch("training.views.appearance.preference", new=lambda user: AppearancePreference())
    def test_upgrade_preserves_training_and_contest_results(self):
        previous = [("training", "0008_qoj_tracker_labels")]
        current = [("training", "0009_remove_personal_lists")]
        executor = MigrationExecutor(connection)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes()))
        # Establish the session while the current session relations exist.
        owner = get_user_model().objects.create_user(username="solver")
        self.client.force_login(owner)
        executor.migrate(previous)
        apps = executor.loader.project_state(previous).apps
        now = timezone.now().replace(microsecond=0)
        accounts = [PlatformAccount.objects.create(owner=owner, platform="codeforces", handle=h, handle_key=h)
                    for h in ("first", "second")]
        ac, wa, saved = [Problem.objects.create(platform="codeforces", key=f"12:{i}") for i in "ABC"]
        for account, problem, verdict in ((accounts[0], ac, "AC"), (accounts[1], ac, "AC"), (accounts[0], wa, "WA")):
            Record.objects.create(owner=owner, account=account, problem=problem, verdict=verdict, submitted_at=now,
                                  identity=f"{account.pk}/{problem.pk}", sources=["codeforces"])
        old_list = apps.get_model("training", "ProblemList").objects.create(owner_id=owner.pk, title="待练")
        old_list.problems.add(saved.pk, ac.pk)
        apps.get_model("training", "ListBatch").objects.create(problem_list=old_list)
        jobs = apps.get_model("training", "CatalogJob").objects
        jobs.create(owner_id=owner.pk, kind="record", platform="luogu", scope="old-record", problem_list=old_list)
        bank = jobs.create(owner_id=owner.pk, kind="bank", platform="codeforces", scope="bank/codeforces///")
        CatalogProblem.objects.create(problem=saved, source="codeforces", title="Public C")
        contest = Contest.objects.create(platform="codeforces", key="12", title="Round", tracker_category="Div. 2",
                                         tracker_checked_at=now)
        for position, problem in enumerate((ac, wa), 1):
            contest.tasks.create(position=position, problem=problem, label=problem.key[-1])
        participation = accounts[0].participations.create(
            key="12", title="Round", starts_at=now - timedelta(hours=2), ends_at=now - timedelta(hours=1),
            complete=True, attended=True, roster=[{"key": ac.key, "label": "A", "title": "A"}],
            evidence={ac.key: {"during": int((now - timedelta(minutes=90)).timestamp())}},
        )

        # Both schemas under test predate AccountRating (migration 0010).
        @patch("training.views.records.dashboard_ratings", return_value=[])
        def stats(_ratings):
            dashboard = self.client.get(reverse("dashboard")).context
            tracker = self.client.get(reverse("tracker"), {"kind": "codeforces"}).context
            return (dashboard["total"], dashboard["record_total"], dashboard["heatmap"],
                    tracker["total_solved"], tracker["total_tasks"])

        before = stats()
        self.assertEqual((before[0], before[1], *before[3:]), (1, 3, 1, 2))
        def contest_page():
            return self.client.get(reverse("contest-center"), {"phase": "attended"})
        self.assertContains(contest_page(), "赛内 AC")
        self.assertContains(contest_page(), "赛后 AC")
        MigrationExecutor(connection).migrate(current)

        self.assertEqual(stats(), before)
        self.assertContains(contest_page(), "赛内 AC")
        self.assertContains(contest_page(), "赛后 AC")
        participation.refresh_from_db()
        self.assertIn("during", participation.evidence[ac.key])
        self.assertCountEqual(Record.objects.filter(problem=ac).values_list("account_id", flat=True),
                              [a.pk for a in accounts])
        self.assertFalse(CatalogJob.objects.filter(kind="record").exists())
        self.assertTrue(CatalogJob.objects.filter(pk=bank.pk, status="queued").exists())
        self.assertTrue(CatalogProblem.objects.filter(problem=saved, title="Public C").exists())
        self.assertTrue({"training_problemlist", "training_problemlist_problems", "training_listbatch"}
                        .isdisjoint(connection.introspection.table_names()))


class RemoveRecordSourcesMigrationTests(TransactionTestCase):
    # Historical schemas predate access analytics, appearance preferences, and avatars.
    @patch("training.views.profile.UserAvatar.objects.filter", new=Mock(**{"return_value.exists.return_value": False}))
    @patch("training.analytics.record_activity", new=lambda *args, **kwargs: None)
    @patch("training.views.appearance.preference", new=lambda user: AppearancePreference())
    def test_cleanup_updates_personal_statistics_and_preserves_sync_evidence(self):
        previous = [("training", "0010_account_rating_profile")]
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        # Establish the session while the current session relations exist.
        owner = get_user_model().objects.create_user(username="solver")
        self.client.force_login(owner)
        executor.migrate(previous)
        apps = executor.loader.project_state(previous).apps
        other = get_user_model().objects.create_user(username="other")
        now = timezone.now()
        account = PlatformAccount.objects.create(owner=owner, platform="codeforces", handle="abc", handle_key="abc")
        contest = Contest.objects.create(platform="codeforces", key="12", title="Round", tracker_category="Div. 2",
                                        tracker_checked_at=now)
        for position, label in enumerate("ABC", 1):
            problem = Problem.objects.create(platform="codeforces", key=f"12:{label}")
            contest.tasks.create(position=position, problem=problem, label=label, title=label)
        problems = {task.label: task.problem for task in contest.tasks.all()}
        for identity, label, sources in (
            ("manual", "A", ["manual"]), ("file", "B", ["csv"]),
            ("both", "B", ["manual", "csv"]), ("mixed", "B", ["csv", "codeforces", "manual"]),
            ("sync", "C", ["codeforces"]),
        ):
            Record.objects.create(owner=owner, account=account, problem=problems[label], identity=identity,
                                  sources=sources, verdict="AC", submitted_at=now)
        Record.objects.create(owner=other, problem=problems["A"], identity="other", sources=["csv"], verdict="WA")
        batches = apps.get_model("training", "ImportBatch")
        batches.objects.create(owner_id=owner.pk)
        batches.objects.create(owner_id=other.pk, confirmed_at=now)

        def stats():
            dashboard = self.client.get(reverse("dashboard")).context
            heatmap = dashboard["heatmap"]["selected"]
            tracker = self.client.get(reverse("tracker"), {"kind": "codeforces"})
            return dashboard["total"], heatmap["solved"], heatmap["archived"], tracker.context["total_solved"]

        self.assertEqual(stats(), (3, 3, 5, 3))
        MigrationExecutor(connection).migrate([("training", "0011_remove_manual_and_file_imports")])
        self.assertEqual(stats(), (2, 2, 2, 2))
        self.assertEqual(dict(Record.objects.values_list("identity", "sources")),
                         {"mixed": ["codeforces"], "sync": ["codeforces"]})
        self.assertEqual(Problem.objects.count(), 3)
        self.assertTrue(PlatformAccount.objects.filter(pk=account.pk).exists())
        self.assertNotIn(batches._meta.db_table, connection.introspection.table_names())


class RetireBankMigrationTests(TransactionTestCase):
    def test_upgrade_ends_only_active_bank_and_metadata_jobs(self):
        previous = [("training", "0011_remove_manual_and_file_imports")]
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        executor.migrate(previous)
        jobs = executor.loader.project_state(previous).apps.get_model("training", "CatalogJob").objects
        now = timezone.now()
        retired = []
        for kind in ("bank", "metadata"):
            for status in ("queued", "running"):
                retired.append(jobs.create(kind=kind, platform="codeforces", scope=f"{kind}/{status}",
                                           status=status, next_attempt_at=now).pk)
        completed = jobs.create(kind="bank", platform="codeforces", scope="done", status="success", fetched=7)
        contest = jobs.create(kind="contests", platform="codeforces", scope="contest-index")
        problem = Problem.objects.create(platform="codeforces", key="12:A")
        entry = CatalogProblem.objects.create(source="codeforces", problem=problem, title="A")

        MigrationExecutor(connection).migrate([("training", "0012_retire_problem_bank")])
        self.assertEqual(CatalogJob.objects.filter(pk__in=retired, status="failed", error="题库功能已移除",
                                                   finished_at__isnull=False, next_attempt_at=None).count(), 4)
        completed.refresh_from_db()
        self.assertEqual((completed.status, completed.fetched), ("success", 7))
        self.assertTrue(CatalogProblem.objects.filter(pk=entry.pk, problem=problem).exists())
        claimed = catalog.claim_next()
        self.assertEqual(claimed.pk, contest.pk)
        client = Mock()
        client.request.return_value = {"result": [{"id": 12, "name": "Round", "phase": "FINISHED"}]}
        catalog.run_job(claimed, client)
        claimed.refresh_from_db()
        self.assertEqual(claimed.status, "success")
        self.assertTrue(Contest.objects.filter(key="12", title="Round").exists())
        self.assertIsNone(catalog.claim_next())
