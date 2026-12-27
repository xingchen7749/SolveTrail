from functools import wraps
import re

from django.contrib import messages
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from django.utils import timezone

from training.contests import calendar_sources
from training.forms import ConsoleUserForm, RegisterForm, UpdateScheduleForm
from training.models import (
    UpdateSchedule, ContestCenterSource, AdminMemberLink, CatalogJob, Contest, ContestParticipation,
    PlatformAccount, Record, SyncJob,
)
from training.services import analytics, site_updates, update_schedules
from .accounts import has_running_jobs
from .common import is_valid_site_pk, paginate


def administrator_only(view):
    @never_cache
    @login_required
    @wraps(view)
    def checked(request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return checked


def eligible_members():
    return get_user_model().objects.filter(is_active=True, is_superuser=False, is_staff=False)


@require_http_methods(["GET"])
def site_health(request):
    # Query a migrated table so a missing schema also fails readiness.
    get_user_model().objects.filter(is_active=True, is_superuser=True).get()
    return HttpResponse("ready", content_type="text/plain")


@administrator_only
@require_http_methods(["GET"])
def analytics_page(request):
    users = get_user_model().objects.select_related("activity_summary").order_by("pk")
    return render(request, "training/admin_console.html", {
        "section": "analytics", "page_obj": paginate(request, users), **analytics.report(),
    })


@administrator_only
@require_http_methods(["GET", "POST"])
def automatic_updates(request):
    bound = None
    kind = request.POST.get("kind")
    action = request.POST.get("action", "")
    rows = []
    if request.method == "POST":
        if kind not in UpdateSchedule.Kind.values:
            return HttpResponseBadRequest("无效的更新操作。")
        rows = [part.strip() for value in request.POST.getlist("times")
                for part in value.replace("，", ",").split(",")]
        if action == "add":
            rows.append("")
        elif action.startswith("remove:"):
            index = action.removeprefix("remove:")
            if not re.fullmatch(r"[0-9]{1,5}", index) or int(index) >= len(rows):
                return HttpResponseBadRequest("无效的时间行。")
            rows.pop(int(index))
        elif action not in ("save", "run"):
            return HttpResponseBadRequest("无效的更新操作。")
    if action in ("save", "run"):
        with transaction.atomic():
            schedule = UpdateSchedule.objects.select_for_update().get(pk=kind)
            now = timezone.now()
            if request.POST["action"] == "run":
                update_schedules.dispatch(schedule, now)
                detail = "立即更新：" + schedule.result
            else:
                data = request.POST.copy()
                data["times"] = ",".join(rows)
                bound = UpdateScheduleForm(data, auto_id=f"id_{kind}_%s")
                if bound.is_valid():
                    enabled, times = bound.cleaned_data["enabled"], bound.cleaned_data["times"]
                    if (enabled, times) != (schedule.enabled, schedule.times):
                        schedule.enabled, schedule.times = enabled, times
                        schedule.next_at = update_schedules.slots(times, now)[1] if enabled else None
                        schedule.save()
                    detail = "定时更新：" + (", ".join(times) if enabled else "已暂停")
            if bound is None or bound.is_valid():
                log_action(request, schedule, CHANGE, detail)
                messages.success(request, f"{schedule} · {detail}")
                return redirect("automatic-updates")
    groups = []
    for schedule in UpdateSchedule.objects.order_by("kind"):
        form = bound if bound is not None and schedule.pk == kind else UpdateScheduleForm(
            initial={"enabled": ("enabled" in request.POST) if schedule.pk == kind else schedule.enabled},
            auto_id=f"id_{schedule.pk}_%s")
        next_at = schedule.next_at
        now = timezone.now()
        pending = schedule.enabled and (next_at is None or next_at <= now)
        if pending:
            next_at = update_schedules.slots(schedule.times, now)[1]
        groups.append((schedule, form, next_at, pending, rows if schedule.pk == kind else schedule.times))
    sources = {row.platform: row for row in ContestCenterSource.objects.filter(kind="calendar")}
    return render(request, "training/admin_console.html", {
        "section": "automatic", "groups": groups,
        "calendar_sources": [(platform.label, sources.get(platform)) for platform in calendar_sources.PLATFORMS],
    })


@administrator_only
@require_http_methods(["GET"])
def site_updates_page(request):
    update = site_updates.summary(request.GET.get("check"))
    return render(request, "training/admin_console.html", {
        "section": "updates", "update": update, "history": paginate(request, update.get("history", []), 20),
    })


@administrator_only
@require_http_methods(["GET"])
def site_update_status(request):
    return JsonResponse(site_updates.summary(request.GET.get("check")))


@administrator_only
@require_http_methods(["POST"])
def site_update_request(request, action):
    state = site_updates.summary()
    if not state["connected"]:
        return HttpResponse("宿主机未连接。", status=503)
    payload = {}
    if action == "android":
        if state.get("recovery") or not state.get("android_protocol"):
            return HttpResponse("请先恢复或更新宿主机升级程序。", status=409)
    elif action == "settings":
        payload = {key: request.POST.get(key, "") for key in ("mode", "time")}
        if not site_updates.valid_schedule(payload["mode"], payload["time"]):
            return HttpResponseBadRequest("升级设置无效。")
    elif action == "upgrade":
        revision = request.POST.get("revision", "")
        if (state.get("recovery") or not re.fullmatch("[0-9a-f]{40}", revision)
                or revision != state.get("latest") or revision == state.get("current")):
            return HttpResponse("请重新核对版本与恢复状态。", status=409)
        payload["revision"] = revision
    try:
        request_id = site_updates.enqueue(action, payload, request.user.pk)
    except OSError:
        return HttpResponse("升级请求未能写入。", status=503)
    if action == "check":
        return redirect(f"{reverse('site-updates')}?check={request_id}")
    messages.success(request, "已提交到宿主机，刷新查看进度。")
    return redirect("site-updates")


@administrator_only
@require_http_methods(["POST"])
@transaction.atomic
def member_link(request):
    administrator = get_user_model().objects.select_for_update().get(pk=request.user.pk)
    value = request.POST.get("member")
    links = AdminMemberLink.objects.filter(administrator=administrator)
    if value == "":
        link = links.select_related("member").first()
        if link:
            links.delete()
            log_action(request, link.member, CHANGE, "解除成员关联")
    elif value and is_valid_site_pk(value):
        member = get_object_or_404(eligible_members().select_for_update(), pk=value)
        if not links.filter(member=member).exists():
            AdminMemberLink.objects.update_or_create(administrator=administrator, defaults={"member": member})
            log_action(request, member, CHANGE, "关联成员")
    else:
        return HttpResponseBadRequest("请选择成员。")
    messages.success(request, "已保存训练资料关联设置。")
    return redirect("admin-console")


def dialog_request(request):
    return request.headers.get("X-SolveTrail-Dialog") == "1"


def render_console_page(request, template, context, status=200):
    if dialog_request(request):
        context["console_layout"] = "training/console_fragment.html"
    return render(request, template, context, status=status)


def target_for_request(request, model, pk):
    rows = model.objects.all()
    if request.method == "POST":
        rows = rows.select_for_update()
    return get_object_or_404(rows, pk=pk)


def log_action(request, obj, flag, detail=""):
    LogEntry.objects.create(user_id=request.user.pk, content_type=ContentType.objects.get_for_model(obj),
                            object_id=str(obj.pk), object_repr=str(obj)[:200], action_flag=flag,
                            change_message=detail)


@administrator_only
@require_http_methods(["GET", "HEAD"])
def console(request):
    content_types = ContentType.objects.get_for_models(get_user_model(), Group)
    entries = LogEntry.objects.filter(
        user=request.user, content_type__in=content_types.values(),
    ).order_by("-action_time", "-pk")[:10]
    section = request.GET.get("section", "users")
    if section not in ("users", "activity"):
        section = "users"
    return render(request, "training/admin_console.html", {
        "section": section, "entries": entries,
        "members": eligible_members().order_by("username"),
        "linked_member_id": (AdminMemberLink.objects.filter(administrator=request.user)
                             .values_list("member_id", flat=True).first()),
        "user_count": get_user_model().objects.count(),
    })


@administrator_only
@require_http_methods(["GET", "HEAD"])
def user_list(request):
    users = get_user_model().objects.order_by("username", "pk")
    query = request.GET.get("q", "").strip()
    if query:
        users = users.filter(Q(username__icontains=query) | Q(email__icontains=query)
                             | Q(first_name__icontains=query) | Q(last_name__icontains=query))
    return render_console_page(request, "training/console_list.html", {
        "title": "用户管理", "query": query, "page_obj": paginate(request, users),
        "total": get_user_model().objects.count() if dialog_request(request) else None,
        "add_url": reverse("admin-user-add"), "edit_route": "admin-user-edit",
    })


def save_form(request, form, flag):
    if not form.is_bound or not form.is_valid():
        return False
    try:
        with transaction.atomic():
            obj = form.save()
    except IntegrityError:
        # Another request may have claimed the same unique name since validation.
        form.validate_unique()
        if not form.errors:
            raise
        return False
    log_action(request, obj, flag)
    messages.success(request, f"已保存「{obj}」。")
    return True


@administrator_only
@require_http_methods(["GET", "HEAD", "POST"])
@sensitive_post_parameters("password1", "password2")
@transaction.atomic
def user_edit(request, pk=None):
    obj = target_for_request(request, get_user_model(), pk) if pk is not None else None
    data = request.POST if request.method == "POST" else None
    form = ConsoleUserForm(data, instance=obj) if obj else RegisterForm(data)
    if save_form(request, form, CHANGE if obj else ADDITION):
        if dialog_request(request):
            return redirect("admin-user-edit", pk=form.instance.pk)
        return redirect("admin-users")
    return render_console_page(request, "training/console_form.html", {
        "title": f"编辑用户 · {obj}" if obj else "新建用户", "form": form, "target_user": obj,
        "back_url": reverse("admin-users"), "back_label": "用户管理",
        "delete_url": reverse("admin-user-delete", args=[pk]) if obj and not obj.is_superuser else "",
    })


@administrator_only
@require_http_methods(["GET", "HEAD", "POST"])
@sensitive_post_parameters("new_password1", "new_password2")
@transaction.atomic
def user_password(request, pk):
    obj = target_for_request(request, get_user_model(), pk)
    form = SetPasswordForm(obj, request.POST if request.method == "POST" else None)
    if form.is_bound and form.is_valid():
        form.save()
        log_action(request, obj, CHANGE, "修改密码")
        if obj.pk == request.user.pk:
            update_session_auth_hash(request, obj)
        messages.success(request, "密码已更新。")
        return redirect("admin-user-edit", pk=pk)
    return render_console_page(request, "training/console_form.html", {
        "title": f"修改密码 · {obj}", "form": form, "back_url": reverse("admin-user-edit", args=[pk]),
        "back_label": "编辑用户",
    })


def confirmation_key(obj, impact):
    return salted_hmac("console.delete", str((obj._meta.label, obj.pk, str(obj), impact))).hexdigest()


@administrator_only
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.atomic
def user_delete(request, pk):
    obj = target_for_request(request, get_user_model(), pk)
    if obj.is_superuser:
        raise PermissionDenied
    accounts = PlatformAccount.objects.filter(owner=obj).order_by("pk")
    if request.method == "POST":
        accounts = accounts.select_for_update()
    accounts = list(accounts)
    records = Record.objects.filter(owner=obj)
    counts = dict(records.values_list("account_id").annotate(total=Count("pk")).order_by())
    sources = [(str(account), counts.get(account.pk, 0)) for account in accounts]
    catalog_jobs = CatalogJob.objects.filter(Q(owner=obj) | Q(account__in=accounts))
    sync_jobs = SyncJob.objects.filter(account__in=accounts)
    impact = {"平台账号": len(accounts), "归档提交": sum(counts.values()),
              "私人比赛": Contest.objects.filter(account__in=accounts).count(),
              "参赛记录": ContestParticipation.objects.filter(account__in=accounts).count(),
              "同步与目录任务": sync_jobs.count() + catalog_jobs.count()}
    key = confirmation_key(obj, (sources, impact))
    error = ""
    if request.method == "POST":
        if request.POST.get("confirmation") != key:
            error = "请核对当前删除范围并确认。"
        elif has_running_jobs(sync_jobs, catalog_jobs):
            error = "该用户有任务正在执行，请等待任务结束后再删除。"
        else:
            log_action(request, obj, DELETION)
            records.delete()  # Record.account uses PROTECT.
            obj.delete()
            messages.success(request, "已删除用户及其训练数据。")
            return redirect("admin-users")
    return render_console_page(request, "training/console_delete.html", {
        "title": f"删除用户 · {obj}", "sources": sources, "impact": impact, "confirmation": key,
        "error": error, "back_url": reverse("admin-user-edit", args=[pk]),
    }, status=409 if error else 200)
