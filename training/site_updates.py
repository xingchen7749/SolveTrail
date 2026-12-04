"""File protocol between the administrator console and the host coordinator."""
import json
import os
from pathlib import Path
import re
import time
import uuid

from django.conf import settings
from django.http import HttpResponse, HttpResponseBadRequest

from deploy.site_domains import PROOF_PATH, domain_name

DEFAULT = {"mode": "auto", "time": "04:00"}


def directory():
    value = os.environ.get("SOLVETRAIL_UPDATE_DIR")
    return Path(value) if value else None


def valid_schedule(mode, hour):
    return mode in ("auto", "notify", "off") and bool(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", hour))


def summary():
    root = directory()
    data = {"connected": False, "schedule": DEFAULT}
    if root:
        try:
            data.update(json.loads((root / "status.json").read_text(encoding="utf-8")))
            data["connected"] = time.time() - (root / "heartbeat").stat().st_mtime < 60
        except (OSError, ValueError):
            data["connected"] = False
    return data


def enqueue(action, payload, user_id):
    inbox = directory() / "requests"
    request_id = uuid.uuid4().hex
    temp = inbox / (request_id + ".tmp")
    temp.write_text(json.dumps(dict(action=action, payload=payload, administrator=user_id)), encoding="utf-8")
    temp.replace(temp.with_suffix(".json"))


def domain_summary():
    coordinator = summary()
    root = directory()
    data = {}
    if root:
        try:
            data = json.loads((root / "domains.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    supported = coordinator.get("domain_protocol") == 1 and bool(data)
    data.update(connected=coordinator["connected"], supported=supported,
                writable=bool(supported and coordinator["connected"] and not coordinator.get("recovery")
                              and not coordinator.get("phase")),
                legacy=os.getenv("SOLVETRAIL_HTTPS_HOST", "") if not data.get("version") else "")
    return data


class DomainIngress:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not settings.DOMAIN_INGRESS:
            legacy = os.environ.get("SOLVETRAIL_HTTPS_HOST")
            if legacy and directory() and request.get_host().split(":")[0].lower() == legacy.lower():
                try:
                    adopted = json.loads((directory() / "domain-routes.json").read_text(encoding="utf-8"))["adopted"]
                except FileNotFoundError:
                    adopted = False
                if adopted:
                    return HttpResponse("请将代理指向 HTTPS 后端。", status=421)
            return self.get_response(request)
        try:
            host = request.get_host().lower().removesuffix(":443")
            if not request.is_secure() or domain_name(host) != host:
                raise ValueError
            routes = json.loads((directory() / "domain-routes.json").read_text(encoding="utf-8"))
            row = routes["rows"].get(host)
            if not row:
                legacy = os.environ.get("SOLVETRAIL_HTTPS_HOST", "").lower()
                if not routes["adopted"] and host == legacy:
                    return self.get_response(request)
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return HttpResponseBadRequest("域名或代理协议无效。")
        if request.path == PROOF_PATH and request.method == "GET":
            return HttpResponse(row["proof"], headers={"Cache-Control": "no-store"}, content_type="text/plain")
        if row["role"] == "redirect":
            if request.method not in ("GET", "HEAD"):
                return HttpResponse(status=405)
            return HttpResponse(status=302, headers={"Location": "https://" + routes["primary"] + request.get_full_path(),
                                                   "Cache-Control": "no-store"})
        return self.get_response(request)


class UpdateMaintenance:
    def __init__(self, get_response):
        self.get_response = get_response
        self.root = directory()

    def __call__(self, request):
        if self.root and (self.root / "maintenance").exists() and request.path != "/site-health/":
            return HttpResponse("网站升级中，请稍后刷新。", status=503)
        return self.get_response(request)
