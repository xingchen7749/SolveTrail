import hashlib
import json
from dataclasses import dataclass, replace
from datetime import UTC

from django.contrib.auth import get_user_model
from django.db import connection
from django.utils.dateparse import parse_datetime

from training.models import Platform, PlatformAccount, Problem, Record
from training.platforms import (
    InputError, ProblemRef, canonical_url, normalize_handle, resolve_problem, vjudge_original,
)

VERDICT_LABELS = {
    "AC": "通过", "WA": "答案错误", "TLE": "超时", "MLE": "超内存",
    "RE": "运行错误", "CE": "编译错误", "PE": "格式错误", "PARTIAL": "部分得分",
    "PENDING": "判题中", "SKIPPED": "跳过", "OTHER": "其他",
}
VERDICT_ALIASES = {
    "OK": "AC", "ACCEPTED": "AC", "WRONG_ANSWER": "WA",
    "TIME_LIMIT_EXCEEDED": "TLE", "MEMORY_LIMIT_EXCEEDED": "MLE",
    "RUNTIME_ERROR": "RE", "COMPILATION_ERROR": "CE", "PRESENTATION_ERROR": "PE",
    "TESTING": "PENDING", "SUBMITTED": "PENDING", "QUEUEING": "PENDING",
    "FAILED": "OTHER", "IDLENESS_LIMIT_EXCEEDED": "OTHER",
    "SECURITY_VIOLATED": "OTHER", "CRASHED": "OTHER",
    "INPUT_PREPARATION_CRASHED": "OTHER", "CHALLENGED": "OTHER", "REJECTED": "OTHER",
}
UPSTREAM_SOURCES = (
    Platform.CODEFORCES, Platform.ATCODER, Platform.NOWCODER, Platform.LUOGU,
    Platform.LEETCODE_CN, Platform.LEETCODE, Platform.QOJ,
    Platform.DAIMAYUAN, Platform.DASHOJ, Platform.JISUANKE, Platform.PTA, Platform.VJUDGE,
)


def normalize_verdict(raw):
    key = raw.strip().upper().replace(" ", "_")
    key = VERDICT_ALIASES.get(key, key)
    if key not in VERDICT_LABELS:
        raise InputError("无法识别判题结果。")
    return key


def parse_timestamp(raw):
    if not raw.strip():
        return None
    try:
        stamp = parse_datetime(raw.strip())
    except ValueError:
        stamp = None
    if stamp is None or stamp.tzinfo is None:
        raise InputError("提交时间须为带时区的 ISO 8601 日期时间，例如 2026-01-01T12:00:00+08:00。")
    return stamp


@dataclass(frozen=True)
class Entry:
    ref: ProblemRef
    verdict: str
    title: str = ""
    handle: str = ""
    submitted_at: str = ""
    external_id: str = ""


def build_entry(*, platform="", key="", url="", verdict="AC", handle="", title="", submitted_at="", external_id=""):
    if any("\x00" in value for value in (platform, key, url, verdict, handle, title, submitted_at, external_id)):
        raise InputError("输入中包含无效字符。")
    ref = resolve_problem(platform, "" if url.strip() else key, url)
    if url.strip() and key.strip():
        explicit_ref = resolve_problem(ref.platform, key)
        if explicit_ref.key != ref.key and canonical_ref(explicit_ref).key != canonical_ref(ref).key:
            raise InputError("题号与链接指向不同的题目。")
    handle = normalize_handle(ref.platform, handle)[0] if handle.strip() else ""
    stamp = parse_timestamp(submitted_at)
    title = title.strip()
    external_id = external_id.strip()
    if len(title) > 250 or len(external_id) > 128:
        raise InputError("题名或外部提交 ID 过长。")
    if ref.platform == Platform.CODEFORCES and external_id:
        if not external_id.isascii() or not external_id.isdecimal() or int(external_id) < 1:
            raise InputError("Codeforces 外部提交 ID 必须是正整数。")
        external_id = str(int(external_id))
    return Entry(
        ref, normalize_verdict(verdict), title, handle, stamp.astimezone(UTC).isoformat() if stamp else "",
        external_id,
    )


def identity(entry):
    account_key = normalize_handle(entry.ref.platform, entry.handle)[1] if entry.handle else ""
    if entry.external_id:
        scope = "" if entry.ref.platform == Platform.CODEFORCES else account_key
        fields = [entry.ref.platform, "external", scope, entry.external_id]
    else:
        fields = [
            entry.ref.platform, "local", entry.ref.key, account_key, entry.submitted_at, entry.verdict,
        ]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def lock_owner(owner):
    get_user_model().objects.select_for_update(no_key=True).only("pk").get(pk=owner.pk)


def get_account(owner, platform, raw):
    handle, key = normalize_handle(platform, raw)
    return PlatformAccount.objects.get_or_create(
        owner=owner, platform=platform, handle_key=key, defaults={"handle": handle},
    )


def lock_nowcoder_catalog():
    # Alias registration can move records and links across owners. Serialize it with other catalog writes.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [136819, 1])


def canonical_ref(ref):
    if ref.platform == Platform.NOWCODER and ":" in ref.key:
        canonical = Problem.objects.filter(
            platform=ref.platform, key=ref.key, canonical__isnull=False,
        ).values_list("canonical__key", "canonical__url").first()
        if canonical:
            key, url = canonical
            return replace(ref, key=key, url=url or canonical_url(ref.platform, key))
    return ref


def get_problem(ref, title=""):
    original = vjudge_original(ref) if ref.platform == Platform.VJUDGE else None
    if original and original.platform == Platform.NOWCODER:
        lock_nowcoder_catalog()
    if ref.platform == Platform.NOWCODER:
        lock_nowcoder_catalog()
        ref = canonical_ref(ref)
    problem, created = Problem.objects.get_or_create(
        platform=ref.platform, key=ref.key, defaults={"title": title, "url": ref.url},
    )
    if original and not problem.canonical_id:
        target = get_problem(original)
        problem.canonical = target
        Problem.objects.filter(pk=problem.pk, canonical__isnull=True).update(canonical=target)
    if not created:
        updates = {}
        if title and not problem.title:
            updates["title"] = title
        if ref.url and not problem.url:
            updates["url"] = ref.url
        if updates:
            Problem.objects.filter(pk=problem.pk).update(**updates)
    return problem


def remember_nowcoder_alias(entry, alias_key):
    target = get_problem(entry.ref, entry.title)
    alias, created = Problem.objects.get_or_create(
        platform=Platform.NOWCODER, key=alias_key,
        defaults={"url": canonical_url(Platform.NOWCODER, alias_key), "canonical": target},
    )
    if created or alias.canonical_id == target.pk:
        return
    if alias.canonical_id:
        raise InputError("牛客比赛题位与既有题号映射冲突。")

    for record in Record.objects.filter(problem=alias).select_related("account").iterator():
        if not record.external_id:
            key = identity(Entry(
                entry.ref, record.verdict, handle=record.account.handle if record.account else "",
                submitted_at=record.submitted_at.isoformat() if record.submitted_at else "",
            ))
            duplicate = Record.objects.filter(owner_id=record.owner_id, identity=key, problem=target).first()
            if duplicate:
                duplicate.sources = list(dict.fromkeys([*duplicate.sources, *record.sources]))
                duplicate.original_url = duplicate.original_url or record.original_url
                duplicate.save(update_fields=["sources", "original_url"])
                record.delete()
                continue
            record.identity = key
        record.problem = target
        record.original_url = record.original_url or alias.url
        record.save(update_fields=["problem", "identity", "original_url"])

    Problem.objects.filter(canonical=alias).update(canonical=target)
    alias.canonical = target
    alias.save(update_fields=["canonical"])


def find_record(owner, entry, record_key):
    match = Record.objects.filter(owner=owner, identity=record_key).first()
    if match or not entry.submitted_at or not entry.handle:
        return match
    handle_key = normalize_handle(entry.ref.platform, entry.handle)[1]
    candidates = Record.objects.filter(
        owner=owner, problem__platform=entry.ref.platform, problem__key=entry.ref.key,
        account__handle_key=handle_key, submitted_at=entry.submitted_at, verdict=entry.verdict,
    )
    if entry.external_id:
        candidates = candidates.filter(external_id="")
    else:
        candidates = candidates.exclude(external_id="")
    candidates = list(candidates[:2])
    return candidates[0] if len(candidates) == 1 else None


def archive_entry(owner, entry, source):
    """Call inside a transaction with the owner's row locked."""
    problem = get_problem(entry.ref, entry.title)
    if entry.ref.key != problem.key:
        entry = replace(entry, ref=replace(entry.ref, key=problem.key, url=problem.url))
    account = get_account(owner, entry.ref.platform, entry.handle)[0] if entry.handle else None
    if source == "luogu-public":
        record_key = hashlib.sha256(f"luogu-public:{account.pk}:{problem.pk}".encode()).hexdigest()
        record, created = Record.objects.get_or_create(
            owner=owner, identity=record_key,
            defaults={"problem": problem, "account": account, "verdict": "AC",
                      "original_url": entry.ref.original_url or problem.url, "sources": [source]},
        )
        return record, created
    record_key = identity(entry)
    match = find_record(owner, entry, record_key)
    stamp = parse_timestamp(entry.submitted_at)
    if not match:
        return Record.objects.create(
            owner=owner, problem=problem, account=account, identity=record_key,
            external_id=entry.external_id, verdict=entry.verdict, submitted_at=stamp,
            original_url=entry.ref.original_url, sources=[source],
        ), True

    if match.problem_id != problem.pk:
        raise InputError("外部提交 ID 已关联另一道题。")
    if match.account_id and account and match.account_id != account.pk:
        raise InputError("外部提交 ID 已关联另一个账号。")
    if entry.external_id and not match.external_id:
        match.external_id = entry.external_id
        match.identity = record_key
    if account and not match.account_id:
        match.account = account
    if stamp and (source in UPSTREAM_SOURCES or not match.submitted_at):
        match.submitted_at = stamp
    if source in UPSTREAM_SOURCES:
        match.verdict = entry.verdict
    if entry.ref.original_url and not match.original_url:
        match.original_url = entry.ref.original_url
    if source not in match.sources:
        match.sources = [*match.sources, source]
    match.save()
    return match, False
