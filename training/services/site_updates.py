"""File protocol between the administrator console and the host coordinator."""
import json
import os
from pathlib import Path
import re
import time
import uuid

from django.http import HttpResponse, JsonResponse

DEFAULT = {"mode": "auto", "time": "04:00"}


def directory():
    value = os.environ.get("SOLVETRAIL_UPDATE_DIR")
    return Path(value) if value else None


def valid_schedule(mode, hour):
    return mode in ("auto", "notify", "off") and bool(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", hour))


def summary(check_id=None):
    root = directory()
    if not re.fullmatch("[0-9a-f]{32}", check_id or ""):
        check_id = None
    queued = bool(check_id and root and (root / "requests" / (check_id + ".json")).exists())
    data = {"connected": False, "schedule": DEFAULT, "routes": []}
    if root:
        try:
            data.update(json.loads((root / "status.json").read_text(encoding="utf-8")))
            data["connected"] = time.time() - (root / "heartbeat").stat().st_mtime < 60
        except (OSError, ValueError):
            data["connected"] = False
    if "history" not in data:
        current = data.get("current")
        data["history"] = [{"revision": current, "installed_at": None}] if current else []
    manual = data.pop("manual_check", {})
    legacy = "请核对宿主机状态目录中的 site_updater.py 是否已更新，并重启升级程序。"
    if check_id:
        data["check_id"] = check_id
        latest = data.get("latest")
        data.update(latest="", checked="", routes=[])
        if manual.get("id") == check_id:
            for key in ("checked", "routes", "latest", "message"):
                data[key] = manual[key]
            data["check_phase"] = manual["phase"]
            data["stale_check"] = latest != manual["latest"]
        elif queued:
            data.update(check_phase="queued", message="等待宿主机检查。")
        elif not data.get("check_protocol"):
            data.update(check_phase="unknown", message="宿主机未回报本次请求编号。" + legacy)
        else:
            data.update(check_phase="unknown", message="尚无此请求的检查结果。若已有更新的手动检查，请查看最新结果。")
    elif data.get("checked") and not data.get("routes"):
        data["message"] = "宿主机未返回 GitHub 线路结果。" + legacy
    return data


def enqueue(action, payload, user_id):
    inbox = directory() / "requests"
    request_id = uuid.uuid4().hex
    temp = inbox / (request_id + ".tmp")
    temp.write_text(json.dumps(dict(action=action, payload=payload, administrator=user_id)), encoding="utf-8")
    temp.replace(temp.with_suffix(".json"))
    return request_id


class UpdateMaintenance:
    def __init__(self, get_response):
        self.get_response = get_response
        self.root = directory()

    def __call__(self, request):
        if self.root and (self.root / "maintenance").exists() and request.path != "/site-health/":
            if request.path == "/api/v1/contests/":
                return JsonResponse({"error": {"code": "maintenance", "message": "网站升级中，请稍后重试"}}, status=503)
            return HttpResponse("网站升级中，请稍后刷新。", status=503)
        return self.get_response(request)
