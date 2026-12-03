import json
from urllib.parse import urlencode

from .common import SyncError, nested, parse_page, response_rows, submission, timestamp
from .grouped import grouped_pages
from .transport import PTA, PTA_PASSPORT, PtaLoginRequired
from ..models import Platform

VERDICTS = {"ACCEPTED": "AC", "WRONG_ANSWER": "WA", "TIME_LIMIT_EXCEEDED": "TLE",
            "MEMORY_LIMIT_EXCEEDED": "MLE", "RUNTIME_ERROR": "RE", "COMPILE_ERROR": "CE",
            "COMPILATION_ERROR": "CE", "PRESENTATION_ERROR": "PE", "OUTPUT_LIMIT_EXCEEDED": "RE",
            "PARTIALLY_ACCEPTED": "PARTIAL", "PARTIAL_ACCEPTED": "PARTIAL", "SYSTEM_ERROR": "OTHER"}


def pta_user_id(value):
    key = str(value)
    if not key.isdecimal() or not key.isascii() or len(key) > 28:
        raise SyncError("PTA 返回了无效的题集或用户标识。")
    return key


def pta_public_sets(request):
    return response_rows(nested(request(f"{PTA}/api/problem-sets/always-available"), "problemSets"))


def verify_pta_user(request, handle):
    identity = request(f"{PTA_PASSPORT}/api/u/current")
    user_id = nested(identity, "id") or nested(identity, "user", "id") or nested(identity, "userId")
    if str(user_id) != handle:
        raise SyncError("PTA 登录账号与绑定用户 ID 不一致。")


def pta_pages(request, handle, checkpoint, cutoff, *, private=False, session_request=None):
    public = pta_public_sets(request)
    if private:
        verify_pta_user(request, handle)
        query = urlencode({"filter": json.dumps({"endAtAfter": "1970-01-01T00:00:00Z"})})
        memberships = response_rows(nested(request(f"{PTA}/api/problem-sets?{query}"), "problemSets"))
        public_ids = {pta_user_id(row["id"]) for row in public}
        groups = {pta_user_id(row["id"]): row for row in memberships if str(row["id"]) not in public_ids}
    else:
        groups = {pta_user_id(row["id"]): row for row in public}

    session_verified = False

    def read(group, _data, cursor):
        nonlocal session_verified
        fetch = request
        before = cursor.get("before", "")
        seen = set()
        while True:
            query = urlencode({"limit": 200, **({"before": before} if before else {})})
            url = f"{PTA}/api/problem-sets/{group}/users/{handle}/submissions?{query}"
            try:
                data = fetch(url)
            except PtaLoginRequired:
                if session_request is None:
                    raise
                if not session_verified:
                    verify_pta_user(session_request, handle)
                    session_verified = True
                fetch = session_request
                data = fetch(url)
            rows = response_rows(nested(data, "submissions"))
            more = data.get("hasBefore", False)
            if type(more) is not bool:
                raise SyncError("PTA 提交分页格式有变化。")
            if any(row.get("userId") is not None and str(row["userId"]) != handle for row in rows):
                raise SyncError("PTA 返回了其他用户的提交。")
            last = str(rows[-1]["id"]) if rows else ""
            if more and (not last or last == before or last in seen):
                raise SyncError("PTA 提交分页未前进。")
            subjects = data.get("problemSetProblemById") or {}

            def parse(row):
                if row.get("previewSubmission"):
                    raise ValueError("preview submission")
                pid = str(row["problemSetProblemId"])
                title = nested(subjects, pid, "title")
                return submission(Platform.PTA, handle, f"{group}-{pid}", str(row["id"]),
                                  VERDICTS[row["status"]], row["submitAt"], title=title)

            page = parse_page(rows, parse, {"before": last}, not more)
            if cutoff and rows and all(row.get("submitAt") for row in rows):
                try:
                    page.done |= all(timestamp(row["submitAt"]).timestamp() < cutoff for row in rows)
                except (TypeError, ValueError, OverflowError):
                    pass
            yield page
            if page.done:
                return
            seen.add(last)
            before = last

    yield from grouped_pages(groups, checkpoint, read)
