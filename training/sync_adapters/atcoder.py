import re
from urllib.parse import quote, urlencode

from ..models import Platform
from ..platforms import InputError
from .common import (
    SyncError, contest_event, parse_page, positive_id, rating_event, rating_summary, response_rows, submission,
)
from .transport import ATCODER

ATCODER_PAGE_SIZE = 500


def atcoder_pages(request, handle, checkpoint, cutoff):
    cursor = checkpoint.get("second", cutoff or 0)
    previous_ids = set(checkpoint.get("ids", ()))
    replaying = bool(previous_ids)

    def parse(row):
        if str(row.get("user_id", handle)).casefold() != handle.casefold():
            raise SyncError("AtCoder 返回的账号与绑定用户名不一致。")
        problem = row["problem_id"]
        contest = row["contest_id"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", contest):
            raise ValueError("invalid contest")
        return submission(
            Platform.ATCODER, handle, problem, positive_id(row["id"]), row["result"], row["epoch_second"],
            url=f"https://atcoder.jp/contests/{contest}/tasks/{problem}",
        )

    while True:
        query = urlencode({"user": handle, "from_second": cursor})
        rows = response_rows(request(f"{ATCODER}/atcoder/atcoder-api/v3/user/submissions?{query}"))
        try:
            ids = {positive_id(row["id"]) for row in rows}
            times = [row["epoch_second"] for row in rows]
            if any(type(value) is not int or value < cursor for value in times):
                raise ValueError
        except (InputError, KeyError, TypeError, ValueError):
            raise SyncError("AtCoder 提交分页格式有变化。") from None
        done = len(rows) < ATCODER_PAGE_SIZE
        latest = max(times, default=cursor)
        state = {"second": latest, "ids": [positive_id(row["id"]) for row in rows
                                            if row["epoch_second"] == latest]}
        yield parse_page(
            [row for row in rows if positive_id(row["id"]) not in previous_ids], parse, state, done,
            replayed=[row for row in rows if positive_id(row["id"]) in previous_ids] if replaying else (),
        )
        if done:
            return
        if latest <= cursor:
            raise SyncError("AtCoder 同秒提交达到接口上限，当前历史未拉取完毕。")
        cursor = latest
        previous_ids = ids
        replaying = False


def atcoder_rating(request, handle):
    base = f"https://atcoder.jp/users/{quote(handle, safe='')}"
    rows = response_rows(request(f"{base}/history/json"))
    if not rows:
        profile = request(base, text=True)
        if "user-page" not in profile and f"/users/{quote(handle, safe='')}/history" not in profile:
            raise SyncError("未能确认 AtCoder 个人主页。")
    rated, other = [], []
    for row in rows:
        key = row.get("ContestScreenName", "").removesuffix(".contest.atcoder.jp")
        if row["IsRated"] is True:
            rated.append(rating_event(row["EndTime"], row["ContestName"], row["NewRating"], key, row.get("OldRating")))
        elif row["IsRated"] is False and row.get("EndTime") and row.get("ContestName"):
            other.append({**contest_event(row["EndTime"], row["ContestName"], key), "status": "未计分"})
    return {**rating_summary(rated), "other": other}
