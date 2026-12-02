from django.contrib.auth.decorators import login_required
from django.db.models import Count, F, Q
from django.db.models.functions import Coalesce, TruncDate
from django.http import Http404, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from ..activity import DEFAULT_PERIOD, ONE_DAY, PERIODS, activity_date, activity_heatmap, local_midnight
from ..archive import VERDICT_LABELS
from ..models import CatalogProblem, Platform, PlatformAccount, ProblemMetadata, Record
from ..platforms import InputError, from_url, resolve_problem
from .accounts import account_rows
from .common import is_valid_site_pk, owned_problem, paginate, problem_sources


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


@login_required
@never_cache
def dashboard(request):
    tz = timezone.get_default_timezone()
    today = timezone.localdate(timezone=tz)
    day = activity_date(request.GET.get("date", ""), today)
    selected_period = next((months for months, _ in PERIODS if str(months) == request.GET.get("range")), DEFAULT_PERIOD)
    records = own_records(request.user)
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
        return render(request, "training/day_records.html", day_context)

    records = records.annotate(canonical_problem=Coalesce("problem__canonical_id", "problem_id"))
    solved = records.filter(verdict="AC").annotate(
        canonical_platform=Coalesce("problem__canonical__platform", "problem__platform"),
    )
    counts = dict(solved.order_by().values("canonical_platform").annotate(
        count=Count("canonical_problem", distinct=True),
    ).values_list("canonical_platform", "count"))
    return render(request, "training/dashboard.html", {
        **day_context,
        "total": sum(counts.values()),
        "record_total": records.count(),
        "breakdown": [(label, counts.get(platform, 0)) for platform, label in Platform.choices],
        "heatmap": activity_heatmap(records, today, tz, selected_period, day),
        "accounts": account_rows(request.user, sync_only=True),
    })


@login_required
def records(request):
    entries = own_records(request.user)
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
        selected = get_object_or_404(PlatformAccount, owner=request.user, pk=account)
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
    return render(request, "training/records.html", {
        "page_obj": page, "entries": page_entries, "today": timezone.localdate(timezone=tz),
        "query": query, "record_total": entries.count(),
        "platforms": Platform.choices, "verdicts": VERDICT_LABELS.items(),
        "accounts": PlatformAccount.objects.filter(owner=request.user),
    })


@login_required
def problem_detail(request, pk):
    problem = owned_problem(request.user, pk)
    if problem.pk != pk:
        return redirect("problem", pk=problem.pk)
    native = list(problem_sources(CatalogProblem.objects.exclude(source="contest"), problem.pk).order_by("source"))
    extra = list(problem_sources(ProblemMetadata.objects.all(), problem.pk).order_by("source"))
    return render(request, "training/problem.html", {
        "problem": problem, "page_obj": paginate(request, problem_sources(own_records(request.user), problem.pk)),
        "problem_info": [row for row in native + extra if row.difficulty or row.tags],
    })
