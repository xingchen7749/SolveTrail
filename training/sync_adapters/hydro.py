import re
from urllib.parse import urlencode

from .common import SyncError, dated_pages, nested, response_rows, submission

VERDICTS = {1: "AC", 2: "WA", 3: "TLE", 4: "MLE", 5: "RE", 6: "RE", 7: "CE", 8: "OTHER", 31: "PE"}


def hydro_pages(platform, origin, request, handle, checkpoint, cutoff):
    def read(page):
        data = request(f"{origin}/record?{urlencode({'uidOrName': handle, 'page': page})}",
                       headers={"Accept": "application/json"})
        if isinstance(nested(data, "url"), str) and "/login" in data["url"]:
            raise SyncError("平台要求登录，请更新会话。")
        rows = response_rows(nested(data, "rdocs"))
        problems = nested(data, "pdict") or {}
        users = nested(data, "udict") or {}
        normalized = []
        for row in rows:
            name = nested(users, str(row.get("uid")), "uname")
            if name and name.casefold() != handle.casefold() and str(row.get("uid")) != handle:
                raise SyncError("返回的提交账号与绑定账号不一致。")
            raw_key = str(row["pid"])
            problem = nested(problems, raw_key) or {}
            normalized.append({**row, "key": str(problem.get("pid") or raw_key), "title": problem.get("title")})
        pages = nested(data, "pageCount") or nested(data, "rppcount")
        return normalized, page < pages if type(pages) is int else len(rows) >= 100

    def parse(row):
        external = row["_id"]
        stamp = int(external[:8], 16) if re.fullmatch(r"[0-9a-fA-F]{24}", external) else row["judgeAt"]
        return submission(platform, handle, row["key"], external, VERDICTS[row["status"]], stamp,
                          title=row["title"])

    yield from dated_pages(read, parse, checkpoint, cutoff, key=lambda row: row["_id"])
