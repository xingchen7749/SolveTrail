import hashlib
from functools import partial
from datetime import timedelta
from uuid import uuid4

from django.db import transaction
from django.db.models import Prefetch, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.debug import sensitive_variables

from training.credentials import (
    SESSION_FIELDS, load_codeforces_credentials, load_session, numeric_uid, session_cipher,
)
from training.models import AccountRating, Platform, PlatformAccount, SyncJob
from training.platforms import InputError
from training.services.archive import archive_entry, lock_owner, remember_nowcoder_alias
from training.sync_adapters.atcoder import atcoder_rating, atcoder_pages
from training.sync_adapters.codeforces import codeforces_rating, codeforces_pages
from training.sync_adapters.common import SyncError
from training.sync_adapters.hydro import hydro_pages
from training.sync_adapters.jisuanke import jisuanke_contests, jisuanke_practice, verify_jisuanke
from training.sync_adapters.leetcode import leetcode_rating, leetcode_pages
from training.sync_adapters.leetcode_global import leetcode_global_pages, leetcode_global_public_pages
from training.sync_adapters.luogu import luogu_rating, luogu_pages, luogu_public_pages
from training.sync_adapters.nowcoder import (
    nowcoder_rating, nowcoder_community_pages, nowcoder_contest_pages, nowcoder_practice_pages,
)
from training.sync_adapters.pta import pta_pages
from training.sync_adapters.qoj import qoj_pages
from training.sync_adapters.transport import DAIMAYUAN, DASHOJ
from training.sync_adapters.vjudge import vjudge_pages

STALE_AFTER = timedelta(minutes=2)
ACTIVE = (SyncJob.Status.QUEUED, SyncJob.Status.RUNNING)
SYNC_PLATFORMS = (
    Platform.CODEFORCES, Platform.ATCODER, Platform.LUOGU, Platform.NOWCODER,
    Platform.LEETCODE_CN, Platform.LEETCODE, Platform.QOJ,
    Platform.DAIMAYUAN, Platform.DASHOJ, Platform.JISUANKE, Platform.PTA, Platform.VJUDGE,
)
RETRY_DELAYS = (15, 30, 60)
LOOKBACK_SECONDS = 7 * 86400
REQUIRED_SESSION_PLATFORMS = {Platform.LEETCODE_CN, Platform.QOJ, Platform.DAIMAYUAN, Platform.JISUANKE}
LEETCODE_PUBLIC_SOURCE = "leetcode-public"
SOURCE_LABELS = {
    "codeforces": "Codeforces 提交", "atcoder": "AtCoder 提交",
    "luogu-public": "洛谷公开过题", "luogu": "洛谷提交历史", "leetcode-cn": "力扣中国站提交",
    "nowcoder-practice": "牛客 ACM 练习", "nowcoder-community": "牛客在线编程", "nowcoder-contest": "牛客竞赛",
    LEETCODE_PUBLIC_SOURCE: "LeetCode 国际站公开 AC", "leetcode": "LeetCode 国际站提交",
    "qoj": "QOJ 满分提交",
    "daimayuan": "代码源练习提交", "dashoj": "DashOJ 练习提交",
    "jisuanke-contest": "计蒜客比赛提交", "jisuanke-practice": "计蒜客练习提交",
    "pta-public": "PTA 公开题集", "pta-private": "PTA 已加入题集", "vjudge": "VJudge 公开提交",
}
SESSION_SOURCES = {*SESSION_FIELDS, "jisuanke-contest", "jisuanke-practice", "pta-private"}
NOWCODER_READERS = {
    "nowcoder-practice": nowcoder_practice_pages, "nowcoder-community": nowcoder_community_pages,
    "nowcoder-contest": nowcoder_contest_pages,
}


RATING_READERS = {
    Platform.CODEFORCES: codeforces_rating, Platform.ATCODER: atcoder_rating,
    Platform.NOWCODER: nowcoder_rating, Platform.LUOGU: luogu_rating,
    Platform.LEETCODE_CN: partial(leetcode_rating, platform=Platform.LEETCODE_CN),
    Platform.LEETCODE: partial(leetcode_rating, platform=Platform.LEETCODE),
}


def expired_jobs():
    now = timezone.now()
    return SyncJob.objects.filter(
        status=SyncJob.Status.RUNNING, heartbeat_at__lt=now - STALE_AFTER,
    )


def expire_stale_jobs(account=None):
    jobs = expired_jobs()
    if account is not None:
        jobs = jobs.filter(account=account)
    return jobs.update(
        status=SyncJob.Status.FAILED, finished_at=timezone.now(), error="同步中断，请重新发起。",
    )


def with_latest_job(accounts):
    # Django applies the slice per account, using SyncJob's newest-first ordering.
    return accounts.prefetch_related(Prefetch("jobs", queryset=SyncJob.objects.all()[:1], to_attr="latest_jobs"))


def visible_job(account):
    jobs = getattr(account, "latest_jobs", None)
    job = account.jobs.first() if jobs is None else next(iter(jobs), None)
    if job is not None and job.status == SyncJob.Status.RUNNING and job.heartbeat_at:
        if timezone.now() - job.heartbeat_at > STALE_AFTER:
            job.status = SyncJob.Status.FAILED
            job.error = "同步中断，请重新发起。"
    return job


def uses_leetcode_public_feed(account):
    return account.platform == Platform.LEETCODE and not account.encrypted_session


def needs_session(account):
    return account.platform in REQUIRED_SESSION_PLATFORMS or (
        account.platform == Platform.LEETCODE and bool(account.encrypted_session)
    )


def sync_available(account):
    return not needs_session(account) or (
        bool(account.encrypted_session) and session_cipher() is not None
    )


@transaction.atomic
def enqueue(account, *, full=False):
    lock_owner(account.owner)
    locked = PlatformAccount.objects.select_for_update().filter(pk=account.pk).first()
    if locked is None:
        raise InputError("平台账号已删除。")
    expire_stale_jobs(locked)
    if locked.platform not in SYNC_PLATFORMS:
        raise InputError("该平台暂不支持账号同步。")
    existing = locked.jobs.filter(status__in=ACTIVE).first()
    if existing:
        return existing, False
    if locked.platform in {Platform.NOWCODER, Platform.LUOGU}:
        numeric_uid(locked.handle)
    if needs_session(locked):
        if session_cipher() is None:
            raise InputError("站点尚未配置有效的会话加密密钥。")
        if not locked.encrypted_session:
            raise InputError("请先保存该账号的登录会话。")
    full = full and not uses_leetcode_public_feed(locked)
    last = locked.jobs.first()
    if not full and last and last.status == SyncJob.Status.FAILED and last.source_state:
        for state in last.source_state.values():
            if state.get("status") != "done":
                state.update(status="pending", attempts=0, retry_at=None, error="")
        last.status = SyncJob.Status.QUEUED
        last.error = ""
        last.finished_at = None
        last.next_attempt_at = None
        last.attempt_id = None
        last.save(update_fields=["source_state", "status", "error", "finished_at", "next_attempt_at", "attempt_id"])
        return last, True
    return SyncJob.objects.create(account=locked, full=full), True


@transaction.atomic
def claim_next():
    expire_stale_jobs()
    now = timezone.now()
    job = SyncJob.objects.select_for_update(skip_locked=True).filter(
        status=SyncJob.Status.QUEUED,
    ).filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now)).order_by("created_at", "pk").first()
    if job:
        job.status = SyncJob.Status.RUNNING
        job.heartbeat_at = now
        job.started_at = job.started_at or now
        job.attempt_id = uuid4()
        job.next_attempt_at = None
        job.save(update_fields=["status", "heartbeat_at", "started_at", "attempt_id", "next_attempt_at"])
    return job


def current_attempt(job):
    return SyncJob.objects.filter(pk=job.pk, status=SyncJob.Status.RUNNING, attempt_id=job.attempt_id)


class AttemptEnded(Exception):
    pass


def credential_revision(account, source):
    if source == "codeforces":
        encrypted = account.encrypted_api_credentials
    elif source in SESSION_SOURCES:
        encrypted = account.encrypted_session
    else:
        return ""
    return hashlib.sha256(encrypted.encode()).hexdigest() if encrypted else ""


def sources_for(account):
    if account.platform == Platform.NOWCODER:
        return tuple(NOWCODER_READERS)
    if account.platform == Platform.LUOGU:
        return ("luogu-public", "luogu") if account.encrypted_session else ("luogu-public",)
    if uses_leetcode_public_feed(account):
        return (LEETCODE_PUBLIC_SOURCE,)
    if account.platform == Platform.JISUANKE:
        return ("jisuanke-contest", "jisuanke-practice")
    if account.platform == Platform.PTA:
        return ("pta-public", "pta-private") if account.encrypted_session else ("pta-public",)
    return (account.platform,)


def source_state(account, source, job, previous):
    revision = credential_revision(account, source)
    if previous and previous.get("revision") == revision:
        return previous
    watermark = account.sync_watermarks.get(source, {})
    cutoff = None
    if not job.full and watermark.get("revision") == revision:
        cutoff = max(0, watermark["started"] - LOOKBACK_SECONDS)
    return {"status": "pending", "revision": revision, "cutoff": cutoff, "cursor": {},
            "attempts": 0, "error": "", "imported": 0}


def verify_revision(account, source, state):
    if credential_revision(account, source) != state["revision"]:
        raise InputError("同步期间凭据已变更，请继续同步以重新读取该来源。")


@transaction.atomic
def archive_page(job, source, page):
    owner = job.account.owner
    lock_owner(owner)
    account = PlatformAccount.objects.select_for_update().get(pk=job.account_id)
    active = current_attempt(job).select_for_update().first()
    if active is None:
        raise AttemptEnded
    state = active.source_state[source]
    verify_revision(account, source, state)
    active.fetched += page.fetched
    active.skipped += page.skipped
    added = 0
    archive_source = source if source in {"luogu-public", LEETCODE_PUBLIC_SOURCE} else account.platform
    for entry, alias in page.items:
        try:
            with transaction.atomic():
                if alias:
                    remember_nowcoder_alias(entry, alias)
                _, created = archive_entry(owner, entry, archive_source)
        except InputError:
            active.skipped += 1
        else:
            added += int(created)
    active.imported += added
    state["imported"] += added
    state["cursor"] = page.checkpoint or {}
    if page.done:
        state.update(status="done", attempts=0, error="", retry_at=None)
        state["cursor"] = {}
        account.sync_watermarks[source] = {"revision": state["revision"], "started": int(job.started_at.timestamp())}
        account.save(update_fields=["sync_watermarks"])
    active.heartbeat_at = timezone.now()
    active.save(update_fields=["heartbeat_at", "fetched", "imported", "skipped", "source_state"])
    job.source_state = active.source_state


def persist_state(job):
    if not current_attempt(job).update(source_state=job.source_state, heartbeat_at=timezone.now()):
        raise AttemptEnded


@transaction.atomic
def verify_jisuanke_binding(account, session, identity):
    bound = PlatformAccount.objects.select_for_update().get(pk=account.pk)
    if bound.encrypted_session != session.token:
        raise InputError("同步期间会话已变更，请重新同步。")
    if bound.remote_identity and bound.remote_identity != identity:
        raise InputError("计蒜客登录账号与已绑定账号不一致，请另建账号。")
    if not bound.remote_identity:
        bound.remote_identity = identity
        bound.save(update_fields=["remote_identity"])


@sensitive_variables()
def read_source(job, client, source, state):
    account = job.account
    def before_request():
        if not current_attempt(job).update(heartbeat_at=timezone.now()):
            raise AttemptEnded
        if source == "codeforces" or source in SESSION_SOURCES:
            verify_revision(PlatformAccount.objects.get(pk=account.pk), source, state)

    cursor, cutoff = state["cursor"], state["cutoff"]
    if source == "codeforces":
        credentials = load_codeforces_credentials(account) if account.encrypted_api_credentials else None
        return codeforces_pages(client, account.handle, credentials, cursor, cutoff, before_request)
    session = load_session(account) if source in SESSION_SOURCES else None

    def request(url, **kwargs):
        return client.request(account.platform, url, before_request=before_request, session=session, **kwargs)

    if source == "atcoder":
        return atcoder_pages(request, account.handle, cursor, cutoff)
    if source == "luogu-public":
        return luogu_public_pages(request, account.handle)
    if source == "luogu":
        return luogu_pages(request, account.handle, session, cursor, cutoff)
    if source == "leetcode-cn":
        return leetcode_pages(request, account.handle, session, cursor, cutoff)
    if source == LEETCODE_PUBLIC_SOURCE:
        return leetcode_global_public_pages(request, account.handle)
    if source == "leetcode":
        return leetcode_global_pages(request, account.handle, session, cursor, cutoff)
    if source == "qoj":
        return qoj_pages(request, account.handle, cursor, cutoff)
    if source in {"daimayuan", "dashoj"}:
        return hydro_pages(account.platform, DAIMAYUAN if source == "daimayuan" else DASHOJ,
                           request, account.handle, cursor, cutoff)
    if source in {"jisuanke-contest", "jisuanke-practice"}:
        verify_jisuanke_binding(account, session, verify_jisuanke(request))
        if source == "jisuanke-contest":
            return jisuanke_contests(request, account.handle, cursor)
        return jisuanke_practice(request, account.handle, cursor, cutoff)
    if source in {"pta-public", "pta-private"}:
        def pta_session_request(url):
            return client.request(account.platform, url, before_request=before_request, session=load_session(account))

        fallback = pta_session_request if source == "pta-public" and account.encrypted_session else None
        return pta_pages(request, account.handle, cursor, cutoff, private=source == "pta-private",
                         session_request=fallback)
    if source == "vjudge":
        return vjudge_pages(request, account.handle, cursor, cutoff)
    return NOWCODER_READERS[source](request, account.handle, numeric_uid(account.handle), cursor, cutoff)


def fail_source(job, source, error):
    state = job.source_state[source]
    attempts = state["attempts"]
    if isinstance(error, SyncError) and error.retryable and attempts < len(RETRY_DELAYS):
        retry_at = timezone.now() + timedelta(seconds=RETRY_DELAYS[attempts])
        state.update(status="retry", attempts=attempts + 1, retry_at=retry_at.isoformat())
    else:
        state.update(status="failed", retry_at=None)
    state["error"] = str(error)[:240]
    persist_state(job)


def refresh_rating(job, client):
    account = job.account
    reader = RATING_READERS.get(account.platform)
    if reader is None:
        return

    def heartbeat():
        if not current_attempt(job).update(heartbeat_at=timezone.now()):
            raise AttemptEnded

    request = partial(client.request, account.platform, before_request=heartbeat)
    try:
        profile = reader(request, handle=account.handle)
    except (SyncError, InputError) as error:
        fields = {"error": str(error)[:240]}
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, IndexError, OSError):
        fields = {"error": "平台比赛资料格式有变化。"}
    else:
        fields = {"profile": profile, "updated_at": timezone.now(), "error": ""}
    with transaction.atomic():
        locked = PlatformAccount.objects.select_for_update().get(pk=account.pk)
        if not current_attempt(job).select_for_update().exists():
            raise AttemptEnded
        AccountRating.objects.update_or_create(account=locked, defaults=fields)


def run_job(job, client, *, profile_client=None):
    try:
        account = job.account
        job.source_state = {
            source: source_state(account, source, job, job.source_state.get(source))
            for source in sources_for(account)
        }
        persist_state(job)
        for source in job.source_state:
            state = job.source_state[source]
            if state["status"] in {"done", "failed"}:
                continue
            if state.get("retry_at") and parse_datetime(state["retry_at"]) > timezone.now():
                continue
            state.update(status="pending", error="", retry_at=None)
            persist_state(job)
            try:
                for page in read_source(job, client, source, state):
                    archive_page(job, source, page)
            except (SyncError, InputError) as error:
                fail_source(job, source, error)
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                fail_source(job, source, SyncError("上游提交响应结构有变化。"))
        waiting = [parse_datetime(state["retry_at"]) for state in job.source_state.values()
                   if state["status"] == "retry"]
        errors = [f'{SOURCE_LABELS[source]}：{state["error"]}' for source, state in job.source_state.items()
                  if state.get("error")]
        status = SyncJob.Status.QUEUED if waiting else (
            SyncJob.Status.FAILED if errors else SyncJob.Status.SUCCESS
        )
        if profile_client is not None and not waiting:
            refresh_rating(job, profile_client)
        current_attempt(job).update(
            status=status, error="；".join(errors)[:300], next_attempt_at=min(waiting, default=None),
            finished_at=None if waiting else timezone.now(),
        )
    except AttemptEnded:
        return
