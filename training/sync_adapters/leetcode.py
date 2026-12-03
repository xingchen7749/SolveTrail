import re
from urllib.parse import urljoin

from ..models import Platform
from .common import (
    SyncError, contest_event, dated_pages, nested, positive_id, rating_event, rating_summary, response_rows, submission,
)
from .transport import LEETCODE, LEETCODE_GLOBAL

LEETCODE_PAGE_SIZE = 40
LEETCODE_VERDICTS = {
    "Accepted": "AC", "Wrong Answer": "WA", "Time Limit Exceeded": "TLE",
    "Memory Limit Exceeded": "MLE", "Runtime Error": "RE", "Compile Error": "CE",
    "Output Limit Exceeded": "RE", "通过": "AC", "解答错误": "WA",
    "超出时间限制": "TLE", "超出内存限制": "MLE", "内存超限": "MLE",
    "运行时错误": "RE", "编译错误": "CE",
}

LEETCODE_SUBMISSIONS = """
query submissionList($offset: Int!, $limit: Int!, $lastKey: String, $questionSlug: String) {
  submissionList(offset: $offset, limit: $limit, lastKey: $lastKey, questionSlug: $questionSlug) {
    hasNext
    submissions { id title statusDisplay timestamp url }
  }
}
"""


def leetcode_pages(request, handle, session, checkpoint, cutoff):
    def graphql(query, variables=None):
        data = request(f"{LEETCODE}/graphql", headers={
            "x-csrftoken": session.value("csrftoken"), "Origin": LEETCODE, "Referer": f"{LEETCODE}/",
        }, data={"query": query, "variables": variables or {}})
        if nested(data, "errors"):
            raise SyncError("力扣拒绝查询，请更新登录会话或稍后重试。")
        return nested(data, "data")

    status = nested(graphql("query { userStatus { username isSignedIn } }"), "userStatus")
    if nested(status, "isSignedIn") is False:
        raise SyncError("力扣登录会话已过期，请重新配置。")
    username = nested(status, "username")
    if nested(status, "isSignedIn") is not True or not isinstance(username, str) or not username:
        raise SyncError("力扣登录状态格式有变化。")
    if username.casefold() != handle.casefold():
        raise SyncError("力扣登录用户名与绑定账号不一致。")

    def read(page):
        offset = (page - 1) * LEETCODE_PAGE_SIZE
        data = graphql(LEETCODE_SUBMISSIONS, {
            "offset": offset, "limit": LEETCODE_PAGE_SIZE, "lastKey": None, "questionSlug": None,
        })
        listing = nested(data, "submissionList")
        rows = response_rows(nested(listing, "submissions"))
        if rows and not any(isinstance(row, dict) and "statusDisplay" in row for row in rows):
            raise SyncError("力扣提交记录格式有变化。")
        more = nested(listing, "hasNext")
        if type(more) is not bool:
            raise SyncError("力扣分页状态格式有变化。")
        return rows, more

    def parse(row):
        raw_url = urljoin(LEETCODE, row["url"])
        return submission(
            Platform.LEETCODE_CN, handle, "", positive_id(row["id"]),
            LEETCODE_VERDICTS[row["statusDisplay"]], row["timestamp"], title=row.get("title"), url=raw_url,
        )

    yield from dated_pages(read, parse, checkpoint, cutoff)


def ranking_history(request, platform, handle):
    china = platform == Platform.LEETCODE_CN
    host = LEETCODE if china else LEETCODE_GLOBAL
    argument = "userSlug" if china else "username"
    query = f"""query($u:String!) {{
      userContestRanking({argument}:$u) {{ attendedContestsCount }}
      userContestRankingHistory({argument}:$u) {{ attended rating ranking contest {{ title startTime }} }}
    }}"""
    data = request(host + ("/graphql/noj-go/" if china else "/graphql/"),
                   data={"query": query, "variables": {"u": handle}})
    if nested(data, "errors"):
        raise SyncError("力扣比赛资料暂不可用。")
    result = nested(data, "data")
    if isinstance(result, dict) and "userContestRankingHistory" in result:
        history = result["userContestRankingHistory"]
        if isinstance(history, list):
            return history
        if history is None and "userContestRanking" in result:
            ranking = result["userContestRanking"]
            if ranking is None or nested(ranking, "attendedContestsCount") == 0:
                return []
    raise SyncError("力扣比赛历史数据不完整。")


def weekly_contest_slug(title):
    match = re.fullmatch(r"(Biweekly|Weekly) Contest (\d+)", title.strip(), re.I)
    if match:
        return f"{match[1].lower()}-contest-{match[2]}"
    match = re.fullmatch(r"第\s*(\d+)\s*场\s*(双周赛|周赛)", title.strip())
    if match:
        return ("biweekly" if match[2] == "双周赛" else "weekly") + "-contest-" + match[1]
    return ""


def leetcode_rating(request, platform, handle):
    rows = ranking_history(request, platform, handle)
    rated, other = [], []
    for row in rows:
        if row["attended"] is True:
            contest = row["contest"]
            key = weekly_contest_slug(contest["title"])
            if row["rating"] is None:
                other.append({**contest_event(contest["startTime"], contest["title"], key), "status": "暂无评分"})
            else:
                rated.append(rating_event(contest["startTime"], contest["title"], row["rating"], key))
    return {**rating_summary(rated), "other": other}
