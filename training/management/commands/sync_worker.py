import logging
from pathlib import Path
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from training.contests import catalog
from training.contests.contest_center import schedule_due
from training.models import Platform, SyncJob
from training.services.site_updates import directory
from training.services.sync import claim_next, current_attempt, run_job
from training.sync_adapters.codeforces import CodeforcesClient
from training.sync_adapters.transport import WebSyncClient

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Process user-triggered platform sync jobs. Run one worker per installation."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Process at most one queued task and exit.")

    def handle(self, *args, **options):
        web = WebSyncClient()
        codeforces = CodeforcesClient(web.next_request)
        schedule_at = 0
        directory_turn = False
        control = directory() if not options["once"] else None
        while True:
            if control:
                drain = control / "drain"
                try:
                    token = drain.read_text().strip()
                except FileNotFoundError:
                    token = ""
                if token:
                    # Acknowledge this request only between complete jobs.
                    Path("/tmp/solvetrail-worker-drained").write_text(token)
                    time.sleep(1)
                    continue
            close_old_connections()
            if not options["once"] and time.monotonic() >= schedule_at:
                schedule_due()
                schedule_at = time.monotonic() + 60
            directory_job = catalog.claim_next() if directory_turn else None
            job = None if directory_job else claim_next()
            if job is not None:
                try:
                    client = codeforces if job.account.platform == Platform.CODEFORCES else web
                    run_job(job, client, profile_client=web)
                except Exception as error:
                    logger.error("Sync job %s failed (%s).", job.pk, type(error).__name__)
                    current_attempt(job).update(
                        status=SyncJob.Status.FAILED, error="同步处理失败，请重试。", finished_at=timezone.now(),
                    )
            else:
                directory_job = directory_job or (None if directory_turn else catalog.claim_next())
                if directory_job is not None:
                    try:
                        catalog.run_job(directory_job, web)
                    except Exception as error:
                        logger.error("Catalog job %s failed (%s).", directory_job.pk, type(error).__name__)
                        catalog.current_job(directory_job).update(
                            status=SyncJob.Status.FAILED, error="目录处理失败，请重试。", finished_at=timezone.now(),
                        )
            directory_turn = job is not None
            if options["once"]:
                return
            if job is None and directory_job is None:
                time.sleep(2)
