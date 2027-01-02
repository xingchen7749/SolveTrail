from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
import re
from urllib.parse import urlencode

from django.contrib import messages
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from training.contests import calendar_sources, catalog, contest_center, contest_progress, tracker_sources
from training.contests.contest_sources import contest_url, problem_order
from training.models import (
    CatalogJob, ContestCenterSource, ContestParticipation, ContestProblem, Platform, PlatformAccount, Problem,
    ProblemMetadata, Record,
)
from training.platforms import InputError
from training.services import sync
from training.services.analytics import record_activity, render_training_page
from .common import is_valid_site_pk, paginate, training_view

PHASES = (("upcoming", "即将开始"), ("running", "进行中"), ("finished", "最近结束"), ("attended", "已参加"))
TRACKERS = tuple((key, "ICPC / CCPC" if key == "icpc" else platform.label)
                 for key, platform in tracker_sources.KINDS.items())


def timestamp_in_shanghai(value):
    return datetime.fromtimestamp(value, UTC).astimezone(contest_center.SHANGHAI)


def duration_label(seconds):
    minutes = max(1, (seconds + 59) // 60)
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    return "".join(f"{value} {unit}" for value, unit in ((days, "天"), (hours, "小时"), (minutes, "分钟")) if value)


def search_matches(query, *strings):
    from unicodedata import normalize
    return all(term in normalize("NFKC", " ".join(strings)).casefold()
               for term in normalize("NFKC", query).casefold().split())


def snapshot_events(sources, now):
    current = int(now.timestamp())
    for row in sources:
        for raw in row.items:
            start, end = raw["start"], raw["end"]
            phase = "upcoming" if current < start else "running" if current < end else "finished"
            yield {**raw, "platform": row.platform, "platform_name": Platform(row.platform).label,
                   "start_local": timestamp_in_shanghai(start), "end_local": timestamp_in_shanghai(end),
                   "phase": phase}


def event_list(now):
    sources = ContestCenterSource.objects.filter(kind=contest_center.CALENDAR)
    events = []
    current = int(now.timestamp())
    for item in snapshot_events(sources, now):
        start, end = item["start"], item["end"]
        if end < current - 7 * 86400 or start > current + 90 * 86400:
            continue
        item["duration"] = duration_label(end - start)
        item["countdown"] = duration_label((start if item["phase"] == "upcoming" else end) - current)
        events.append(item)
    return sorted(events, key=lambda item: (item["start"], item["platform"], item["key"]))


def contest_api_error(code, message, status=400):
    return JsonResponse({"error": {"code": code, "message": message}}, status=status)


def query_date(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError
    return date.fromisoformat(value)


@csrf_exempt  # Reject every unsafe method with JSON 405 before any data access.
def public_contests(request):
    if request.method != "GET":
        response = contest_api_error("method_not_allowed", "仅支持 GET 请求", 405)
        response["Allow"] = "GET"
        return response

    params = request.GET
    if any(key not in {"start", "end", "platform", "status", "category"} or len(values) != 1
           for key, values in params.lists()):
        return contest_api_error("invalid_parameter", "存在未知或重复的查询参数")
    zone = contest_center.SHANGHAI
    now = timezone.now().astimezone(zone)
    try:
        start = query_date(params["start"]) if "start" in params else now.date()
        end = query_date(params["end"]) if "end" in params else start + timedelta(days=30)
    except (ValueError, OverflowError):
        return contest_api_error("invalid_date", "请使用 YYYY-MM-DD 格式的有效日期")
    if end < start:
        return contest_api_error("invalid_date_range", "结束日期不能早于开始日期")
    if (end - start).days >= 180:
        return contest_api_error("date_range_too_large", "最多查询 180 个自然日")

    platforms = calendar_sources.PLATFORMS
    categories = set()
    if "category" in params:
        categories = {value.strip() for value in params["category"].split(",")}
        supported = {label for platform in platforms for label in tracker_sources.CATEGORIES[platform]}
        if not categories.issubset(supported):
            return contest_api_error("invalid_category", "赛事系列为空或不受支持")
    if "platform" in params:
        selected = {value.strip() for value in params["platform"].split(",")}
        if not selected.issubset(platforms):
            return contest_api_error("invalid_platform", "比赛平台为空或不受支持")
        platforms = [p for p in platforms if p in selected]
    status = params.get("status")
    if status is not None and status not in {"upcoming", "running", "finished"}:
        return contest_api_error("invalid_status", "比赛状态须为 upcoming、running 或 finished")

    rows = ContestCenterSource.objects.filter(kind=contest_center.CALENDAR, platform__in=platforms)
    snapshots = {row.platform: row for row in rows if row.updated_at}
    sources = []
    for platform in platforms:
        row = snapshots.get(platform)
        sources.append({
            "platform": platform, "name": platform.label,
            "updated_at": row.updated_at.astimezone(zone).isoformat() if row else None,
            "state": "unavailable" if not row else "stale" if row.error else "ok",
        })

    lower = datetime.combine(start, time.min, zone)
    results = []
    for item in snapshot_events(snapshots.values(), now):
        if item["end_local"] <= lower or item["start_local"].date() > end:
            continue
        if status and item["phase"] != status:
            continue
        platform, key = item["platform"], item["key"]
        category = tracker_sources.category(platform, key, item["title"])
        if categories and category not in categories:
            continue
        results.append({
            "id": f"{platform}:{key}", "platform": platform, "platform_name": item["platform_name"],
            "contest_key": key, "title": item["title"], "url": contest_url(platform, key),
            "category": category,
            "start_time": item["start_local"].isoformat(), "end_time": item["end_local"].isoformat(),
            "duration_seconds": item["end"] - item["start"], "status": item["phase"],
        })
    results.sort(key=lambda item: (item["start_time"], item["id"]))
    return JsonResponse({
        "version": 1, "timezone": zone.key, "generated_at": now.isoformat(),
        "start": start.isoformat(), "end": end.isoformat(), "count": len(results),
        "sources": sources, "results": results,
    })


def calendar_context(request):
    now = timezone.now()
    events = event_list(now)
    phase = request.GET.get("phase", "upcoming")
    if phase not in dict(PHASES):
        phase = "upcoming"
    platform = request.GET.get("platform", "")
    if platform not in contest_center.PROGRESS_PLATFORMS:
        platform = ""
    query = request.GET.get("q", "").strip()[:100]
    upcoming = [item for item in events if item["phase"] == "upcoming"]
    context = {"phase": phase, "phases": PHASES, "platform": platform, "q": query,
               "platforms": [(p, p.label) for p in contest_center.PROGRESS_PLATFORMS],
               "next_event": next(iter(upcoming), None), "week_count": sum(
                   item["start"] <= now.timestamp() + 7 * 86400 for item in upcoming),
               "running_count": sum(item["phase"] == "running" for item in events)}
    rows = ContestParticipation.objects.filter(account__owner=request.training_owner, attended=True)
    context["has_attended"] = rows.exists()
    if phase == "attended":
        rows = rows.select_related("account").order_by("-ends_at", "pk")
        if platform:
            rows = rows.filter(account__platform=platform)
        matches = [row for row in rows if search_matches(query, row.title, row.account.get_platform_display())]
        page_obj = paginate(request, matches, 12)
        entries = prepare_participations(request.training_owner, page_obj)
        context.update(page_obj=page_obj, participations=entries, days=calendar_sources.timeline(entries))
    else:
        matched = [item for item in events if item["phase"] == phase and (not platform or item["platform"] == platform)
                   and search_matches(query, item["title"], item["platform_name"])]
        if phase in {"finished", "running"}:
            matched.sort(key=lambda item: item["end"], reverse=phase == "finished")
        page_obj = paginate(request, matched, 12)
        context.update(page_obj=page_obj, days=calendar_sources.timeline(page_obj))
    return context


def prepare_participations(owner, participations):
    participations = list(participations)
    if not participations:
        return []
    wanted = defaultdict(set)
    for item in participations:
        wanted[item.account.platform].update(task["key"] for task in item.roster)
    refs = Q(pk__in=[])
    for platform, keys in wanted.items():
        refs |= Q(platform=platform, key__in=keys)
    keys = {(p.platform, p.key): p.canonical_id or p.pk for p in Problem.objects.filter(refs)}
    records = Record.objects.filter(owner=owner, account_id__in={row.account_id for row in participations},
                                    verdict="AC", submitted_at__isnull=False).filter(
        Q(problem_id__in=keys.values()) | Q(problem__canonical_id__in=keys.values())
    ).select_related("problem", "account").order_by("submitted_at")
    archive = defaultdict(list)
    for record in records:
        if any(source in sync.SOURCE_LABELS for source in record.sources):
            canonical = record.problem.canonical_id or record.problem_id
            archive[record.account_id, canonical].append(record.submitted_at)
    output = []
    for row in participations:
        tasks = []
        for item in row.roster:
            evidence = row.evidence.get(item["key"], {})
            local_problem = keys.get((row.account.platform, item["key"]))
            after = next((value for value in archive[row.account_id, local_problem] if value >= row.ends_at), None)
            if evidence.get("after"):
                verified = timestamp_in_shanghai(evidence["after"])
                after = min(after, verified) if after else verified
            tasks.append({**item, "during": timestamp_in_shanghai(evidence["during"]) if evidence.get("during") else None,
                          "after": after, "unknown": evidence.get("unknown") or not row.complete})
        output.append({"row": row, "start_local": row.starts_at.astimezone(contest_center.SHANGHAI),
                       "end_local": row.ends_at.astimezone(contest_center.SHANGHAI), "url": contest_url(row.account.platform, row.key), "tasks": tasks})
    return output


def select_tracker_accounts(user, platform, value):
    accounts = PlatformAccount.objects.filter(owner=user, platform=platform)
    if value:
        if not is_valid_site_pk(value):
            raise Http404
        account = accounts.filter(pk=value).first()
        if account is None:
            raise Http404
        return accounts, account
    return accounts, None


def tracker_context(request):
    kind = request.GET.get("kind", "icpc")
    if kind not in tracker_sources.KINDS:
        raise Http404
    platform = tracker_sources.KINDS[kind]
    account_value = request.GET.get("account", "")
    accounts, account = select_tracker_accounts(request.training_owner, platform, account_value)
    categories = tracker_sources.CATEGORIES[platform]
    category = request.GET.get("category", "")
    if category not in categories:
        category = ""
    query = request.GET.get("q", "").strip()[:100]
    contests = catalog.visible_contests(request.training_owner).filter(platform=platform, tracker_category__gt="")
    if platform in (Platform.QOJ, Platform.LUOGU):
        public_keys = contests.filter(account__isnull=True).values("key")
        contests = catalog.visible_contests(request.training_owner).filter(platform=platform).filter(
            Q(tracker_category__gt="") | Q(account__isnull=False, key__in=public_keys))
        if account:
            contests = contests.filter(Q(account__isnull=True) | Q(account=account))
    else:
        contests = contests.filter(account__isnull=True)
    contests = list(contests.select_related("account").order_by(
        "-tracker_start", "-key", "-pk"))
    private = defaultdict(list)
    for contest in contests:
        if contest.account_id:
            private[contest.key].append(contest)
    solve_rows = Record.objects.filter(owner=request.training_owner, problem__platform=platform, verdict="AC")
    if account:
        solve_rows = solve_rows.filter(account=account)
    accepted = defaultdict(set)
    for account_id, original, canonical in solve_rows.values_list("account_id", "problem_id", "problem__canonical_id"):
        accepted[0].add(canonical or original)
        if account_id:
            accepted[account_id].add(canonical or original)
    by_contest = defaultdict(list)
    tasks = ContestProblem.objects.filter(contest_id__in=[row.pk for row in contests]).select_related("problem")
    for task in tasks:
        by_contest[task.contest_id].append(task)
    if platform == Platform.LUOGU:
        grouped = defaultdict(list)
        for row in contests:
            grouped[row.key].append(row)
        contests = []
        for variants in grouped.values():
            variants.sort(key=lambda row: (bool(row.tracker_checked_at), len(by_contest[row.pk]),
                                           row.account_id is None, row.pk), reverse=True)
            best = variants[0]
            if not best.tracker_checked_at and len(variants) > 1:
                slots = {}
                for row in variants:
                    for task in by_contest[row.pk]:
                        slots.setdefault(task.label, task)
                by_contest[best.pk] = sorted(slots.values(), key=problem_order)
            contests.append(best)
    shared = defaultdict(set)
    if platform == Platform.CODEFORCES:
        for task in tasks:
            if task.tracker_equivalent_id:
                shared[task.problem_id].add(task.tracker_equivalent_id)
                shared[task.tracker_equivalent_id].add(task.problem_id)

    rows = []
    public = {contest.key: contest for contest in contests if not contest.account_id}
    for contest in contests:
        items = by_contest[contest.pk]
        public_row = public.get(contest.key)
        if (platform == Platform.QOJ and not contest.account_id and (account or not items) and
                by_contest_for_account(private[contest.key], by_contest)):
            continue
        if contest.account_id and public_row and not items:
            continue
        if contest.account_id and not account and public_row:
            if [(row.label, row.problem_id) for row in items] == [
                (row.label, row.problem_id) for row in by_contest[public_row.pk]
            ]:
                continue
        labels = contest.tracker_labels
        if contest.account_id and public_row:
            labels = list(dict.fromkeys([*public_row.tracker_labels, *labels]))
        series = contest.tracker_category or tracker_sources.category(platform, contest.key, contest.title)
        if category and category != series:
            continue
        if query and not search_matches(query, contest.title, series, " ".join(labels),
                                        " ".join(f"{task.label} {task.title} {task.problem.key}" for task in items)):
            continue
        solved = accepted[0 if platform == Platform.LUOGU else contest.account_id or 0]
        for task in items:
            problem = task.problem.canonical_id or task.problem_id
            task.solved = (problem in solved or task.tracker_equivalent_id in solved or
                           bool(shared[problem] & solved))
        count = sum(task.solved for task in items)
        cells = items
        if labels:
            by_label = defaultdict(list)
            for task in items:
                by_label[task.label.upper()].append(task)
            cells = []
            for label in labels:
                cells.extend(by_label.pop(label, None) or [{"label": label}])
            for tasks_at_label in by_label.values():
                cells.extend(tasks_at_label)
        placeholders = len(cells) - len(items)
        pending = bool(placeholders) or not items or (
            platform in (Platform.CODEFORCES, *tracker_sources.ARCHIVE_PLATFORMS) and not contest.tracker_checked_at)
        year = contest.tracker_start.year if contest.tracker_start else next(
            (int(word) for word in contest.title.split() if len(word) == 4 and word.isascii() and
             word.isdecimal() and word.startswith("20")), 0)
        rows.append({"contest": contest, "tasks": items, "cells": cells, "series": series, "solved": count,
                     "size": len(cells), "placeholders": placeholders, "pending": pending, "year": year})
    rows.sort(key=lambda row: (row["year"], row["contest"].tracker_start or datetime.min.replace(tzinfo=UTC),
                               int(row["contest"].key) if row["contest"].key.isdecimal() else 0,
                               row["contest"].key, row["contest"].account_id is None), reverse=True)
    page_obj = paginate(request, rows, 20)
    page_tasks = [task for row in page_obj for task in row["tasks"]]
    add_difficulty(page_tasks, platform)
    columns = max((row["size"] for row in page_obj), default=0)

    return {"kind": kind, "archive_tracker": platform in tracker_sources.ARCHIVE_PLATFORMS, "trackers": TRACKERS, "accounts": accounts,
            "account": account_value, "categories": categories, "category": category, "q": query,
            "page_obj": page_obj, "columns": range(1, columns + 1),
            "completed": sum(not row["pending"] and row["size"] == row["solved"] for row in rows),
            "total_solved": sum(row["solved"] for row in rows), "total_tasks": sum(row["size"] for row in rows)}


def by_contest_for_account(private, tasks):
    return any(tasks[row.pk] for row in private)


RATING_LIMITS = {
    Platform.CODEFORCES: (1200, 1400, 1600, 1900, 2100, 2400),
    Platform.ATCODER: (400, 800, 1200, 1600, 2000, 2400, 2800),
    Platform.NOWCODER: (1100, 1600, 2100, 2600),
}


def add_difficulty(tasks, platform):
    ids = {task.problem.canonical_id or task.problem_id for task in tasks if not task.difficulty}
    estimates = {}
    for item in (ProblemMetadata.objects.filter(problem_id__in=ids).exclude(difficulty="")
                 .order_by("-updated_at", "pk")):
        estimates.setdefault(item.problem_id, item)
    for task in tasks:
        item = estimates.get(task.problem.canonical_id or task.problem_id)
        if not task.difficulty and item:
            task.difficulty, task.difficulty_source = item.difficulty, item.source
        if platform in RATING_LIMITS and task.difficulty.isascii() and task.difficulty.isdecimal():
            level = sum(int(task.difficulty) >= limit for limit in RATING_LIMITS[platform])
            task.color = f"rating-{level}"
        elif platform == Platform.QOJ and task.difficulty_source:
            task.color = {"金": "gold", "银": "silver", "铜": "bronze", "铁": "iron"}.get(task.difficulty, "")


def status_for(user, kind=None):
    public = ContestCenterSource.objects.all()
    if kind:
        public = public.filter(kind=contest_center.TRACKER, platform=tracker_sources.KINDS[kind])
        owned = [contest_center.TRACKER]
    else:
        public = public.filter(kind=contest_center.CALENDAR)
        owned = [contest_center.PROGRESS]
    by_source = {(r.kind, r.platform): r for r in public}
    jobs = CatalogJob.objects.filter(Q(owner=user, kind__in=owned) |
                                    Q(owner__isnull=True, kind__in={k for k, _ in by_source}))
    entries = {}
    automatic = {}
    ordered = jobs.select_related("account").order_by("platform", "account_id", "key", "-created_at", "-pk")
    latest = ordered.distinct("platform", "account_id", "key")
    for job in latest.filter(scheduled_for__isnull=False):
        scope = (job.platform, job.account_id, job.key)
        automatic[scope] = job
    for job in latest:
        if job.owner_id is not None or (job.kind, job.platform) in by_source:
            entries[job.platform, job.account_id, job.key] = job
    sources = []
    for platform in ([tracker_sources.KINDS[kind]] if kind else contest_center.PROGRESS_PLATFORMS):
        row = by_source.get((contest_center.TRACKER if kind else contest_center.CALENDAR, platform))
        job = entries.get((platform, None, ""))
        sources.append({"id": f"source-{platform}", "label": platform.label, "status": job.status if job else "idle",
                        "status_label": job.get_status_display() if job else "等待后台更新",
                        "updated_at": row.updated_at if row else None, "error": (job.error if job else "") or (
                            row.error if row else ""), "fetched": job.fetched if job else 0})
    checks = []
    for scope, job in entries.items():
        if not job.account_id:
            continue
        if kind and job.platform != tracker_sources.KINDS[kind]:
            continue
        auto = automatic.get(scope)
        checks.append({"id": f"job-{job.pk}", "account": job.account_id, "label": str(job.account) + (f" · {job.key}" if job.key else ""),
                       "status": job.status, "status_label": "等待重试" if job.next_attempt_at and job.error else
                       job.get_status_display(), "fetched": job.fetched, "error": job.error,
                       "updated_at": job.finished_at, "auto_date": auto.scheduled_for if auto else None,
                       "auto_status": auto.get_status_display() if auto else ""})
    if kind:
        platform = tracker_sources.KINDS[kind]
        accounts = PlatformAccount.objects.filter(owner=user, platform=platform)
        for account in sync.with_latest_job(accounts):
            job = sync.visible_job(account)
            if job:
                checks.append({"id": f"sync-{job.pk}", "account": account.pk, "label": str(account), "status": job.status,
                               "status_label": job.get_status_display(), "fetched": job.fetched, "error": job.error,
                               "updated_at": job.finished_at})
    return {"sources": sources, "checks": checks,
            "active": any(row["status"] in catalog.ACTIVE for row in sources + checks)}


def _decorate(request, context):
    context.update(status_for(request.training_owner, context.get("kind")))
    context["has_errors"] = any(row["error"] for row in context["sources"] + context["checks"])
    selected = context.get("account")
    checks = [row for row in context["checks"] if row["status"] in catalog.ACTIVE and
              (not selected or str(row["account"]) == selected)]
    context["source_busy"] = any(row["status"] in catalog.ACTIVE for row in context["sources"])
    context["directory_busy"] = context["source_busy"] or any(row["id"].startswith("job-") for row in checks)
    context["progress_busy"] = bool(checks)
    context["sync_busy"] = any(row["id"].startswith("sync-") for row in checks)
    return context


def _results_template(request, fallback):
    return "training/contest_center_results.html" if request.GET.get("fragment") == "results" else fallback


@training_view
@require_GET
def calendar(request):
    if request.GET.get("tab") == "tracker":
        return _legacy_tracker_redirect(request)
    context = calendar_context(request)
    context["tab"] = "calendar"
    _decorate(request, context)
    return render_training_page(request, _results_template(request, "training/contest_center.html"), context)


@training_view
@require_GET
def tracker(request):
    context = tracker_context(request)
    context["tab"] = "tracker"
    _decorate(request, context)
    return render_training_page(request, _results_template(request, "training/tracker.html"), context)


def _legacy_tracker_redirect(request):
    params = {field: request.GET[field] for field in ("kind", "category", "account", "q", "page")
              if request.GET.get(field)}
    location = reverse("tracker")
    return redirect(f"{location}?{urlencode(params)}" if params else location)


@training_view
@require_GET
def status(request):
    kind = request.GET.get("kind") or None
    if kind and kind not in tracker_sources.KINDS:
        raise Http404
    return JsonResponse(status_for(request.training_owner, kind))


@training_view
@require_POST
def action(request):
    name = request.POST.get("action")
    kind = request.POST.get("kind", "")
    params = {}
    target = "tracker" if kind else "contest-center"
    if kind:
        if kind not in tracker_sources.KINDS:
            raise Http404
        params["kind"] = kind
    elif name in {"verify", "progress"}:
        params["phase"] = "attended"
    count = 0
    try:
        if name == "calendar" and not kind:
            count = sum(contest_center.queue_source(contest_center.CALENDAR, platform)
                        for platform in contest_center.PROGRESS_PLATFORMS)
        elif name in {"tracker", "sync"} and kind:
            platform = tracker_sources.KINDS[kind]
            account_value = request.POST.get("account", "")
            accounts, selected = select_tracker_accounts(request.user, platform, account_value)
            if selected:
                accounts = accounts.filter(pk=selected.pk)
                params["account"] = selected.pk
            for field in ("category", "q"):
                if value := request.POST.get(field, "").strip()[:100]:
                    params[field] = value
            if name == "tracker":
                count = int(contest_center.queue_source(contest_center.TRACKER, platform))
                if platform in (Platform.QOJ, Platform.LUOGU):
                    for account in accounts.exclude(encrypted_session=""):
                        catalog.enqueue(request.user, contest_center.TRACKER, platform, account=account)
                        count += 1
            else:
                if not accounts.exists():
                    raise InputError("请先绑定该平台账号。")
                for account in accounts:
                    try:
                        _, created = sync.enqueue(account)
                    except InputError as error:
                        messages.error(request, f"{account} · {error}")
                    else:
                        count += int(created)
        elif name in {"progress", "verify"} and not kind:
            accounts = PlatformAccount.objects.filter(owner=request.user, platform__in=contest_center.PROGRESS_PLATFORMS)
            key = ""
            if name == "verify":
                platform, key = contest_progress.official_link(request.POST.get("url", "").strip())
                accounts = accounts.filter(platform=platform)
            if not accounts.exists():
                raise InputError("请先绑定对应平台和站点的账号。")
            count = sum(contest_center.queue_progress(account, key) for account in accounts)
        else:
            raise Http404
    except InputError as error:
        messages.error(request, str(error))
    else:
        if count:
            feature = {"sync": "tracker-sync", "tracker": "tracker-refresh"}.get(name, name)
            record_activity(request.user, feature=feature)
            messages.success(request, "任务已加入后台队列。")
        else:
            messages.info(request, "已有任务在处理，或目录刚刚更新。")
    # An action submitted from the page returns to the same filtered view.
    for field in ("phase", "platform", "q", "category", "page"):
        if value := request.GET.get(field, "")[:100]:
            params[field] = value
    location = reverse(target)
    return redirect(f"{location}?{urlencode(params)}" if params else location)


@training_view
@require_GET
def job_status(request, pk):
    job = get_object_or_404(CatalogJob, pk=pk, owner=request.training_owner)
    return JsonResponse({"status": job.status, "label": job.get_status_display(), "fetched": job.fetched,
                         "error": job.error, "finished_at": job.finished_at})
