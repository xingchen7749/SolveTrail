from functools import wraps
import re

from django.conf import settings
from deploy.site_domains import ACTIONS, ROLES, domain_name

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

from .. import site_updates
from ..forms import ConsoleGroupForm, ConsoleUserForm, RegisterForm
from ..models import AdminMemberLink, CatalogJob, Contest, ContestParticipation, PlatformAccount, Record, SyncJob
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
def site_updates_page(request):
    return render(request, "training/admin_console.html", {"section": "updates", "update": site_updates.summary()})


@administrator_only
@require_http_methods(["GET"])
def site_update_status(request):
    return JsonResponse(site_updates.summary())


@administrator_only
@require_http_methods(["GET"])
def domains_page(request):
    state = site_updates.domain_summary()
    candidate = (state.get("pending") or {}).get("name")
    can_confirm = settings.DOMAIN_INGRESS and request.is_secure() and request.get_host().lower().removesuffix(":443") == candidate
    return render(request, "training/admin_console.html",
                  {"section": "domains", "domains": state, "can_confirm": can_confirm})


@administrator_only
@require_http_methods(["GET"])
def domains_status(request):
    return JsonResponse(site_updates.domain_summary())


@administrator_only
@require_http_methods(["POST"])
def domain_action(request, action):
    state = site_updates.domain_summary()
    if not state["writable"]:
        return HttpResponse("宿主机离线、正在维护或尚未启用域名管理。", status=503)
    try:
        name = domain_name(request.POST.get("name"))
        revision = int(request.POST.get("revision", ""))
    except (TypeError, ValueError):
        return HttpResponseBadRequest("请输入完整域名并刷新页面。")
    if action not in ACTIONS:
        return HttpResponseBadRequest("未知域名操作。")
    if revision != state["revision"]:
        return HttpResponse("页面状态已更新，请刷新。", status=409)
    role = request.POST.get("role", "independent")
    old = request.POST.get("old", "independent")
    if role not in ROLES or old not in (*ROLES, "disabled"):
        return HttpResponseBadRequest("域名用途无效。")
    if action == "confirm":
        pending = state.get("pending") or {}
        if (not settings.DOMAIN_INGRESS or not request.is_secure()
                or request.get_host().lower().removesuffix(":443") != name
                or pending.get("name") != name or pending.get("stage") != "confirm"):
            raise PermissionDenied
    try:
        site_updates.enqueue("domain", dict(operation=action, name=name, revision=revision, role=role, old=old),
                             request.user.pk)
    except OSError:
        return HttpResponse("域名请求未能写入。", status=503)
    messages.success(request, "已提交域名请求，刷新查看结果。")
    return redirect("domains")


@administrator_only
@require_http_methods(["POST"])
def site_update_request(request, action):
    state = site_updates.summary()
    if not state["connected"]:
        return HttpResponse("宿主机未连接。", status=503)
    payload = {}
    if action == "settings":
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
        site_updates.enqueue(action, payload, request.user.pk)
    except OSError:
        return HttpResponse("升级请求未能写入。", status=503)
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
    if section not in ("users", "groups", "activity"):
        section = "users"
    return render(request, "training/admin_console.html", {
        "section": section, "entries": entries,
        "members": eligible_members().order_by("username"),
        "linked_member_id": (AdminMemberLink.objects.filter(administrator=request.user)
                             .values_list("member_id", flat=True).first()),
        "user_count": get_user_model().objects.count(), "group_count": Group.objects.count(),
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
        "title": "用户管理", "user_list": True, "query": query, "page_obj": paginate(request, users),
        "total": get_user_model().objects.count() if dialog_request(request) else None,
        "add_url": reverse("admin-user-add"), "edit_route": "admin-user-edit",
    })


@administrator_only
@require_http_methods(["GET", "HEAD"])
def group_list(request):
    groups = Group.objects.annotate(member_count=Count("user")).order_by("name", "pk")
    query = request.GET.get("q", "").strip()
    if query:
        groups = groups.filter(name__icontains=query)
    return render_console_page(request, "training/console_list.html", {
        "title": "权限组", "query": query, "page_obj": paginate(request, groups),
        "total": Group.objects.count() if dialog_request(request) else None,
        "add_url": reverse("admin-group-add"), "edit_route": "admin-group-edit",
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


@administrator_only
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.atomic
def group_edit(request, pk=None):
    obj = target_for_request(request, Group, pk) if pk is not None else None
    form = ConsoleGroupForm(request.POST if request.method == "POST" else None, instance=obj)
    if save_form(request, form, CHANGE if obj else ADDITION):
        if dialog_request(request):
            return redirect("admin-group-edit", pk=form.instance.pk)
        return redirect("admin-groups")
    return render_console_page(request, "training/console_form.html", {
        "title": f"编辑权限组 · {obj}" if obj else "新建权限组", "form": form,
        "back_url": reverse("admin-groups"), "back_label": "权限组",
        "delete_url": reverse("admin-group-delete", args=[pk]) if obj else "",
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


@administrator_only
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.atomic
def group_delete(request, pk):
    obj = target_for_request(request, Group, pk)
    impact = {"移除成员关系": obj.user_set.count(), "移除权限关联": obj.permissions.count()}
    key = confirmation_key(obj, impact)
    if request.method == "POST" and request.POST.get("confirmation") == key:
        log_action(request, obj, DELETION)
        obj.delete()
        messages.success(request, "已删除权限组。")
        return redirect("admin-groups")
    error = "请核对当前删除范围并确认。" if request.method == "POST" else ""
    return render_console_page(request, "training/console_delete.html", {
        "title": f"删除权限组 · {obj}", "impact": impact, "confirmation": key, "error": error,
        "back_url": reverse("admin-group-edit", args=[pk]),
    }, status=409 if error else 200)
