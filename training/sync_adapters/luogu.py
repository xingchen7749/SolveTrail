import json
import re
from urllib.parse import unquote, urlencode

from training.credentials import numeric_uid
from training.models import Platform
from training.platforms import InputError
from training.services.archive import build_entry
from .common import (
    SyncError, dated_pages, nested, parse_page, positive_id, rating_event, rating_summary, response_rows,
    submission,
)
from .transport import LUOGU

LUOGU_VERDICTS = {2: "CE", 3: "RE", 4: "MLE", 5: "TLE", 6: "WA", 7: "RE", 11: "RE",
                  12: "AC", 13: "WA", 14: "PARTIAL"}


def luogu_user_data(request, uid, suffix=""):
    page = "公开过题页" if suffix else "资料页"
    raw = request(f"{LUOGU}/user/{uid}{suffix}", text=True, headers={
        "Accept": "application/json", "x-lentille-request": "content-only", "Referer": f"{LUOGU}/",
    })
    try:
        try:
            response = json.loads(raw)
        except ValueError:
            match = re.search(r'decodeURIComponent\(("(?:[^"\\]|\\.)*")\)', raw)
            if match is None:
                raise ValueError from None
            response = json.loads(unquote(json.loads(match[1])))
        status = nested(response, "status") or nested(response, "code")
        if status == 429 or isinstance(status, int) and 500 <= status < 600:
            raise SyncError(f"洛谷{page}暂时不可用，请稍后重试。", retryable=True)
        if status not in (None, 200):
            raise SyncError(f"洛谷{page}暂时不可访问，请检查 UID 或稍后重试。")
        data = nested(response, "data") or nested(response, "currentData") or response
        if positive_id(nested(data, "user", "uid")) != uid:
            raise SyncError(f"洛谷{page}的 UID 与绑定账号不一致。")
        return data
    except (InputError, ValueError, TypeError):
        raise SyncError(f"无法核验洛谷{page}，请检查 UID 或稍后重试。") from None


def luogu_rating(request, handle):
    data = luogu_user_data(request, numeric_uid(handle))
    return rating_summary(rating_event(r["time"], r["contest"]["name"], r["rating"], r["contest"].get("id"))
                          for r in response_rows(data["elo"]) if r["rating"] >= 0)


def luogu_public_pages(request, handle):
    rows = response_rows(luogu_user_data(request, numeric_uid(handle), "/practice").get("passed"))

    def parse(row):
        key = row if isinstance(row, str) else row.get("pid") or row.get("problemId") or row.get("id")
        title = "" if isinstance(row, str) else row.get("title") or row.get("name") or ""
        return build_entry(
            platform=Platform.LUOGU, handle=handle, key=str(key), verdict="AC",
            title=title if isinstance(title, str) else "",
        ), None

    result = parse_page(rows, parse, {}, True)
    if rows and not result.items:
        raise SyncError("洛谷公开过题列表格式有变化。")
    yield result


def luogu_pages(request, handle, session, checkpoint, cutoff):
    uid = numeric_uid(handle)
    if numeric_uid(session.value("_uid")) != uid:
        raise SyncError("洛谷 Cookie 的 UID 与绑定账号不一致。")

    def read(page):
        query = urlencode({"user": uid, "page": page})
        data = request(f"{LUOGU}/record/list?{query}", headers={"x-lentille-request": "content-only"})
        listing = nested(data, "data", "records") or nested(data, "currentData", "records")
        code = nested(data, "code")
        if code is None:
            code = nested(data, "status")
        if code in (401, 403):
            raise SyncError("洛谷拒绝访问，请更新登录会话或稍后重试。")
        if code == 429 or isinstance(code, int) and 500 <= code < 600:
            raise SyncError("洛谷暂时无法读取提交，请稍后重试。", retryable=True)
        if code not in (0, 200):
            raise SyncError("洛谷提交列表格式有变化。")
        rows = response_rows(nested(listing, "result"))
        return rows, bool(rows)

    def parse(row):
        user = nested(row, "user", "uid")
        if user is not None and positive_id(user) != uid:
            raise SyncError("洛谷返回的提交账号与绑定 UID 不一致。")
        problem = row["problem"]
        return submission(
            Platform.LUOGU, handle, problem["pid"], positive_id(row["id"]),
            LUOGU_VERDICTS[row["status"]], row["submitTime"], title=problem.get("title") or problem.get("name"),
        )

    yield from dated_pages(read, parse, checkpoint, cutoff)
