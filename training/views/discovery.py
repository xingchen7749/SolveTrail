from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET

from ..models import CatalogJob
from .common import training_view


@training_view
@require_GET
def job_status(request, pk):
    job = get_object_or_404(CatalogJob, pk=pk, owner=request.training_owner)
    return JsonResponse({"status": job.status, "label": job.get_status_display(), "fetched": job.fetched,
                         "error": job.error, "finished_at": job.finished_at})
