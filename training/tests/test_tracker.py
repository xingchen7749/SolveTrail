from datetime import timedelta
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.utils import timezone

from training.contests import catalog, contest_center
from training.credentials import encrypt_session
from training.models import (
    AdminMemberLink, CatalogJob, Contest, ContestCenterSource, ContestProblem, Platform, Problem, SyncJob,
)
from training.sync_adapters.common import SyncError
from training.sync_adapters.transport import QojContestLoginRequired
from .contest_fixtures import ContestCase, SECOND, END
from .helpers import archive_submission


class TrackerTests(ContestCase):
    def test_qoj_refresh_publishes_category_rosters_and_keeps_board_scale(self):
        contest_center.queue_source(contest_center.TRACKER, Platform.QOJ)
        category = ('<table><tr><td><a href="/contest/16">2025 Henan Collegiate Programming Contest</a></td>'
                    '<td><a href="/problem/62" title="A. Test Task">A</a></td></tr></table>')
        self.run_next([category])
        self.run_next(["<table></table>"])
        self.run_next(["<table></table>"])
        problem = Problem.objects.get(platform=Platform.QOJ, key="62")
        from ..models import ProblemMetadata
        medal = ProblemMetadata(problem=problem, source="XCPCIO", difficulty="银", scale="XCPC 榜单估算")
        with patch("training.contests.contest_center.qoj_updates", return_value=[medal]):
            self.run_next([])
        page = self.client.get(self.tracker, {"kind": "icpc", "category": "省赛"})
        self.assertContains(page, "Henan Collegiate")
        self.assertContains(page, "XCPCIO")
        self.assertContains(page, 'class="center-rating">银</small>')
        self.assertContains(page, 'href="https://qoj.ac/problem/62"')
        self.assertEqual(CatalogJob.objects.get().status, SyncJob.Status.SUCCESS)

    def test_qoj_public_labels_publish_without_anonymous_detail_errors(self):
        self.assertTrue(contest_center.queue_source(contest_center.TRACKER, Platform.QOJ))
        category = ('<table><tr><td><a href="/contest/845">2025 ICPC 示例</a></td><td>'
                    '<span class="badge bg-secondary"><span>A</span></span>'
                    '<span class="badge bg-danger">B1</span><span class="badge">A</span>'
                    '<span class="badge">已结束</span></td></tr>'
                    '<tr><td><a href="/contest/875">2025 CCPC 缺少题号</a></td></tr></table>')
        self.run_next([category])
        self.run_next(["<table></table>"])
        self.run_next(["<table></table>"])
        job, request = self.run_next([QojContestLoginRequired()])
        self.assertEqual(request.call_args.args[1], "https://qoj.ac/contest/875")
        self.assertIsNone(request.call_args.kwargs["session"])
        _, request = self.run_next([])
        request.assert_not_called()
        job.refresh_from_db()
        self.assertEqual(job.status, SyncJob.Status.SUCCESS)
        source = ContestCenterSource.objects.get(platform=Platform.QOJ, kind=contest_center.TRACKER)
        self.assertIsNotNone(source.updated_at)
        self.assertEqual(source.error, "")
        self.assertEqual(Contest.objects.get(key="845").tracker_labels, ["A", "B1"])
        self.assertFalse(Problem.objects.filter(platform=Platform.QOJ).exists())
        page = self.client.get(self.tracker, {"kind": "icpc", "category": "ICPC"})
        self.assertContains(page, 'class="center-task is-locked"', count=2)
        self.assertContains(page, 'class="center-rating">—</small>', count=2)
        self.assertNotContains(page, "需登录查看详情")
        self.assertEqual((page.context["total_tasks"], page.context["total_solved"], page.context["completed"]),
                         (2, 0, 0))

    def test_qoj_public_really_unavailable_detail_still_reports_failure(self):
        contest_center.queue_source(contest_center.TRACKER, Platform.QOJ)
        self.run_next(['<table><tr><td><a href="/contest/67">2025 ICPC 示例</a></td></tr></table>'])
        self.run_next(["<table></table>"])
        self.run_next(["<table></table>"])
        job, _ = self.run_next([SyncError("连接平台失败或超时，请稍后重试。")])
        self.run_next([])
        job.refresh_from_db()
        self.assertEqual(job.status, SyncJob.Status.FAILED)
        self.assertIn("连接平台失败", job.error)
        self.assertTrue(Contest.objects.filter(platform=Platform.QOJ, key="67").exists())

    def test_qoj_private_refresh_preserves_earlier_details_when_login_is_required(self):
        qoj = Platform.QOJ
        account = self.account(qoj, "owner-qoj")
        public = Contest.objects.create(platform=qoj, key="845", title="2025 ICPC 示例",
                                        url="https://qoj.ac/contest/845", tracker_category="ICPC",
                                        tracker_labels=["A", "B"])
        private = Contest.objects.create(platform=qoj, key=public.key, title=public.title, url=public.url,
                                         account=account, tracker_category="ICPC")
        record = archive_submission(self.owner, platform=qoj, key="62", handle=account.handle)
        ContestProblem.objects.create(contest=private, problem=record.problem, position=1, label="A",
                                      title="已保存的题目", url="https://qoj.ac/problem/62")
        with self.settings(SOLVETRAIL_CREDENTIAL_KEY=Fernet.generate_key().decode()):
            account.encrypted_session = encrypt_session(account, {"__Host-UOJSESSID": "test-session"})
            account.save(update_fields=["encrypted_session"])
            catalog.enqueue(self.owner, contest_center.TRACKER, qoj, account=account)
            category = ('<table><tr><td><a href="/contest/845">2025 ICPC 示例</a></td>'
                        '<td><span class="badge">A</span><span class="badge">B</span></td></tr></table>')
            self.run_next([category])
            self.run_next(["<table></table>"])
            self.run_next(["<table></table>"])
            job, request = self.run_next([QojContestLoginRequired()])
            self.assertEqual(request.call_args.kwargs["session"].account_id, account.pk)
            self.run_next([])
        job.refresh_from_db()
        self.assertEqual(job.status, SyncJob.Status.FAILED)
        self.assertIn("请检查账号会话及比赛权限", job.error)
        self.assertEqual(private.tasks.count(), 1)
        params = {"kind": "icpc"}
        page = self.client.get(self.tracker, {**params, "account": account.pk})
        self.assertContains(page, "已保存的题目，已 AC")
        self.assertContains(page, 'class="center-task is-locked"', count=1)
        self.assertContains(page, 'class="center-rating">—</small>', count=2)
        self.assertNotContains(page, "需登录查看详情")
        self.assertEqual((page.context["total_tasks"], page.context["total_solved"], page.context["completed"]),
                         (2, 1, 0))
        self.client.force_login(self.other)
        page = self.client.get(self.tracker, params)
        self.assertContains(page, 'class="center-task is-locked"', count=2)
        self.assertNotContains(page, "/problem/62")
        self.assertNotContains(page, "已保存的题目")
        self.assertNotContains(self.client.get(self.status, {"kind": "icpc"}), job.error)

    def test_leetcode_tracker_backfill_retry_and_regional_identity(self):
        at = int(timezone.now().timestamp())
        def event(slug, start, **flags):
            return {"title": slug, "title_slug": slug, "start_time": start, "duration": 60, **flags}

        past = event("weekly-contest-42", SECOND)
        listing = {"contests": [event("future", at + 3600), event("live", at - 10),
                                event("virtual", SECOND, is_virtual=True), event("private", SECOND, is_private=True),
                                event("biweekly-contest-3", SECOND - 10000), past]}
        for platform in (Platform.LEETCODE_CN, Platform.LEETCODE):
            self.client.post(self.action, {"action": "tracker", "kind": platform})
            def index_response(rows):
                if platform == Platform.LEETCODE:
                    return {"data": {"allContests": [
                        {"titleSlug": row["title_slug"], "title": row["title"], "startTime": row["start_time"],
                         "duration": row["duration"], "isVirtual": row.get("is_virtual", False)}
                        for row in rows if not row.get("is_private")]}}
                return {"contests": rows}
            job, _ = self.run_next([index_response(listing["contests"])])
            rows = Contest.objects.filter(platform=platform)
            self.assertEqual(set(rows.values_list("tracker_category", flat=True)), {"周赛", "双周赛"})
            self.assertEqual(rows.count(), 2)
            self.run_next([SyncError("限流", retryable=True)])
            job.refresh_from_db()
            self.assertEqual(job.state["rosters"][0]["key"], past["title_slug"])
            self.assertIsNotNone(job.next_attempt_at)
            CatalogJob.objects.filter(pk=job.pk).update(next_attempt_at=timezone.now())
            for key in ("weekly-contest-42", "biweekly-contest-3"):
                if platform == Platform.LEETCODE:
                    _, request = self.run_next([{"data": {"contest": {"titleSlug": key, "title": key, "questions": [
                        {"titleSlug": "same-task", "title": "历史题目"}]}}}])
                    self.assertEqual(request.call_args.kwargs["data"]["variables"], {"slug": key})
                else:
                    _, request = self.run_next([{"contest": {"title_slug": key}, "questions": [
                        {"title_slug": "same-task", "title": "历史题目", "difficulty": 2}]}])
                    self.assertIn(f"/contest/api/info/{key}/", request.call_args.args[1])
            self.run_next([])
            job.refresh_from_db()
            self.assertEqual(job.status, SyncJob.Status.SUCCESS)
            self.assertEqual(self.client.get(self.status, {"kind": platform}).json()["sources"][0]["status"],
                             SyncJob.Status.SUCCESS)

        archive_submission(self.owner, platform=Platform.LEETCODE_CN, key="same-task")
        for platform, solved in ((Platform.LEETCODE_CN, 1), (Platform.LEETCODE, 0)):
            page = self.client.get(self.tracker, {"kind": platform, "category": "双周赛", "q": "历史题目"})
            self.assertEqual((page.context["total_tasks"], page.context["completed"]), (1, solved))
            self.assertContains(page, "中等" if platform == Platform.LEETCODE_CN else "—")
            self.assertContains(page, "Q1")
            self.assertContains(page, "biweekly-contest-3")

            # The next index omits an old contest; cached rosters survive unchanged.
            contest_center.queue_source(contest_center.TRACKER, platform, now=timezone.now() + timedelta(days=1))
            job, _ = self.run_next([index_response([past])])
            job.refresh_from_db()
            self.assertEqual(job.status, SyncJob.Status.SUCCESS)
            self.assertEqual(ContestProblem.objects.filter(contest__platform=platform).count(), 2)
            self.assertContains(self.client.get(self.tracker, {"kind": platform}), "biweekly-contest-3")

    def test_luogu_tracker_pages_resume_and_partial_roster_preserves_history(self):
        platform = Platform.LUOGU
        def listing(key, count=1):
            return {"data": {"contests": {"count": 2, "perPage": 1, "result": [
                {"id": key, "name": f"公开场次 {key}", "startTime": SECOND, "endTime": END, "problemCount": count}]}}}
        def detail(key):
            return {"data": {"contest": {"id": key}, "contestProblems": [
                {"no": "A", "problem": {"pid": f"P{key}", "title": f"原题 {key}", "difficulty": 3}}]}}
        self.client.post(self.action, {"action": "tracker", "kind": platform})
        job, _ = self.run_next([listing(101)])
        self.run_next([detail(101)])
        # Simulate a worker disappearing after claiming the next page.
        interrupted = catalog.claim_next()
        CatalogJob.objects.filter(pk=interrupted.pk).update(heartbeat_at=timezone.now() - timedelta(hours=1))
        _, request = self.run_next([listing(102)])
        self.assertIn("page=2", request.call_args.args[1])
        self.run_next([detail(102)])
        self.run_next([])
        job.refresh_from_db()
        self.assertEqual(job.status, SyncJob.Status.SUCCESS)
        archive_submission(self.owner, platform=platform, key="P101")
        params = {"kind": platform, "q": "P101"}
        self.assertEqual(self.client.get(self.tracker, params).context["completed"], 1)
        contest_center.queue_source(contest_center.TRACKER, platform, now=timezone.now() + timedelta(days=1))
        self.run_next([listing(101, count=2)])
        self.run_next([detail(101)])
        self.run_next([listing(102)])
        page = self.client.get(self.tracker, params)
        self.assertContains(page, "原题 101")
        self.assertContains(page, "题单待补全")
        self.assertEqual((page.context["total_solved"], page.context["completed"]), (1, 0))
        self.assertEqual(ContestProblem.objects.filter(contest__platform=platform).count(), 2)

    def test_luogu_tracker_private_rosters_and_account_scope(self):
        platform = Platform.LUOGU
        one, two = self.account(platform, "101"), self.account(platform, "102")
        listing = {"data": {"contests": {"result": [
            {"id": 12, "name": "公开场次", "startTime": SECOND, "endTime": END, "problemCount": 2}]}}}
        visible = {"no": "A", "problem": {"pid": "P101", "title": "公开题目"}}
        secret = {"no": "B", "problem": {"pid": "P102", "title": "成员可见题目"}}
        def roster(*tasks):
            return {"data": {"contest": {"id": 12}, "contestProblems": list(tasks)}}

        with self.settings(SOLVETRAIL_CREDENTIAL_KEY=Fernet.generate_key().decode()):
            for account in (one, two):
                account.encrypted_session = encrypt_session(account, {"_uid": account.handle, "__client_id": "test"})
                account.save(update_fields=["encrypted_session"])
            self.client.post(self.action, {"action": "tracker", "kind": platform})
            jobs = CatalogJob.objects.order_by("pk")
            self.assertEqual(list(jobs.values_list("account_id", flat=True)), [None, one.pk, two.pk])
            for _ in range(3):
                _, request = self.run_next([listing])
                self.assertIsNone(request.call_args.kwargs["session"])
            for account, tasks in ((None, [visible]), (one, [visible, secret]), (two, [visible])):
                _, request = self.run_next([roster(*tasks)])
                session = request.call_args.kwargs["session"]
                self.assertEqual(session.account_id if session else None, account.pk if account else None)
            for _ in range(3):
                self.run_next([])

        archive_submission(self.owner, platform=platform, key="P102", handle=one.handle)
        archive_submission(self.owner, platform=platform, key="P101", handle=two.handle)
        for account, size, solved, complete in (("", 2, 2, 1), (one.pk, 2, 1, 0), (two.pk, 1, 1, 0)):
            page = self.client.get(self.tracker, {"kind": platform, "account": account})
            self.assertEqual(len(page.context["page_obj"]), 1)
            self.assertEqual((page.context["total_tasks"], page.context["total_solved"], page.context["completed"]),
                             (size, solved, complete))
        admin = get_user_model().objects.create_superuser("tracker-admin", password="test-pass")
        AdminMemberLink.objects.create(administrator=admin, member=self.owner)
        self.client.force_login(admin)
        self.assertContains(self.client.get(self.tracker, {"kind": platform}), "成员可见题目")
        self.assertEqual(self.client.post(self.action, {"kind": platform, "action": "tracker"}).status_code, 403)
        self.client.force_login(self.other)
        page = self.client.get(self.tracker, {"kind": platform})
        self.assertNotContains(page, "成员可见题目")
        self.assertNotContains(page, "/problem/P102")
        self.assertContains(page, "题单待补全")
        self.assertEqual(self.client.get(self.tracker, {"kind": platform, "account": one.pk}).status_code, 404)

    def test_atcoder_tracker_reuses_original_problem_and_contest_specific_label(self):
        platform = Platform.ATCODER
        contest_center.queue_source(contest_center.TRACKER, platform)
        self.run_next([
            [{"id": cid, "title": title, "start_epoch_second": SECOND}
             for cid, title in (("abc142", "Original"), ("adt142", "Reused"))],
            [{"id": "abc142_a", "name": "Same task", "contest_id": "abc142"}],
            [{"contest_id": cid, "problem_id": "abc142_a", "problem_index": index}
             for cid, index in (("abc142", "A"), ("adt142", "C"))],
            {"abc142_a": {"difficulty": 1200}},
        ])
        archive_submission(self.owner, platform=platform, key="abc142_a")
        page = self.client.get(self.tracker, {"kind": "atcoder", "q": "same task"})
        self.assertEqual(page.context["total_solved"], 2)
        self.assertContains(page, "AtCoder Problems")
        self.assertContains(page, 'aria-label="C Same task，已 AC，难度 1200"')
        self.assertContains(page, 'class="center-rating">1200</small>')
        self.assertNotContains(page, 'class="center-rating-source"')
        self.assertContains(page, "https://atcoder.jp/contests/adt142/tasks/abc142_a")
        self.assertEqual(Problem.objects.filter(platform=platform).count(), 1)

    def test_cf_partial_catalog_and_verified_paired_rosters(self):
        platform = Platform.CODEFORCES
        first = {"id": 91, "name": "Codeforces Round 73 (Div. 1)", "phase": "FINISHED", "startTimeSeconds": SECOND}
        second = {**first, "id": 92, "name": "Codeforces Round 73 (Div. 2)"}
        contest_center.queue_source(contest_center.TRACKER, platform)
        self.run_next([{"result": [first, second]}, {"result": {"problems": [
            {"contestId": 91, "index": "A", "name": "Shared", "rating": 1900},
            {"contestId": 92, "index": "B", "name": "Shared", "rating": 1900},
        ]}}])
        self.assertEqual(ContestProblem.objects.count(), 2)
        self.run_next([{"result": {"contest": {"id": 91}, "problems": [
            {"index": "A", "name": "Shared"}, {"index": "B", "name": "Only First"}]}},
            {"result": {"contest": {"id": 92}, "problems": [{"index": "B", "name": "Shared"}]}}])
        self.run_next([])
        account_one = self.account(platform, "one")
        self.account(platform, "two")
        for handle in ["one", "two"]:
            archive_submission(self.owner, platform=platform, key="91:A", handle=handle)
        page = self.client.get(self.tracker, {"kind": "codeforces", "account": account_one.pk,
                                              "category": "Div. 2"})
        self.assertContains(page, 'aria-label="B Shared，已 AC，难度 1900"')
        self.assertEqual(page.context["total_solved"], 1)
        self.assertEqual(ContestProblem.objects.count(), 3)

    def test_nowcoder_refresh_uses_public_verified_problem_id_and_external_links(self):
        response = self.client.post(self.action, {"action": "tracker", "kind": "nowcoder", "category": "周赛"})
        self.assertRedirects(response, f"{self.tracker}?kind=nowcoder&category=%E5%91%A8%E8%B5%9B")
        self.run_next([{"data": {"totalCount": 1, "papers": [
            {"id": 84, "name": "牛客周赛", "questions": [
                {"index": "A", "problemId": 442, "name": "试题", "difficulty": 1300}]}
        ]}}])
        archive_submission(self.owner, platform=Platform.NOWCODER, key="442")
        page = self.client.get(self.tracker, {"kind": "nowcoder", "category": "周赛"})
        self.assertEqual(page.context["total_solved"], 1)
        self.assertContains(page, 'href="https://ac.nowcoder.com/acm/contest/84"')
        self.assertContains(page, 'href="https://ac.nowcoder.com/acm/contest/84/A"')
        self.assertNotContains(page, "查看与收藏")
        alias = Problem.objects.get(platform=Platform.NOWCODER, key="84:a")
        self.assertEqual(alias.canonical.key, "442")

    def test_nowcoder_unlabelled_47_task_roster_uses_stable_ids_and_original_links(self):
        platform = Platform.NOWCODER
        account = self.account(platform, "120")
        legacy = Problem.objects.create(platform=platform, key="213999")
        stale_alias = Problem.objects.create(platform=platform, key="36913:a", canonical=legacy)
        questions = []
        for position in range(1, 48):
            pid = {1: 213817, 33: 213831}.get(position, 214000 + position)
            uuid = f"{position:032x}"
            questions.append({"problemId": pid, "title": f"网络流题 {position}",
                              "questionUrl": f"https://www.nowcoder.com/practice/{uuid}?tpId=391&contestId=36913"})
        payload = {"data": {"totalCount": 1, "papers": [
            {"id": 36913, "contestName": "2022 图论网络流题单", "questions": questions}
        ]}}
        self.assertTrue(contest_center.queue_source(contest_center.TRACKER, platform))
        job, _ = self.run_next([payload])
        job.refresh_from_db()
        self.assertEqual((job.status, job.fetched), (SyncJob.Status.SUCCESS, 1))
        contest = Contest.objects.get(platform=platform, key="36913")
        tasks = list(contest.tasks.select_related("problem"))
        self.assertEqual([task.label for task in tasks], [str(i) for i in range(1, 48)])
        self.assertEqual([task.problem.key for task in tasks], [str(row["problemId"]) for row in questions])
        self.assertEqual([task.url for task in tasks], [row["questionUrl"] for row in questions])
        self.assertEqual(list(Problem.objects.filter(platform=platform, key__startswith="36913:")
                              .values_list("pk", "canonical_id")), [(stale_alias.pk, legacy.pk)])

        archive_submission(self.owner, platform=platform, key="213817", handle=account.handle)
        archive_submission(self.owner, platform=platform, url=questions[32]["questionUrl"], handle=account.handle)
        archive_submission(self.owner, platform=platform, key="213999", handle=account.handle)
        page = self.client.get(self.tracker, {"kind": "nowcoder", "account": account.pk})
        row = next(iter(page.context["page_obj"]))
        self.assertEqual([task.label for task in row["tasks"] if task.solved], ["1", "33"])
        self.assertContains(page, "33 网络流题 33，已 AC")

        self.assertTrue(contest_center.queue_source(contest_center.TRACKER, platform,
                                                   timezone.now() + timedelta(minutes=16)))
        self.run_next([payload])
        self.assertEqual(contest.tasks.count(), 47)
        self.assertEqual(Contest.objects.filter(platform=platform).count(), 1)

    def test_nowcoder_existing_conflicting_alias_does_not_stop_publication(self):
        platform = Platform.NOWCODER
        original = Problem.objects.create(platform=platform, key="1001")
        stale_alias = Problem.objects.create(platform=platform, key="84:a", canonical=original)
        self.assertTrue(contest_center.queue_source(contest_center.TRACKER, platform))
        job, _ = self.run_next([{"data": {"totalCount": 1, "papers": [
            {"id": 84, "name": "牛客周赛", "questions": [
                {"index": "A", "problemId": 1002, "name": "确认为另一道题"},
                {"questionUrl": "https://ac.nowcoder.com/acm/contest/84/B", "problemId": 1003, "name": "链接提供题号"},
                {"questionUrl": "https://example.com/practice/" + "a" * 32, "problemId": 1004, "name": "回退到原题"},
            ]}
        ]}}])
        job.refresh_from_db()
        self.assertEqual(job.status, SyncJob.Status.SUCCESS)
        tasks = Contest.objects.get(key="84").tasks
        self.assertEqual(list(tasks.values_list("label", "problem__key")), [
            ("A", "1002"), ("B", "1003"), ("3", "1004"),
        ])
        self.assertEqual(tasks.get(label="3").url, "https://ac.nowcoder.com/acm/problem/1004")
        stale_alias.refresh_from_db()
        self.assertEqual(stale_alias.canonical_id, original.pk)
        self.assertEqual(Problem.objects.get(platform=platform, key="84:b").canonical.key, "1003")

    def test_qoj_private_roster_is_visible_only_to_correct_owner_and_paginated(self):
        account = self.account(Platform.QOJ, "private")
        for i in range(23):
            Contest.objects.create(platform=Platform.QOJ, key=str(i + 1), title=f"ICPC 2025 {i}",
                                   tracker_category="ICPC", url=f"https://qoj.ac/contest/{i + 1}")
        secret = Contest.objects.create(platform=Platform.QOJ, key="5", title="Private contest",
                                        account=account, url="https://qoj.ac/contest/5")
        problem = Problem.objects.create(platform=Platform.QOJ, key="62")
        ContestProblem.objects.create(contest=secret, position=1, problem=problem, title="Secret problem",
                                      label="A", url="https://qoj.ac/problem/62")
        url = {"kind": "icpc", "category": "ICPC"}
        page = self.client.get(self.tracker, url)
        self.assertEqual(len(page.context["page_obj"]), 20)
        page = self.client.get(self.tracker, {**url, "account": account.pk, "q": "Secret problem"})
        self.assertContains(page, "Private contest")
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.tracker, {**url, "account": account.pk}).status_code, 404)
        self.assertNotContains(self.client.get(self.tracker, {**url, "q": "Secret problem"}), "Private contest")
