from datetime import timedelta
from ipaddress import ip_address, ip_network

from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Min, Sum
from django.shortcuts import render
from django.utils import timezone

from training.models import ActivityDay, FeatureDay, UserActivity


PAGES = {
    "training/dashboard.html": "训练总览", "training/records.html": "过题记录",
    "training/problem.html": "题目详情", "training/contest_center.html": "赛事中心",
    "training/tracker.html": "补题 Tracker", "training/accounts.html": "平台账号",
    "training/appearance.html": "外观设置", "training/profile.html": "个人账号",
    "training/profile_change.html": "修改账号资料", "training/avatar_change.html": "换头像",
}
FEATURES = {
    "start-sync": "单账号同步", "start-all-sync": "全部同步", "verify": "参赛核验",
    "progress": "参赛资料刷新", "tracker-refresh": "补题目录刷新", "calendar": "日程刷新",
    "tracker-sync": "Tracker 账号同步",
}


def client_ip(request):
    try:
        peer = ip_address(request.META.get("REMOTE_ADDR", ""))
    except ValueError:
        return None
    try:
        networks = [ip_network(item.strip()) for item in settings.ANALYTICS_TRUSTED_PROXIES.split(",") if item.strip()]
    except ValueError:
        return str(peer)
    chain = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if chain:
        for hop in reversed(chain.split(",")):
            if not any(peer in network for network in networks):
                break
            try:
                peer = ip_address(hop.strip())
            except ValueError:
                return None
    return str(peer)


def login_region(address):
    if not address or not settings.ANALYTICS_GEOLITE2_PATH or not ip_address(address).is_global:
        return ""
    try:
        import maxminddb
    except ImportError:
        return ""
    try:
        with maxminddb.open_database(settings.ANALYTICS_GEOLITE2_PATH) as database:
            record = database.get(address) or {}
        areas = [record.get("country", {}), *record.get("subdivisions", [])]
        names = [area.get("names", {}) for area in areas]
        return " · ".join(name.get("zh-CN") or name.get("en", "") for name in names).strip(" ·")[:160]
    except (OSError, ValueError, maxminddb.InvalidDatabaseError):
        return ""


@transaction.atomic
def record_activity(user, *, feature="", page=False, login=None):
    now = timezone.now()
    day = timezone.localdate(now, timezone.get_default_timezone())
    activity, _ = UserActivity.objects.select_for_update().get_or_create(user=user, defaults={"last_active_at": now})
    if now >= activity.last_active_at:
        activity.last_active_at = now
    if login is not None:
        activity.login_ip, activity.login_region = login
    activity.save()
    daily, _ = ActivityDay.objects.get_or_create(user=user, day=day)
    if page:
        ActivityDay.objects.filter(pk=daily.pk).update(views=F("views") + 1)
    if feature:
        usage, _ = FeatureDay.objects.get_or_create(user=user, day=day, feature=feature)
        FeatureDay.objects.filter(pk=usage.pk).update(uses=F("uses") + 1)


def record_login(sender, request, user, **kwargs):
    if request is not None:
        address = client_ip(request)
        record_activity(user, login=(address, login_region(address)))


def render_training_page(request, template, context):
    response = render(request, template, context)
    if request.method == "GET" and template in PAGES and request.headers.get("X-SolveTrail-Fragment") != "1":
        record_activity(request.user, feature=template, page=True)
    return response


def report():
    now = timezone.now()
    daily = ActivityDay.objects.values("day").annotate(dau=Count("pk"), pv=Sum("views")).order_by("-day")
    usage = FeatureDay.objects.values("feature").annotate(total=Sum("uses")).order_by("-total", "feature")
    labels = {**PAGES, **FEATURES}
    totals = ActivityDay.objects.aggregate(first_day=Min("day"), pv=Sum("views"))
    return {**totals, "daily": daily, "dau": ActivityDay.objects.filter(day=timezone.localdate(now)).count(),
            "online": UserActivity.objects.filter(last_active_at__gt=now - timedelta(minutes=5)).count(),
            "features": [(labels.get(row["feature"], row["feature"]), row["total"]) for row in usage]}
