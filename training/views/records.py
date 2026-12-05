from collections import Counter, defaultdict

from django.db.models import Count, F, Q
from django.db.models.functions import Coalesce, TruncDate
from django.http import Http404, QueryDict
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone

from ..analytics import render_training_page
from ..activity import DEFAULT_PERIOD, ONE_DAY, PERIODS, activity_date, activity_heatmap, local_midnight
from ..archive import VERDICT_LABELS
from ..contest_sources import contest_url
from ..models import (
    CatalogProblem, Contest, ContestParticipation, Platform, PlatformAccount, ProblemMetadata, Record,
)
from ..platforms import InputError, from_url, resolve_problem
from ..sync import RATING_READERS
from .accounts import account_rows
from .common import is_valid_site_pk, owned_problem, paginate, problem_sources, training_view


def own_records(user):
    return Record.objects.filter(owner=user).select_related("problem", "account")


def _saved_problem_link(url, problem=None):
    if not url:
        return ""
    try:
        ref = from_url(url) if problem is None else resolve_problem(problem.platform, problem.key, url)
    except InputError:
        return ""
    if ref.platform in {Platform.LEETCODE_CN, Platform.LEETCODE}:
        return ref.url
    return url.strip()


def _standard_problem_link(problem):
    try:
        return resolve_problem(problem.platform, problem.key).url
    except InputError:
        return ""


def _set_problem_links(records):
    missing_links = []
    for record in records:
        problem = record.problem
        if problem.platform == Platform.VJUDGE and problem.canonical_id:
            preferred = problem.canonical
            record.problem_link = _saved_problem_link(preferred.url, preferred)
        else:
            preferred = problem
            record.problem_link = _saved_problem_link(record.original_url) or _saved_problem_link(problem.url, problem)
        if not record.problem_link:
            missing_links.append((record, preferred))

    if not missing_links:
        return
    problems = {problem.pk: problem for _, problem in missing_links}
    public_links = CatalogProblem.objects.filter(problem_id__in=problems).exclude(url="").order_by(
        "problem_id", "source",
    ).values_list("problem_id", "url")
    catalog_links = {}
    for problem_id, url in public_links:
        if problem_id not in catalog_links:
            link = _saved_problem_link(url, problems[problem_id])
            if link:
                catalog_links[problem_id] = link

    for record, preferred in missing_links:
        record.problem_link = catalog_links.get(preferred.pk) or _standard_problem_link(preferred)
        if not record.problem_link and preferred.pk != record.problem_id:
            record.problem_link = (
                _saved_problem_link(record.original_url) or _saved_problem_link(record.problem.url, record.problem)
                or _standard_problem_link(record.problem)
            )


def _tracker_details(account, keys):
    if not keys:
        return {}
    rows = Contest.objects.filter(
        Q(account__isnull=True) | Q(account=account), platform=account.platform,
        key__in=keys, tracker_category__gt="",
    ).values("key", "title", "url", "account_id")
    public = {row["key"]: row for row in rows if row["account_id"] is None}
    private = {row["key"]: row for row in rows if row["account_id"] is not None}
    return {**private, **public}


def _contest_link(platform, key):
    if not key:
        return ""
    try:
        return contest_url(platform, key)
    except KeyError:
        return ""


def rating_series(account, participations):
    saved = getattr(account, "rating", None)
    profile = saved.profile if saved else {}
    history = profile.get("history", [])
    ready = bool(saved and saved.updated_at and (not history or "time" in history[0]))
    rated = list(reversed(history)) if ready else []
    other = list(profile.get("other", []))
    titles = {key: title for key, title, _start, _end in participations}
    details = _tracker_details(account, {row.get("key") for row in rated + other if row.get("key")})

    def with_meta(event):
        item = dict(event)
        key = item.get("key")
        contest = details.get(key, {})
        item["name"] = contest.get("title") or titles.get(key) or item.get("name", "")
        url = contest.get("url") or _contest_link(account.platform, key)
        if url:
            item["url"] = url
        return item

    rated = [with_meta(row) for row in rated]
    other = [with_meta(row) for row in other]
    events = rated + other
    keys = {row["key"] for row in events if row["key"]}
    unkeyed = Counter((row["name"], row["time"]) for row in events if not row["key"])
    matches = []
    for key, title, start, end in participations:
        if key in keys:
            continue
        times = {int(start.timestamp()), int(end.timestamp())}
        candidates = [(title, time) for time in times if unkeyed[title, time]]
        matches.append((key, title, int(start.timestamp()), candidates))
    claims = Counter(candidate for _, _, _, candidates in matches for candidate in candidates)
    for key, title, time, candidates in matches:
        if len(candidates) == 1 and unkeyed[candidates[0]] == claims[candidates[0]] == 1:
            continue
        contest = details.get(key, {})
        item = {"name": contest.get("title") or title, "time": time, "status": "暂无评分"}
        url = contest.get("url") or _contest_link(account.platform, key)
        if url:
            item["url"] = url
        other.append(item)
    return {"id": account.pk, "label": str(account), "platform": account.platform,
            "rated": rated, "other": other, "ready": ready}


def dashboard_ratings(owner):
    attended = defaultdict(list)
    for account_id, *event in ContestParticipation.objects.filter(
        account__owner=owner, account__platform__in=RATING_READERS, attended=True,
    ).values_list("account_id", "key", "title", "starts_at", "ends_at"):
        attended[account_id].append(event)
    accounts = PlatformAccount.objects.filter(owner=owner, platform__in=RATING_READERS).select_related("rating")
    series = [rating_series(account, attended[account.pk]) for account in accounts]
    series.sort(key=lambda row: Platform.values.index(row["platform"]))
    return series


@training_view
def dashboard(request):
    tz = timezone.get_default_timezone()
    today = timezone.localdate(timezone=tz)
    day = activity_date(request.GET.get("date", ""), today)
    selected_period = next((months for months, _ in PERIODS if str(months) == request.GET.get("range")), DEFAULT_PERIOD)
    records = own_records(request.training_owner)
    day_records = records.select_related("problem__canonical").filter(
        submitted_at__gte=local_midnight(day, tz), submitted_at__lt=local_midnight(day + ONE_DAY, tz),
    )
    page = paginate(request, day_records, size=6)
    _set_problem_links(page)
    pagination_params = QueryDict(mutable=True)
    pagination_params.update({"date": day.isoformat(), "range": str(selected_period)})
    day_context = {
        "today": today, "selected_date": day, "page_obj": page,
        "pagination_params": pagination_params,
    }
    if request.GET.get("fragment") == "day-records":
        return render_training_page(request, "training/day_records.html", day_context)

    records = records.annotate(canonical_problem=Coalesce("problem__canonical_id", "problem_id"))
    solved = records.filter(verdict="AC").annotate(
        canonical_platform=Coalesce("problem__canonical__platform", "problem__platform"),
    )
    counts = dict(solved.order_by().values("canonical_platform").annotate(
        count=Count("canonical_problem", distinct=True),
    ).values_list("canonical_platform", "count"))
    bound_platforms = set(
        PlatformAccount.objects.filter(owner=request.training_owner).values_list("platform", flat=True)
    )
    platform_rows = {
        row["problem__platform"]: row
        for row in records.filter(problem__platform__in=bound_platforms).values("problem__platform").annotate(
            submissions=Count("pk"),
            accepted=Count("pk", filter=Q(verdict="AC")),
            solved=Count("canonical_problem", distinct=True, filter=Q(verdict="AC")),
        )
    }
    platform_stats = []
    for platform, label in Platform.choices:
        if platform not in bound_platforms:
            continue
        row = platform_rows.get(platform)
        submissions = row["submissions"] if row else 0
        accepted = row["accepted"] if row else 0
        platform_stats.append({
            "platform": platform,
            "label": label,
            "submissions": submissions,
            "accepted": accepted,
            "solved": row["solved"] if row else 0,
            "ratio": f"{accepted * 100 / submissions:.1f}%" if submissions else "0.0%",
        })
    total = sum(counts.values())
    record_total = records.count()
    accepted_total = solved.count()
    total_stats = {
        "label": request.training_owner.get_username(),
        "submissions": record_total,
        "accepted": accepted_total,
        "solved": total,
        "ratio": f"{accepted_total * 100 / record_total:.1f}%" if record_total else "0.0%",
        "is_total": True,
    }
    return render_training_page(request, "training/dashboard.html", {
        **day_context,
        "total": total,
        "record_total": record_total,
        "total_stats": total_stats,
        "platform_stats": platform_stats,
        "heatmap": activity_heatmap(records, today, tz, selected_period, day),
        "rating_series": dashboard_ratings(request.training_owner),
        "accounts": account_rows(request.training_owner, sync_only=True),
    })


@training_view
def records(request):
    entries = own_records(request.training_owner)
    platform = request.GET.get("platform", "")
    verdict = request.GET.get("verdict", "")
    account = request.GET.get("account", "")
    query = request.GET.get("q", "").strip()[:1000]
    if query:
        term = query.casefold()
        platforms = [value for value, label in Platform.choices if term in value or term in label.casefold()]
        entries = entries.filter(
            Q(problem__title__icontains=query) | Q(problem__key__icontains=query)
            | Q(problem__platform__in=platforms) | Q(account__handle__icontains=query)
        )
    if platform in Platform.values:
        entries = entries.filter(problem__platform=platform)
    if verdict in VERDICT_LABELS:
        entries = entries.filter(verdict=verdict)
    if account == "unassigned":
        entries = entries.filter(account__isnull=True)
    elif account:
        if not is_valid_site_pk(account):
            raise Http404
        selected = get_object_or_404(PlatformAccount, owner=request.training_owner, pk=account)
        entries = entries.filter(account=selected)
    tz = timezone.get_default_timezone()
    entries = entries.annotate(day=TruncDate("submitted_at", tzinfo=tz))
    days = entries.values_list("day", flat=True).order_by(F("day").desc(nulls_last=True)).distinct()
    page = paginate(request, days, size=7)
    page_days = list(page)
    selected = Q(day__in=[day for day in page_days if day is not None])
    if None in page_days:
        selected |= Q(submitted_at__isnull=True)
    page_entries = entries.filter(selected).select_related("problem__canonical")
    _set_problem_links(page_entries)
    return render_training_page(request, "training/records.html", {
        "page_obj": page, "entries": page_entries, "today": timezone.localdate(timezone=tz),
        "query": query, "record_total": entries.count(),
        "platforms": Platform.choices, "verdicts": VERDICT_LABELS.items(),
        "accounts": PlatformAccount.objects.filter(owner=request.training_owner),
    })


@training_view
def problem_detail(request, pk):
    problem = owned_problem(request.training_owner, pk)
    if problem.pk != pk:
        return redirect("problem", pk=problem.pk)
    native = list(problem_sources(CatalogProblem.objects.exclude(source="contest"), problem.pk).order_by("source"))
    extra = list(problem_sources(ProblemMetadata.objects.all(), problem.pk).order_by("source"))
    records = problem_sources(own_records(request.training_owner), problem.pk).select_related("problem__canonical")
    page = paginate(request, records)
    _set_problem_links(page)
    return render_training_page(request, "training/problem.html", {
        "problem": problem, "page_obj": page,
        "problem_info": [row for row in native + extra if row.difficulty or row.tags],
    })
