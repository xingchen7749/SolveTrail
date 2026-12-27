"""Public Android download page and read-only files managed by the host updater."""

import json
import re
from functools import lru_cache
from io import BytesIO

import qrcode
from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from training.services.site_updates import directory


def download_context(request):
    agent = request.headers.get("User-Agent", "").lower()
    client = re.search(r"\bsolvetrailandroid/([0-9]{1,10})\b", agent)
    if client and int(client[1]) >= 4:
        return {"download_device": "webview", "app_build": client[1]}
    if "micromessenger" in agent:
        device = "wechat"
    elif any(name in agent for name in ("iphone", "ipad", "ipod")):
        device = "ios"
    elif request.headers.get("X-Requested-With") == "xyz.xingchen7749.solvetrail" or (
        "android" in agent and "; wv)" in agent
    ):
        # Older clients use the system WebView UA without an app-specific token.
        device = "webview"
    elif "android" in agent:
        device = "android"
    else:
        device = "desktop"
    return {"download_device": device}


@never_cache
@require_safe
def download(request):
    return render(request, "training/download.html", {"download_page": True})


@lru_cache(maxsize=8)
def _qr_png(url):
    output = BytesIO()
    qrcode.make(url).save(output, format="PNG")
    return output.getvalue()


@require_safe
def qr_code(request):
    url = request.build_absolute_uri(reverse("download"))
    return HttpResponse(_qr_png(url), content_type="image/png")


@never_cache
@require_safe
def release_file(request, filename):
    control = directory()
    folder = control / "android" if control else settings.BASE_DIR / "downloads"
    apk = filename == "SolveTrail.apk"
    try:
        path = folder / filename
        if control and apk:
            data = json.loads((folder / "latest.json").read_text(encoding="utf-8"))
            digest = data.get("sha256") if isinstance(data, dict) else None
            if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                raise Http404
            path = folder / (digest + ".apk")
        stream = path.open("rb")
    except (OSError, ValueError):
        raise Http404("安装包尚未发布。") from None
    return FileResponse(
        stream, as_attachment=apk, filename=filename,
        content_type="application/vnd.android.package-archive" if apk else "application/json",
    )
