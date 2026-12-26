import re
from datetime import datetime, timedelta
from uuid import uuid4

from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from training.contests.contest_sources import (
    CONTEST_HOSTS, contest_index, contest_key, contest_questions, contest_url,
)
from training.credentials import load_session
from training.models import (
    CatalogJob, CatalogProblem, Contest, ContestProblem, Platform, PlatformAccount, Problem, SyncJob,
)
from training.platforms import InputError, resolve_problem
from training.services.archive import build_entry, get_problem, lock_nowcoder_catalog, remember_nowcoder_alias
from training.sync_adapters.common import SyncError, timestamp

ACTIVE = (SyncJob.Status.QUEUED, SyncJob.Status.RUNNING)
STALE_AFTER = timedelta(minutes=3)
CENTER_KINDS = (CatalogJob.Kind.CALENDAR, CatalogJob.Kind.TRACKER, CatalogJob.Kind.PROGRESS)


def visible_contests(user):
    return Contest.objects.filter(Q(account__isnull=True) | Q(account__owner=user))


@transaction.atomic
def enqueue(owner, kind, platform, key="", *, account=None, scheduled_for=None, state=None):
    if account is not None:
        if not PlatformAccount.objects.select_for_update().filter(pk=account.pk, owner=owner, platform=platform).exists():
            raise InputError("请选择自己的平台账号。")
    if kind not in CatalogJob.Kind.values:
        raise InputError("不支持的目录任务类型。")
    if kind in (CatalogJob.Kind.CONTESTS, CatalogJob.Kind.CONTEST) and platform not in CONTEST_HOSTS:
        raise InputError("该平台暂无比赛目录来源。")
    if owner is None and (kind not in {CatalogJob.Kind.CALENDAR, CatalogJob.Kind.TRACKER} or key):
        raise InputError("任务需要本人账号。")
    scope = f"{kind}/{platform}/{key}/{account.pk if account else ''}/"
    return CatalogJob.objects.get_or_create(
        scope=scope, status__in=ACTIVE,
        defaults={"owner": owner, "kind": kind, "platform": platform, "key": key, "account": account,
                  "scheduled_for": scheduled_for, "state": state or {}},
    )[0]


@transaction.atomic
def claim_next():
    now = timezone.now()
    stale = CatalogJob.objects.filter(status=SyncJob.Status.RUNNING, heartbeat_at__lt=now - STALE_AFTER)
    center = stale.filter(kind__in=CENTER_KINDS)
    center.filter(scheduled_for__isnull=True).update(
        status=SyncJob.Status.QUEUED, attempt_id=None, next_attempt_at=now,
    )
    for interrupted in center.exclude(scheduled_for__isnull=True).select_for_update(skip_locked=True):
        delay = {0: timedelta(minutes=5), 1: timedelta(minutes=10)}.get(interrupted.attempts)
        interrupted.attempt_id = None
        interrupted.error = "自动比赛检查中断。"
        if delay:
            interrupted.next_attempt_at = now + delay
            interrupted.attempts += 1
            interrupted.status = SyncJob.Status.QUEUED
        else:
            interrupted.status = SyncJob.Status.FAILED
            interrupted.finished_at = now
        interrupted.save(update_fields=["attempt_id", "error", "next_attempt_at", "attempts", "status", "finished_at"])
    stale.exclude(kind__in=CENTER_KINDS).update(
        status=SyncJob.Status.FAILED, finished_at=now, error="目录更新中断，请再次提交。",
    )
    job = (CatalogJob.objects.select_for_update(skip_locked=True).filter(status=SyncJob.Status.QUEUED)
           .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
           .order_by(Coalesce("next_attempt_at", "created_at"), "pk").first())
    if job:
        job.status = SyncJob.Status.RUNNING
        job.attempt_id = uuid4()
        job.heartbeat_at = now
        job.next_attempt_at = None
        job.save(update_fields=["status", "attempt_id", "heartbeat_at", "next_attempt_at"])
    return job


def current_job(job):
    return CatalogJob.objects.filter(pk=job.pk, status=SyncJob.Status.RUNNING, attempt_id=job.attempt_id)


def publish_index(platform, rows):
    if not rows:
        raise SyncError("比赛目录未返回可识别的比赛。")
    entries = [Contest(platform=platform, key=key, title=title[:250], url=contest_url(platform, key))
               for key, title in dict(rows).items() if re.fullmatch(r"[A-Za-z0-9_-]{1,120}", key)]
    if not entries:
        raise SyncError("比赛目录中找不到有效编号。")
    Contest.objects.bulk_create(entries, batch_size=500, update_conflicts=True,
                                unique_fields=["platform", "key", "account"], update_fields=["title", "url"])
    return len(entries)


def publish_contest(job, title, rows):
    if not rows:
        raise SyncError("比赛题单为空或暂不可访问，已保留旧数据。")
    contest, _ = Contest.objects.update_or_create(
        platform=job.platform, key=job.key, account_id=job.account_id,
        defaults={"title": title[:250], "url": contest_url(job.platform, job.key)},
    )
    if job.platform == Platform.NOWCODER:
        lock_nowcoder_catalog()
    details = {(task.problem_id, task.label): task for task in contest.tasks.all()}
    tasks = []
    for position, row in enumerate(rows, 1):
        ref = resolve_problem(job.platform, row.key, row.url)
        problem = get_problem(ref, "" if job.account_id else row.title[:250])
        label = (row.label or str(position))[:40]
        previous = details.get((problem.pk, label))
        tasks.append(ContestProblem(contest=contest, problem=problem, position=position, label=label,
                                    title=row.title[:250], url=ref.original_url or ref.url,
                                    difficulty=row.difficulty[:60] or (previous.difficulty if previous else ""),
                                    difficulty_source=row.scale[:40] or (previous.difficulty_source if previous else ""),
                                    tracker_equivalent_id=previous.tracker_equivalent_id if previous else None))
    contest.tasks.all().delete()
    ContestProblem.objects.bulk_create(tasks)
    if not job.account_id:
        visible = {task.problem_id: task for task in tasks}
        CatalogProblem.objects.bulk_create([
            CatalogProblem(source="contest", problem_id=task.problem_id, title=task.title or task.problem.key,
                           url=task.url)
            for task in visible.values()
        ], update_conflicts=True, unique_fields=["source", "problem"], update_fields=["title", "url", "updated_at"])
    return len(tasks)


def publish_rosters(job, entries, *, complete_roster=False):
    """Upsert contest membership and complete rosters without removing existing contest links."""
    platform = job.platform
    if platform == Platform.NOWCODER:
        lock_nowcoder_catalog()
    entries = {contest_key(platform, entry["key"]): entry for entry in entries}
    stored_labels = {}
    if platform == Platform.QOJ:
        stored_labels = dict(Contest.objects.filter(platform=platform, account_id=job.account_id, key__in=entries)
                             .values_list("key", "tracker_labels"))
    contests = [Contest(platform=platform, key=key, account_id=job.account_id, title=item["title"][:250],
                        url=contest_url(platform, key), tracker_category=item["category"],
                        tracker_labels=item.get("labels") or stored_labels.get(key, []),
                        tracker_start=timestamp(item["start"]) if item["start"] and not isinstance(
                            item["start"], datetime) else item["start"] or None,
                        tracker_seen_at=job.created_at) for key, item in entries.items()]
    Contest.objects.bulk_create(contests, batch_size=500, update_conflicts=True,
                                unique_fields=["platform", "key", "account"],
                                update_fields=["title", "url", "tracker_category", "tracker_labels",
                                               "tracker_start", "tracker_seen_at"])
    contests = {c.key: c for c in Contest.objects.filter(platform=platform, account_id=job.account_id,
                                                       key__in=entries).prefetch_related("tasks")}
    qualified = {}
    refs = {}
    for key, entry in entries.items():
        existing = list(contests[key].tasks.all())
        rows = entry["rows"]
        if not rows:
            continue
        if platform in {Platform.CODEFORCES, Platform.QOJ} and not complete_roster:
            # The public problemset often omits tasks present in a verified standings roster.
            old = {task.label.casefold() for task in existing}
            new = {row.label.casefold() for row in rows}
            if not old <= new:
                continue
        tasks = []
        for row in rows:
            practice = None
            if platform == Platform.NOWCODER:
                ref = resolve_problem(platform, row.key)
                link = resolve_problem(platform, url=row.url)
                if link.key != ref.key and len(link.key) == 32 and ":" not in link.key:
                    practice = link
                    refs[practice.key] = practice
                if row.contest_alias and ref.key.isdecimal() and len(ref.key) != 32:
                    conflicting_alias = Problem.objects.filter(
                        platform=platform, key=row.contest_alias, canonical__isnull=False,
                    ).exclude(canonical__key=ref.key).exists()
                    if not conflicting_alias:
                        remember_nowcoder_alias(build_entry(platform=platform, key=ref.key, title=row.title[:250]),
                                                row.contest_alias)
            else:
                ref = resolve_problem(platform, row.key, row.url)
            refs[ref.key] = ref
            tasks.append((ref, row, practice))
        qualified[key] = (tasks, existing)
    Problem.objects.bulk_create([Problem(platform=platform, key=key, url=ref.url)
                                 for key, ref in refs.items()], batch_size=500, ignore_conflicts=True)
    problems = {p.key: p for p in Problem.objects.filter(platform=platform, key__in=refs).select_related("canonical")}
    selected = []
    for key, (tasks, existing) in qualified.items():
        old = {(task.problem_id, task.label): task for task in existing}
        for i, (ref, row, practice) in enumerate(tasks, 1):
            problem = problems[ref.key]
            pid = problem.canonical_id if platform == Platform.NOWCODER and problem.canonical_id else problem.pk
            previous = old.get((pid, row.label))
            equivalent_id = previous.tracker_equivalent_id if previous else None
            if platform == Platform.NOWCODER:
                equivalent_id = problems[practice.key].pk if practice else None
            selected.append(ContestProblem(
                contest_id=contests[key].pk, problem_id=pid, position=i,
                label=(row.label or str(i))[:40], title=row.title[:250],
                url=row.url if platform == Platform.NOWCODER else ref.original_url or ref.url,
                difficulty=row.difficulty[:60] or (previous.difficulty if previous else ""),
                difficulty_source=row.scale[:40] if row.difficulty else (previous.difficulty_source if previous else ""),
                tracker_equivalent_id=equivalent_id,
            ))
    ContestProblem.objects.filter(contest_id__in=[contests[key].pk for key in qualified]).delete()
    ContestProblem.objects.bulk_create(selected, batch_size=500)
    if not job.account_id:
        # Avoid changing the preferred public title/link of tasks reused across events.
        public = {task.problem_id: task for task in reversed(selected)}
        CatalogProblem.objects.bulk_create([
            CatalogProblem(source="contest", problem_id=task.problem_id, title=task.title, url=task.url)
            for task in public.values()
        ], batch_size=500, ignore_conflicts=True)
    return contests


def run_job(job, client):
    if job.kind in CENTER_KINDS:
        from training.contests.contest_center import run_center_job
        return run_center_job(job, client)
    try:
        account = job.account
        if account and account.owner_id != job.owner_id:
            raise InputError("平台账号归属无效。")
        session = load_session(account) if account else None

        def heartbeat():
            if not current_job(job).update(heartbeat_at=timezone.now()):
                raise SyncError("目录更新已中断。")

        def request(url, **kwargs):
            return client.request(job.platform, url, before_request=heartbeat, session=session, **kwargs)

        if job.kind == CatalogJob.Kind.CONTESTS:
            rows = contest_index(job.platform, request)
            publish = lambda: publish_index(job.platform, rows)
        elif job.kind == CatalogJob.Kind.CONTEST:
            title, rows = contest_questions(job.platform, job.key, request)
            publish = lambda: publish_contest(job, title, rows)
        else:
            raise InputError("不支持的目录任务类型。")

        with transaction.atomic():
            active = current_job(job).select_for_update().first()
            if active is None:
                return
            if session:
                session.check_current(lock=True)
            active.fetched = publish()
            active.status = SyncJob.Status.SUCCESS
            active.finished_at = timezone.now()
            active.save(update_fields=["fetched", "status", "finished_at"])
    except (InputError, SyncError) as error:
        current_job(job).update(status=SyncJob.Status.FAILED, finished_at=timezone.now(), error=str(error)[:300])
    except (ValueError, TypeError, KeyError, AttributeError):
        current_job(job).update(status=SyncJob.Status.FAILED, finished_at=timezone.now(), error="上游目录结构有变化。")
