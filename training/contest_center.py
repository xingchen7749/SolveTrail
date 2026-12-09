"""Schedule and run contest-center tasks through the existing catalog queue."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from . import update_schedules, calendar_sources, catalog, contest_progress, tracker_sources
from .archive import build_entry, lock_nowcoder_catalog, remember_nowcoder_alias
from .contest_sources import contest_key, contest_questions, contest_url
from .credentials import load_session, numeric_uid
from .models import (CatalogJob, Contest, ContestCenterSource, ContestParticipation, ContestProblem, Platform,
                     PlatformAccount, Problem, ProblemMetadata, SyncJob, UpdateSchedule)
from .platforms import InputError, resolve_problem
from .sync_adapters.common import SyncError, timestamp
from .sync_adapters.transport import LuoguRosterRestricted, QojContestLoginRequired
from .xcpc_metadata import qoj_updates

SHANGHAI = ZoneInfo("Asia/Shanghai")
CALENDAR, TRACKER, PROGRESS = catalog.CENTER_KINDS
PROGRESS_PLATFORMS = calendar_sources.PLATFORMS
STATUS = SyncJob.Status
BACKOFF = (timedelta(minutes=5), timedelta(minutes=10))


@transaction.atomic
def queue_source(kind, platform, now=None, *, slot=None, force=False):
    platforms = calendar_sources.PLATFORMS if kind == CALENDAR else tracker_sources.KINDS.values()
    if kind not in (CALENDAR, TRACKER) or platform not in platforms:
        raise InputError("不支持此赛事来源。")
    now = now or timezone.now()
    source, _ = ContestCenterSource.objects.select_for_update().get_or_create(kind=kind, platform=platform)
    if slot and source.scheduled_at and source.scheduled_at >= slot:
        return False
    if slot:
        source.scheduled_at = slot
        source.save(update_fields=["scheduled_at"])
    cooldown = timedelta(seconds=60 if source.error else 900)
    if not force and slot is None and source.attempted_at and now - source.attempted_at < cooldown:
        return False
    state = None
    if kind == TRACKER and platform in tracker_sources.ARCHIVE_PLATFORMS:
        previous = CatalogJob.objects.filter(kind=kind, platform=platform, account__isnull=True).first()
        if previous and previous.status == STATUS.FAILED and previous.state.get("page"):
            state = previous.state.copy()
            state.pop("failures", None)
    job = catalog.enqueue(None, kind, platform, state=state)
    if job.attempt_id is None:
        source.attempted_at = now
        source.save(update_fields=["attempted_at"])
    return True


@transaction.atomic
def queue_progress(account, key="", scheduled_for=None):
    account = PlatformAccount.objects.select_for_update(of=("self",)).select_related("owner").filter(pk=account.pk).first()
    if account is None:
        if scheduled_for:
            return False
        raise InputError("平台账号已删除。")
    if account.platform not in PROGRESS_PLATFORMS or not account.owner.is_active:
        raise InputError("此账号不支持参赛核验。")
    attempts = CatalogJob.objects.filter(kind=PROGRESS, account=account)
    if scheduled_for and attempts.filter(scheduled_for=scheduled_for).exists():
        return False
    active = attempts.filter(status__in=catalog.ACTIVE)
    if active.exists() and (not key or active.filter(Q(key="") | Q(key=key)).exists()):
        if not key and not scheduled_for:
            active.filter(key="", next_attempt_at__isnull=False).update(next_attempt_at=None)
        return False
    previous = attempts.filter(key=key).first()
    state = {"pending": {key: {}}, "history_done": True} if key else {}
    if previous and previous.status == STATUS.FAILED:
        state = previous.state.copy()
        if state.get("failed"):
            state.setdefault("pending", {}).update(state.pop("failed"))
        if key and not state.get("pending"):
            state["pending"] = {key: {}}
            state["history_done"] = True
        state.pop("errors", None)
        state.pop("checked", None)
    catalog.enqueue(account.owner, PROGRESS, account.platform, key, account=account,
                    scheduled_for=scheduled_for, state=state)
    return True


def schedule_due(now=None):
    now = now or timezone.now()
    local = now.astimezone(SHANGHAI)
    today = local.date()
    if local.hour < 6:
        slot = datetime.combine(today - timedelta(days=1), time(18), SHANGHAI)
    else:
        slot = datetime.combine(today, time(18 if local.hour >= 18 else 6), SHANGHAI)
    for kind in UpdateSchedule.Kind.values:
        update_schedules.dispatch_due(kind, now)
    pending = set(ContestCenterSource.objects.filter(kind=TRACKER, scheduled_at__gte=slot)
                  .values_list("platform", flat=True))
    for platform in set(tracker_sources.KINDS.values()) - pending:
        queue_source(TRACKER, platform, now, slot=slot)
    if local.hour >= 4:
        # Limit queued automatic work, while reserving the worker for interactive work between slices.
        CatalogJob.objects.filter(kind=PROGRESS, status=STATUS.QUEUED, scheduled_for__lt=today).update(
            scheduled_for=today, attempts=0, next_attempt_at=now,
        )
        running = CatalogJob.objects.filter(kind=PROGRESS, scheduled_for__isnull=False, status__in=catalog.ACTIVE)
        capacity = max(0, 3 - running.count())
        accounts = (PlatformAccount.objects.filter(owner__is_active=True, platform__in=PROGRESS_PLATFORMS)
                    .exclude(pk__in=CatalogJob.objects.filter(kind=PROGRESS).filter(
                        Q(scheduled_for=today) | Q(status__in=catalog.ACTIVE)).values("account_id"))
                    .order_by("pk")[:capacity])
        for account in accounts:
            queue_progress(account, scheduled_for=today)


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
        from .models import CatalogProblem
        # Avoid changing the preferred public title/link of tasks reused across events.
        public = {task.problem_id: task for task in reversed(selected)}
        CatalogProblem.objects.bulk_create([
            CatalogProblem(source="contest", problem_id=task.problem_id, title=task.title, url=task.url)
            for task in public.values()
        ], batch_size=500, ignore_conflicts=True)
    return contests


def cf_tracker_step(job, request, state):
    if not state.get("indexed"):
        entries = tracker_sources.cf_catalog(request)
        if not entries:
            raise SyncError("Codeforces 比赛目录暂不可读取。")
        state.update(indexed=True, checked=[], failures={})
        return lambda: len(publish_rosters(job, entries)), False
    candidates = (Contest.objects.filter(platform=job.platform, account__isnull=True, tracker_category__gt="")
                  .filter(Q(tracker_checked_at__isnull=True) |
                          Q(tracker_start__gte=job.created_at - timedelta(days=7),
                            tracker_checked_at__lt=job.created_at - timedelta(days=1)))
                  .exclude(key__in=state["checked"]).order_by("-tracker_start", "pk"))
    contest = candidates.first()
    if not contest or len(state["checked"]) >= 32:
        return lambda: 0, True
    group = [contest]
    cat = contest.tracker_category
    if cat in ("Div. 1", "Div. 2") and contest.tracker_start:
        opposite = "Div. 2" if cat == "Div. 1" else "Div. 1"
        same = [row for row in Contest.objects.filter(
            platform=job.platform, account__isnull=True, tracker_category=opposite,
            tracker_start=contest.tracker_start) if tracker_sources.pair_name(row.title) ==
            tracker_sources.pair_name(contest.title)]
        if len(same) == 1:
            group = sorted([contest, *same], key=lambda row: row.tracker_category)
    state["checked"].extend(row.key for row in group)
    try:
        entries = [tracker_sources.cf_roster(request, row) for row in group]
    except SyncError as error:
        state["failures"][contest.key] = str(error)
        return lambda: 0, False

    def publish():
        contests = publish_rosters(job, entries, complete_roster=True)
        Contest.objects.filter(pk__in=[row.pk for row in contests.values()]).update(tracker_checked_at=timezone.now())
        if len(group) == 2:
            first, second = (list(ContestProblem.objects.filter(contest=contests[row.key])) for row in group)
            pairs = tracker_sources.paired_tasks(first, second)
            for task, equivalent in pairs:
                task.tracker_equivalent_id = equivalent
            ContestProblem.objects.bulk_update(second, ["tracker_equivalent"])
        return len(group)
    return publish, False


def archive_index_step(job, request, state, now, refresh_head):
    platform = job.platform
    pending = state.setdefault("rosters", [])
    page = state.get("page", 1)
    reading = 1 if refresh_head else page
    events, more = tracker_sources.archive_page(platform, request, reading)
    keys = [event["key"] for event in events]
    if more and reading > 1 and keys == state.get("last_page"):
        raise SyncError("比赛目录分页未前进。")
    if reading == 1:
        state["head_at"] = now.timestamp()
    if not refresh_head:
        state.update(page=reading + 1 if more else 0, last_page=keys if more else [])
    events = sorted((item for item in events if item["end"] <= now.timestamp()),
                    key=lambda item: item["start"], reverse=True)
    entries = [tracker_sources.header(platform, item["key"], item["title"], item["start"]) for item in events]
    visible = Contest.objects.filter(platform=platform, key__in=keys, tracker_checked_at__isnull=False)
    counts = {item["key"]: item["problem_count"] for item in events if item.get("problem_count")}
    incomplete = list(visible.annotate(size=Count("tasks")).filter(key__in=counts).values_list("pk", "key", "size"))
    stale = [pk for pk, key, size in incomplete if size < counts[key]]
    visible = visible.exclude(pk__in=stale)
    scopes = Q(account__isnull=True)
    if job.account_id:
        scopes |= Q(account_id=job.account_id)
    checked = dict(visible.filter(scopes).values_list("key", "tracker_checked_at"))
    queued = {item["key"] for item in pending}
    upcoming = [item for item in events if item["key"] not in queued and
                (item["key"] not in checked or
                 (item["end"] >= (now - timedelta(days=7)).timestamp() and
                  checked[item["key"]] < now - timedelta(days=1)))]
    pending[:0] = upcoming

    def publish_index():
        if stale:
            Contest.objects.filter(pk__in=stale, tracker_checked_at__lte=now).update(tracker_checked_at=None)
        return 0 if job.account_id else len(publish_rosters(job, entries))

    return publish_index, not pending and not state["page"]


def archive_tracker_step(job, request, state):
    platform = job.platform
    pending = state.get("rosters")
    now = timezone.now()
    # Long backfills still pick up recently ended contests.
    refresh_head = now.timestamp() - state.get("head_at", now.timestamp()) >= 12 * 3600
    if refresh_head or (not pending and state.get("page", 1)):
        return archive_index_step(job, request, state, now, refresh_head)
    if not pending:
        return lambda: 0, True
    item = pending.pop(0)
    key = item["key"]
    try:
        title, rows, complete = tracker_sources.archive_roster(platform, key, request, item.get("problem_count"))
        if not rows and platform == Platform.LUOGU and not job.account_id:
            return lambda: 0, False
        identities = {resolve_problem(platform, row.key, row.url).key for row in rows}
        if not rows or len(identities) != len(rows) or len({row.label for row in rows}) != len(rows):
            raise SyncError("比赛题单待补全。")
        previous = ContestProblem.objects.filter(contest__platform=platform, contest__key=key,
                                                 contest__account_id=job.account_id)
        if not set(previous.values_list("problem__key", flat=True)) <= identities:
            raise SyncError("比赛题单缺少已收录的题目。")
    except LuoguRosterRestricted:
        return lambda: 0, False
    except (SyncError, InputError, ValueError, AttributeError, KeyError, TypeError) as exc:
        if isinstance(exc, SyncError) and exc.retryable and job.attempts < len(BACKOFF):
            raise
        # One inaccessible roster must not prevent subsequent pages from being published.
        state.setdefault("failures", {})[key] = str(exc) if isinstance(exc, SyncError) else "比赛题单待补全。"
        return lambda: 0, False

    def publish():
        entry = tracker_sources.header(platform, key, title if title != key else item["title"], item["start"])
        entry["rows"] = rows  # Preserve the platform's roster order.
        contest = publish_rosters(job, [entry])[key]
        contest.tracker_checked_at = now if complete else None
        contest.save(update_fields=["tracker_checked_at"])
        return 1

    return publish, False


def tracker_step(job, request, state):
    if job.platform in tracker_sources.ARCHIVE_PLATFORMS:
        return archive_tracker_step(job, request, state)
    if job.platform == Platform.CODEFORCES:
        return cf_tracker_step(job, request, state)
    if job.platform == Platform.ATCODER:
        entries = tracker_sources.atcoder_catalog(request)
        return lambda: len(publish_rosters(job, entries)), True
    if job.platform == Platform.NOWCODER:
        page = state.get("page", 1)
        entries, more = tracker_sources.nowcoder_catalog(request, page)
        keys = [row["key"] for row in entries]
        if (not entries and (page == 1 or more)) or (entries and state.get("keys") == keys):
            raise SyncError("牛客 Tracker 分页未返回有效目录。")
        state.update(page=page + 1, keys=keys)
        return lambda: len(publish_rosters(job, entries)), not more
    if "queue" not in state:
        state["queue"] = [["21", 1], ["205", 1], ["212", 1]]
        state["visited"] = []
        state["rosters"] = []
    if state["queue"]:
        key, depth = state["queue"].pop(0)
        if len(state["visited"]) >= 150:
            raise SyncError("QOJ 分类目录超过读取上限。")
        entries, children = tracker_sources.qoj_category(request, key)
        state["visited"].append(key)
        if depth:
            known = set(state["visited"]) | {item[0] for item in state["queue"]}
            state["queue"].extend([child, depth - 1] for child in children if child not in known)
        for entry in entries:
            if job.account_id:
                needs_detail = not entry["rows"] or bool(
                    set(entry["labels"]) - {row.label.upper() for row in entry["rows"]})
            else:
                needs_detail = not (entry["rows"] or entry["labels"])
            if needs_detail and entry["key"] not in state["rosters"]:
                state["rosters"].append(entry["key"])
        return lambda: len(publish_rosters(job, entries)), False
    if state["rosters"]:
        key = state["rosters"].pop(0)
        if not job.account_id and Contest.objects.filter(
            platform=job.platform, key=key, account__isnull=True, tracker_seen_at=job.created_at,
        ).exclude(tracker_labels=[]).exists():
            return lambda: 0, False
        try:
            title, rows = contest_questions(job.platform, key, request)
            if not rows:
                raise SyncError("QOJ 比赛题目暂不可读取。")
        except QojContestLoginRequired as error:
            if job.account_id:
                state.setdefault("failures", {})["登录与权限"] = str(error)
            return lambda: 0, False
        except SyncError as error:
            state.setdefault("failures", {})[key] = str(error)
            return lambda: 0, False
        parsed = tracker_sources.header(job.platform, key, title, rows=rows)
        return lambda: len(publish_rosters(job, [parsed])), False
    if job.account_id:
        return lambda: 0, True
    if not Contest.objects.filter(platform=job.platform, account__isnull=True, tracker_seen_at=job.created_at).exists():
        raise SyncError("QOJ 目录中未找到可识别的比赛。")
    candidates = Problem.objects.filter(platform=job.platform, contestproblem__contest__account__isnull=True,
                                        contestproblem__contest__tracker_category__gt="").distinct()
    if not candidates.exists():
        return lambda: 0, True
    try:
        metadata = qoj_updates(candidates, request)
    except SyncError as error:
        state.setdefault("failures", {})["榜单"] = str(error)
        metadata = []

    def publish_metadata():
        ProblemMetadata.objects.bulk_create(metadata, batch_size=500, update_conflicts=True,
                                            unique_fields=["source", "problem"],
                                            update_fields=["tags", "difficulty", "scale", "evidence", "updated_at"])
        return 0
    return publish_metadata, True


def progress_step(job, request, state, now):
    account = job.account
    pending = state.setdefault("pending", {})
    checked = state.setdefault("checked", [])
    history = state.setdefault("history", {})
    if "since" not in state:
        last = CatalogJob.objects.filter(account=account, kind=PROGRESS, key="", status=STATUS.SUCCESS).first()
        state["since"] = int((last.created_at - timedelta(days=7)).timestamp()) if last else None
        if not job.key:
            pending.update({row.key: row.hints for row in account.participations.filter(
                Q(complete=False) | Q(ends_at__gte=now - timedelta(days=7))) if row.key not in pending})
    if not pending and not state.get("history_done"):
        hints, state["history_done"] = contest_progress.history_page(account, request, history, state["since"])
        headers = history.get("headers", {})
        pending.update({key: hints[key] for key in sorted(hints, key=lambda key: (
            headers.get(key, {}).get("start", 0), key), reverse=True) if key not in checked})
        return lambda: 0, False
    if not pending:
        return lambda: 0, True

    headers = history.get("headers", {})
    key = state.get("current") or max(pending, key=lambda key: (
        headers.get(key, {}).get("start") or pending[key].get("start") or 0, key))
    state["current"] = key
    hints = pending[key]
    row = account.participations.filter(key=key).first()
    if (row and row.complete and not job.key and row.ends_at < now - timedelta(days=7) and
            row.checked_at and row.checked_at >= row.ends_at):
        checked.append(key)
        pending.pop(key)
        state.pop("current")
        return lambda: 0, False
    if state.get("hydrating") != key and state.get("roster_pending") != key:
        hints = {**(row.hints if row else {}), **hints}
        item, items = contest_progress.lookup(account.platform, key, request, history.get("headers", {}),
                                              hints, private=bool(account.encrypted_session))
        start, end = timestamp(item["start"]), timestamp(item["end"])
        if row is None:
            row = ContestParticipation(account=account, key=key)
        elif row.starts_at != start or row.ends_at != end:
            row.evidence = {}
        row.title, row.starts_at, row.ends_at = item["title"], start, end
        row.hints = hints
        row.attended = row.attended or hints.get("attended", False)
        known_roster = False
        if account.platform == Platform.CODEFORCES:
            existing = Contest.objects.filter(platform=account.platform, account__isnull=True, key=key,
                                              tracker_checked_at__isnull=False).first()
            if existing:
                row.roster = [{"key": task.problem.key, "label": task.label, "title": task.title, "url": task.url}
                              for task in existing.tasks.select_related("problem")]
                known_roster = bool(row.roster)
        if items:
            row.roster = contest_progress.roster(account.platform, key, items)
            state.update(hydrating=key, evidence={})
        elif known_roster or (account.platform == Platform.CODEFORCES and row.roster and row.complete):
            state.update(hydrating=key, evidence={})
        else:
            state["roster_pending"] = key
        return row.save, False
    if state.get("roster_pending") == key:
        rows = contest_progress.read_roster(account.platform, key, request)
        row.roster = contest_progress.roster(account.platform, key, rows)
        state.pop("roster_pending")
        state.update(hydrating=key, evidence={})
        return row.save, False
    acs, attended, done, note = contest_progress.evidence_page(account, row, request, state["evidence"])
    contest_progress.merge_acs(row, acs)
    row.attended = row.attended or attended
    if done:
        row.checked_at = now
        row.note = note or ("" if row.attended else "未找到正式参赛记录。")
        row.complete = not note and row.ends_at <= now and not any(
            result.get("unknown") and not result.get("during") for result in row.evidence.values())
        if job.key and not row.attended:
            state.setdefault("errors", {})[key] = row.note
        checked.append(key)
        pending.pop(key)
        for field in ("current", "hydrating", "evidence"):
            state.pop(field, None)

    def publish():
        row.save()
        return int(done)
    return publish, False


@transaction.atomic
def finish_step(job, publish, state, done, error="", *, retry=False):
    if job.account_id:
        PlatformAccount.objects.select_for_update().filter(pk=job.account_id).first()
    active = catalog.current_job(job).select_for_update().first()
    if active is None:
        return
    now = timezone.now()
    active.state = state
    active.next_attempt_at = None
    source = None
    if not job.account_id and job.kind in (CALENDAR, TRACKER):
        source = ContestCenterSource.objects.select_for_update().get(kind=job.kind, platform=job.platform)
    if publish:
        active.fetched += publish() or 0
        if not active.scheduled_for:
            active.attempts = 0
    if retry and active.attempts < len(BACKOFF):
        active.next_attempt_at = now + BACKOFF[active.attempts]
        active.attempts += 1
        done = False
    elif (error and job.kind == PROGRESS and not job.key and not (retry and active.scheduled_for)
          and (key := state.get("current"))):
        state.setdefault("failed", {})[key] = state["pending"].pop(key)
        state.setdefault("errors", {})[key] = error
        for field in ("current", "hydrating", "roster_pending", "evidence"):
            state.pop(field, None)
        if not active.scheduled_for:
            active.attempts = 0
        done = False
    if done:
        active.status = STATUS.FAILED if error else STATUS.SUCCESS
        active.finished_at = now
        if not error:
            active.state = {}
            if job.kind == TRACKER and job.platform not in tracker_sources.ARCHIVE_PLATFORMS:
                Contest.objects.filter(platform=job.platform, account_id=job.account_id, tracker_category__gt="").exclude(
                    tracker_seen_at=job.created_at).update(tracker_category="")
    else:
        active.status = STATUS.QUEUED
        active.next_attempt_at = active.next_attempt_at or now
    active.error = error
    active.save(update_fields=["state", "status", "fetched", "attempts", "next_attempt_at", "error", "finished_at"])
    if source and done:
        source.error = error
        if not error:
            source.updated_at = now
        source.save(update_fields=["error", "updated_at"])


def run_center_job(job, client):
    from copy import deepcopy

    now = timezone.now()
    state = deepcopy(job.state)
    account = job.account

    def heartbeat():
        if not catalog.current_job(job).update(heartbeat_at=timezone.now()):
            raise SyncError("任务已被新的执行批次替代。")

    try:
        session = None
        if account:
            if account.owner_id != job.owner_id or not account.owner.is_active:
                raise InputError("平台账号归属无效。")
            if job.kind == PROGRESS and job.platform in {Platform.NOWCODER, Platform.LUOGU}:
                numeric_uid(account.handle)
            if job.kind == TRACKER and job.platform == Platform.LUOGU and not account.encrypted_session:
                raise InputError("请先保存洛谷账号会话。")
            if account.encrypted_session and job.platform in {Platform.LUOGU, Platform.QOJ}:
                session = load_session(account)

        def request(url, *, private=False, **kwargs):
            use_session = private or (job.kind == TRACKER and account and not kwargs.get("anonymous_luogu"))
            if job.kind == TRACKER and job.platform == Platform.LUOGU and not account:
                kwargs["anonymous_luogu"] = True
            return client.request(job.platform, url, before_request=heartbeat, **kwargs,
                                  session=session if use_session else None)

        if job.kind == CALENDAR:
            items = calendar_sources.read_calendar(job.platform, request, now)

            def publish():
                ContestCenterSource.objects.filter(kind=CALENDAR, platform=job.platform).update(items=items)
                return len(items)

            done = True
        elif job.kind == TRACKER:
            publish, done = tracker_step(job, request, state)
        else:
            publish, done = progress_step(job, request, state, now)

        def commit():
            if account:
                current = PlatformAccount.objects.select_for_update(of=("self",)).filter(
                    pk=account.pk, owner_id=account.owner_id, owner__is_active=True, platform=job.platform,
                    handle=account.handle, encrypted_session=account.encrypted_session)
                if not current.exists():
                    raise InputError("同步期间账号或会话已变更，请重新同步。")
                if session:
                    session.check_current(lock=True)
            return publish()

        errors = state.get("errors") or state.get("failures") or {}
        error = "；".join(f"{key}：{value}" for key, value in errors.items())[:300] if done else ""
        finish_step(job, commit, state, done, error)
    except (InputError, SyncError, KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError) as exc:
        error = str(exc) if isinstance(exc, (InputError, SyncError)) else "上游赛事数据格式有变化。"
        failure = deepcopy(job.state)
        if state.get("current"):
            failure["current"] = state["current"]
            failure.setdefault("pending", state["pending"])
        finish_step(job, None, failure, True, error[:300], retry=isinstance(exc, SyncError) and exc.retryable)
