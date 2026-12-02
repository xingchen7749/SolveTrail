from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET

from ..models import CatalogJob


@login_required
@require_GET
def job_status(request, pk):
    job = get_object_or_404(CatalogJob, pk=pk, owner=request.user)
    return JsonResponse({"status": job.status, "label": job.get_status_display(), "fetched": job.fetched,
                         "error": job.error, "finished_at": job.finished_at})
