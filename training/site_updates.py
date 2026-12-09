"""File protocol between the administrator console and the host coordinator."""
import json
import os
from pathlib import Path
import re
import time
import uuid

from django.http import HttpResponse

DEFAULT = {"mode": "auto", "time": "04:00"}


def directory():
    value = os.environ.get("SOLVETRAIL_UPDATE_DIR")
    return Path(value) if value else None


def valid_schedule(mode, hour):
    return mode in ("auto", "notify", "off") and bool(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", hour))


def summary():
    root = directory()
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
    return data


def enqueue(action, payload, user_id):
    inbox = directory() / "requests"
    request_id = uuid.uuid4().hex
    temp = inbox / (request_id + ".tmp")
    temp.write_text(json.dumps(dict(action=action, payload=payload, administrator=user_id)), encoding="utf-8")
    temp.replace(temp.with_suffix(".json"))


class UpdateMaintenance:
    def __init__(self, get_response):
        self.get_response = get_response
        self.root = directory()

    def __call__(self, request):
        if self.root and (self.root / "maintenance").exists() and request.path != "/site-health/":
            return HttpResponse("网站升级中，请稍后刷新。", status=503)
        return self.get_response(request)
