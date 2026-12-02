from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.shortcuts import get_object_or_404

from ..models import Problem, Record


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
