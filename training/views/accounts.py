from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.db.models.functions import Coalesce
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from ..analytics import record_activity, render_training_page
from ..archive import get_account, lock_owner
from ..credentials import (
    SESSION_FIELDS, credential_fields, encrypt_account_fields, session_cipher,
)
from ..forms import AccountForm
from ..models import CatalogJob, Platform, PlatformAccount, Record, SyncJob
from .common import training_view
from ..platforms import InputError
from ..sync import (
    ACTIVE, RATING_READERS, REQUIRED_SESSION_PLATFORMS, SOURCE_LABELS, SYNC_PLATFORMS, enqueue, sync_available, uses_leetcode_public_feed,
    visible_job,
)


PLATFORM_INITIALS = {
    Platform.CODEFORCES: "CF", Platform.ATCODER: "AT", Platform.LUOGU: "LG", Platform.NOWCODER: "NC",
    Platform.LEETCODE_CN: "LC", Platform.LEETCODE: "LC", Platform.QOJ: "QO", Platform.DAIMAYUAN: "DM",
    Platform.DASHOJ: "DJ", Platform.JISUANKE: "JS", Platform.PTA: "PT", Platform.VJUDGE: "VJ",
}
ACCOUNT_LABELS = {
    Platform.LUOGU: "数字 UID", Platform.NOWCODER: "数字 UID", Platform.PTA: "数字 UID",
    Platform.JISUANKE: "账号备注", Platform.DAIMAYUAN: "用户名或 UID", Platform.DASHOJ: "用户名或 UID",
}
PLATFORM_GUIDES = {
    Platform.CODEFORCES: (
        "填写 Codeforces 用户名（字母、数字、下划线、句点、连字符）。默认匿名同步公开提交；"
        "填写 API Key 与 API Secret（在 codeforces.com/settings/api 获取）可启用签名查询。"
    ),
    Platform.ATCODER: "填写 AtCoder 用户名，即可匿名同步公开提交。",
    Platform.LUOGU: (
        "填写数字 UID（个人主页网址末尾的数字）。只填 UID 同步公开过题；"
        "再保存 _uid、__client_id 两个 Cookie 可同步逐条提交。"
    ),
    Platform.NOWCODER: "填写数字 UID，可同步公开的 ACM 练习、在线编程和竞赛提交。",
    Platform.LEETCODE_CN: "可先登记力扣中国站用户名。填齐 LEETCODE_SESSION、csrftoken 两个 Cookie 后才能同步提交历史。",
    Platform.LEETCODE: (
        "填写国际站用户名。只填用户名同步最近 20 条公开 AC；"
        "保存 LEETCODE_SESSION、csrftoken 后同步完整提交历史。"
    ),
    Platform.QOJ: "可先登记 QOJ 用户名。填写 __Host-UOJSESSID 后才能同步该用户名的满分提交。",
    Platform.DAIMAYUAN: "可先登记用户名或 UID。填写 sid Cookie 后才能同步练习提交。",
    Platform.DASHOJ: "填写用户名或 UID，可匿名读取公开练习提交。",
    Platform.JISUANKE: "可先填写账号备注。填齐 s、JSKUSS 两个 Cookie 后才能同步比赛和自由练习，首次同步会绑定站点用户。",
    Platform.PTA: "填写数字用户 ID 同步公开题集；保存 PTASession 后同步该用户已加入的题集。",
    Platform.VJUDGE: "填写 VJudge 用户名（字母、数字、下划线、连字符），按用户名同步公开记录。",
}


def solved_counts(owner):
    return (Record.objects.filter(owner=owner, verdict="AC", account__isnull=False).order_by()
            .values("account_id").annotate(total=Count(Coalesce("problem__canonical_id", "problem_id"), distinct=True))
            .values_list("account_id", "total"))


def sync_sources(job):
    statuses = {"pending": "待处理", "done": "已完成", "failed": "失败", "retry": "等待重试"}
    return [
        {"label": label, "status": statuses[state["status"]], "imported": state["imported"], "error": state["error"]}
        for source, label in SOURCE_LABELS.items() if (state := job.source_state.get(source))
    ] if job else []


def account_rows(owner, *, sync_only=False):
    accounts = PlatformAccount.objects.filter(owner=owner)
    if sync_only:
        accounts = accounts.filter(platform__in=SYNC_PLATFORMS)
    else:
        accounts = accounts.select_related("rating").annotate(record_count=Count("record"))
    rows = []
    key_available = session_cipher() is not None
    for account in accounts:
        can_sync = account.platform in SYNC_PLATFORMS
        fields = SESSION_FIELDS.get(account.platform)
        job = visible_job(account) if can_sync else None
        rows.append({
            "account": account, "job": job, "sources": sync_sources(job),
            "can_sync": can_sync, "session_fields": fields, "key_available": key_available,
            "session_saved": bool(account.encrypted_session),
            "recent_ac_only": uses_leetcode_public_feed(account),
            "api_saved": bool(account.encrypted_api_credentials), "sync_available": sync_available(account),
        })
    if sync_only:
        platform_order = {value: index for index, (value, _) in enumerate(Platform.choices)}
        rows.sort(key=lambda item: (
            platform_order.get(item["account"].platform, len(platform_order)),
            item["account"].handle.casefold(), item["account"].pk,
        ))
    return rows


@sensitive_post_parameters()
@training_view
def accounts(request):
    form = AccountForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        try:
            with transaction.atomic():
                lock_owner(request.user)
                account, created = get_account(request.user, form.cleaned_data["platform"], form.cleaned_data["handle"])
                if created:
                    credentials = encrypt_account_fields(account, request.POST, allow_blank=True)
                    if credentials:
                        for field, value in credentials.items():
                            setattr(account, field, value)
                        account.save(update_fields=list(credentials))
                    if sync_available(account):
                        enqueue(account, full=True)
                        detail = ("已排队同步最近最多 20 条公开 AC。" if uses_leetcode_public_feed(account)
                                  else "已排队完整重扫。")
                    else:
                        detail = "保存登录会话后将自动完整重扫。"
                    message = "平台账号已添加。" + detail
                else:
                    message = "该平台账号已存在。如需更新凭据，请点击「修改」。"
        except InputError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, message)
            return redirect("accounts")
    groups = {}
    for platform in Platform:
        groups[platform] = {
            "platform": platform.value, "name": platform.label, "initials": PLATFORM_INITIALS[platform],
            "label": ACCOUNT_LABELS.get(platform, "用户名"), "guide": PLATFORM_GUIDES[platform],
            "credential_fields": credential_fields(platform),
            "accounts": [], "form": form if form.is_bound and form.data.get("platform") == platform else None,
        }
    counts = dict(solved_counts(request.training_owner))
    rows = account_rows(request.training_owner)
    manage_pk = request.GET.get("manage")
    for item in rows:
        account = item["account"]
        item.update(solved=counts.get(account.pk, 0), rated=account.platform in RATING_READERS,
                    open=str(account.pk) == manage_pk)
        groups[account.platform]["accounts"].append(item)
    return render_training_page(request, "training/accounts.html", {
        "groups": groups.values(), "account_count": len(rows), "platform_errors": form.errors.get("platform"),
        "key_available": session_cipher() is not None,
    })


def has_running_jobs(*job_sets):
    # Workers claim queued rows independently of the account lock.
    for jobs in job_sets:
        statuses = jobs.select_for_update().filter(status__in=ACTIVE).order_by("pk").values_list("status", flat=True)
        if SyncJob.Status.RUNNING in list(statuses):
            return True
    return False


@training_view
@require_POST
@transaction.atomic
def delete_account(request, pk):
    account = get_object_or_404(PlatformAccount.objects.select_for_update(), owner=request.user, pk=pk)
    if has_running_jobs(account.jobs, CatalogJob.objects.filter(account=account)):
        messages.error(request, f"{account} 有任务正在执行，请在任务结束后再删除。")
        return redirect("accounts")
    records = Record.objects.filter(owner=request.user, account=account)
    if request.POST.get("record_count") != str(records.count()):
        messages.error(request, "请重新打开「修改」，核对最新的提交条数后再确认删除。")
        return redirect("accounts")
    records.delete()
    account.delete()
    messages.success(request, f"已删除 {account} 及其提交。")
    return redirect("accounts")


@training_view
@require_POST
def start_sync(request, pk):
    account = get_object_or_404(PlatformAccount, owner=request.user, platform__in=SYNC_PLATFORMS, pk=pk)
    wants_json = request.headers.get("X-Requested-With") == "fetch"
    try:
        _, created = enqueue(account, full=request.POST.get("mode") == "full")
    except InputError as error:
        if wants_json:
            return JsonResponse({"error": str(error)}, status=400)
        messages.error(request, str(error))
    else:
        if created:
            record_activity(request.user, feature="start-sync")
        message = "已加入同步队列。" if created else "已有同步任务在运行。"
        if wants_json:
            return JsonResponse({"message": message, "created": created}, status=202)
        messages.success(request, message)
    return redirect(reverse("accounts") + f"?manage={pk}")


@training_view
@require_POST
def start_all_sync(request):
    rows = account_rows(request.training_owner, sync_only=True)
    started = reused = 0
    errors = []
    for item in rows:
        try:
            _, created = enqueue(item["account"])
        except InputError as error:
            errors.append({"account": str(item["account"]), "error": str(error)})
        else:
            if created:
                started += 1
            else:
                reused += 1
    if started:
        record_activity(request.user, feature="start-all-sync")
    if not rows:
        message = "尚无可同步的平台账号。"
    elif started:
        message = f"已发起 {started} 个账号的同步。"
    else:
        message = "没有新发起的同步。"
    if reused:
        message += f"{reused} 个账号已有任务在运行。"
    if errors:
        message += f"{len(errors)} 个账号暂不可同步。"
    if request.headers.get("X-Requested-With") == "fetch":
        return JsonResponse({"message": message, "started": started, "reused": reused, "errors": errors}, status=202)
    for error in errors:
        messages.error(request, f'{error["account"]} · {error["error"]}')
    messages.success(request, message)
    return redirect("dashboard")


@sensitive_post_parameters()
@training_view
@require_POST
@transaction.atomic
def account_session(request, pk):
    lock_owner(request.user)
    account = get_object_or_404(
        PlatformAccount.objects.select_for_update(),
        owner=request.user, platform__in=(*SESSION_FIELDS, Platform.CODEFORCES), pk=pk,
    )
    is_codeforces = account.platform == Platform.CODEFORCES
    storage = "encrypted_api_credentials" if is_codeforces else "encrypted_session"
    description = "API 凭据" if is_codeforces else "登录会话"
    action = request.POST.get("action")
    if action == "save":
        try:
            encrypted = encrypt_account_fields(account, request.POST)[storage]
        except InputError as error:
            messages.error(request, str(error))
            return redirect(reverse("accounts") + f"?manage={pk}")
    elif action == "clear":
        encrypted = ""
    else:
        return HttpResponse(status=400)
    first_session = account.platform in REQUIRED_SESSION_PLATFORMS and not account.encrypted_session and action == "save"
    if getattr(account, storage) != encrypted:
        setattr(account, storage, encrypted)
        account.sync_watermarks.pop(account.platform, None)
        account.save(update_fields=[storage, "sync_watermarks"])
    detail = ""
    if first_session and not account.jobs.exists():
        enqueue(account, full=True)
        detail = "已排队完整重扫。"
    messages.success(request, f'{description}已{"保存" if action == "save" else "清除"}。{detail}')
    return redirect(reverse("accounts") + f"?manage={pk}")


@training_view
@require_GET
def sync_status(request, pk):
    account = get_object_or_404(PlatformAccount, owner=request.training_owner, platform__in=SYNC_PLATFORMS, pk=pk)
    job = visible_job(account)
    available = sync_available(account)
    if job is None:
        return JsonResponse({"status": "idle", "label": "未同步", "active": False, "available": available})
    stats = {}
    if request.GET.get("stats") == "1" and job.status not in ACTIVE:
        item = {"account": account, "rated": account.platform in RATING_READERS,
                "solved": dict(solved_counts(request.training_owner).filter(account_id=pk)).get(pk, 0)}
        stats["stats_html"] = render_to_string("training/account_stats.html", {"item": item})
    return JsonResponse({
        **stats, "status": job.status, "label": "等待自动重试" if job.next_attempt_at else job.get_status_display(),
        "active": job.status in ACTIVE, "next_attempt_at": job.next_attempt_at, "sources": sync_sources(job),
        "available": available,
        "fetched": job.fetched, "imported": job.imported, "skipped": job.skipped,
        "error": job.error, "finished_at": job.finished_at,
    })
