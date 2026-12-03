import json
import re
import time
from http.client import HTTPException
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ..models import Platform
from .common import SyncError

ATCODER = "https://kenkoooo.com"
LUOGU = "https://www.luogu.com.cn"
LEETCODE = "https://leetcode.cn"
LEETCODE_GLOBAL = "https://leetcode.com"
NOWCODER = "https://ac.nowcoder.com"
NOWCODER_COMMUNITY = "https://gw-c.nowcoder.com"
QOJ = "https://qoj.ac"
DAIMAYUAN = "https://bs.daimayuan.top"
DASHOJ = "https://dashoj.com"
JISUANKE = "https://www.jisuanke.com"
PTA = "https://pintia.cn"
PTA_PASSPORT = "https://passport.pintia.cn"
VJUDGE = "https://vjudge.net"

SITES = {
    Platform.CODEFORCES: (2.1, {"https://codeforces.com"}),
    Platform.ATCODER: (2.5, {ATCODER, "https://atcoder.jp"}),
    Platform.LUOGU: (4, {LUOGU}),
    Platform.LEETCODE_CN: (1.5, {LEETCODE}),
    Platform.NOWCODER: (2, {NOWCODER, NOWCODER_COMMUNITY, "https://www.nowcoder.com"}),
    Platform.LEETCODE: (2, {LEETCODE_GLOBAL}),
    Platform.QOJ: (2, {QOJ}),
    Platform.DAIMAYUAN: (2, {DAIMAYUAN}),
    Platform.DASHOJ: (2, {DASHOJ}),
    Platform.JISUANKE: (2, {JISUANKE}),
    Platform.PTA: (2, {PTA, PTA_PASSPORT}),
    Platform.VJUDGE: (2, {VJUDGE}),
}
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class QojContestLoginRequired(SyncError):
    def __init__(self):
        super().__init__("QOJ 要求登录后访问比赛题目，请检查账号会话及比赛权限。")


class LuoguRosterRestricted(SyncError):
    def __init__(self):
        super().__init__("洛谷比赛题单需要登录或比赛权限。")


class PtaLoginRequired(SyncError):
    def __init__(self):
        super().__init__("PTA 拒绝匿名读取（HTTP 403），请保存本账号的 PTASession 后继续同步。")


def qoj_contest_login_redirect(parts, location):
    if (not location or f"{parts.scheme}://{parts.netloc}" != QOJ or
            not re.fullmatch(r"/contest/[0-9]+/?", parts.path)):
        return False
    try:
        target = urlsplit(urljoin(parts.geturl(), location))
    except ValueError:
        return False
    return (f"{target.scheme}://{target.netloc}" == QOJ and target.path in {"/login", "/login/"})


class WebSyncClient:
    def __init__(self):
        self.next_request = {}
        self.opener = build_opener(NoRedirect())
        self.luogu_cookies = CookieJar()

    def open_luogu_calendar(self, req, before_request, interval, rate_key):
        for attempt in range(3):
            self.luogu_cookies.add_cookie_header(req)
            try:
                response = self.opener.open(req, timeout=15)
            except HTTPError as error:
                location = error.headers.get("Location", "")
                issued = any(header.startswith("C3VK=") for header in error.headers.get_all("Set-Cookie", []))
                if (attempt == 2 or error.code not in {301, 302, 303} or not issued or not location or
                        urljoin(req.full_url, location) != req.full_url):
                    raise
                with error:
                    self.luogu_cookies.extract_cookies(error, req)
                probe = Request(req.full_url)
                self.luogu_cookies.add_cookie_header(probe)
                if not any(part.startswith("C3VK=") for part in probe.get_header("Cookie", "").split("; ")):
                    raise SyncError("洛谷公开赛程会话暂不可用。")
                req.remove_header("Cookie")
                time.sleep(max(0, self.next_request[rate_key] - time.monotonic()))
                before_request()
                self.next_request[rate_key] = time.monotonic() + interval
            else:
                self.luogu_cookies.extract_cookies(response, req)
                return response

    def request(self, platform, url, *, before_request, session=None, headers=None, data=None, text=False,
                limits=None, max_bytes=MAX_RESPONSE_BYTES, anonymous_luogu=False):
        parts = urlsplit(url)
        interval, allowed = limits if limits is not None else SITES[platform]
        if f"{parts.scheme}://{parts.netloc}" not in allowed:
            raise SyncError("同步地址不受支持。")
        rate_key = parts.netloc if limits is not None else platform
        time.sleep(max(0, self.next_request.get(rate_key, 0) - time.monotonic()))
        before_request()
        if session:
            session.check_current()
        self.next_request[rate_key] = time.monotonic() + interval
        request_headers = {"Accept": "text/html" if text else "application/json",
                           "User-Agent": "SolveTrail/1.0", **(headers or {})}
        if session:
            request_headers["Cookie"] = session.cookie
        body = json.dumps(data).encode() if data is not None else None
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        req = Request(url, data=body, headers=request_headers)
        try:
            if (anonymous_luogu and session is None and platform == Platform.LUOGU and
                    re.fullmatch(r"/contest/(?:list\?_contentOnly=1&page=[1-9][0-9]*|[0-9]+)", url[len(LUOGU):])
                    and url.startswith(LUOGU)):
                response = self.open_luogu_calendar(req, before_request, interval, rate_key)
            else:
                response = self.opener.open(req, timeout=15)
            with response as stream:
                payload = stream.read(max_bytes + 1)
        except HTTPError as error:
            status = error.code
            location = (error.headers or {}).get("Location", "")
            error.close()
            if (platform == Platform.QOJ and status in {301, 302, 303, 307, 308} and
                    qoj_contest_login_redirect(parts, location)):
                raise QojContestLoginRequired() from None
            if (platform == Platform.LUOGU and not session and anonymous_luogu and
                    re.fullmatch(r"/contest/[0-9]+", parts.path) and status in {401, 403}):
                raise LuoguRosterRestricted() from None
            if status == 429:
                raise SyncError("请求过于频繁，请稍后重试。", retryable=True) from None
            if platform == Platform.PTA and not session and status == 403 and re.fullmatch(
                    r"/api/problem-sets/[0-9]+/users/[0-9]+/submissions", parts.path):
                raise PtaLoginRequired() from None
            if 500 <= status < 600:
                raise SyncError(f"平台服务暂时不可用（HTTP {status}）。", retryable=True) from None
            if session and (300 <= status < 400 or status in {401, 403}):
                raise SyncError("平台拒绝访问，请更新登录会话或稍后重试。") from None
            raise SyncError(f"平台请求失败（HTTP {status}）。") from None
        except (TimeoutError, URLError, OSError, HTTPException):
            raise SyncError("连接平台失败或超时，请稍后重试。", retryable=True) from None
        if len(payload) > max_bytes:
            raise SyncError("平台响应过大。")
        try:
            return payload.decode("utf-8-sig") if text else json.loads(payload)
        except (ValueError, UnicodeError):
            if session and payload.lstrip().startswith(b"<"):
                raise SyncError("平台返回网页，请更新登录会话或稍后重试。") from None
            raise SyncError("平台响应格式有变化。") from None
