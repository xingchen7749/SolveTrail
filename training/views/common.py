from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache

from ..models import AdminMemberLink, Problem, Record


def training_view(view):
    @never_cache
    @login_required
    @wraps(view)
    def checked(request, *args, **kwargs):
        request.training_owner = request.user
        request.training_read_only = False
        if request.user.is_superuser:
            link = AdminMemberLink.objects.select_related("member").filter(
                administrator=request.user, member__is_active=True, member__is_superuser=False,
            ).first()
            if link:
                request.training_owner = link.member
                request.training_read_only = True
                if request.method not in ("GET", "HEAD", "OPTIONS"):
                    raise PermissionDenied
        return view(request, *args, **kwargs)
    return checked


def paginate(request, items, size=30):
    return Paginator(items, size).get_page(request.GET.get("page"))


def is_valid_site_pk(value):
    return len(value) <= 18 and value.isascii() and value.isdecimal()


def problem_sources(rows, problem_id):
    return rows.filter(Q(problem_id=problem_id) | Q(problem__canonical_id=problem_id))


def owned_problem(user, pk):
    canonical_id = Problem.objects.filter(pk=pk).values_list("canonical_id", flat=True).first() or pk
    records = problem_sources(Record.objects.filter(owner=user), OuterRef("pk"))
    problems = Problem.objects.filter(Exists(records)).annotate(solved=Exists(records.filter(verdict="AC")))
    return get_object_or_404(problems, pk=canonical_id)
