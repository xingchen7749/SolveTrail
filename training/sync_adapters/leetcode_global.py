from django.views.decorators.debug import sensitive_variables

from ..models import Platform
from ..platforms import canonical_url
from .common import SyncError, dated_pages, nested, parse_page, response_rows, submission
from .leetcode import LEETCODE_VERDICTS
from .transport import LEETCODE_GLOBAL

CONTEST_INDEX = """query {
  allContests { title titleSlug startTime duration isVirtual }
}"""
CONTEST_ROSTER = """query($slug: String!) {
  contest(titleSlug: $slug) { title titleSlug isVirtual questions { title titleSlug } }
}"""

PAGE_SIZE = 20
VERDICTS = {label.casefold(): verdict for label, verdict in LEETCODE_VERDICTS.items()}
RECENT_AC = """
query($username: String!){
  recentAcSubmissionList(username: $username, limit: 20) { titleSlug title timestamp }
}
"""
SUBMISSIONS = """
query($offset: Int!, $limit: Int!){
  submissionList(offset: $offset, limit: $limit) {
    hasNext
    submissions { statusDisplay title titleSlug timestamp }
  }
}
"""


@sensitive_variables()
def graphql(request, query, variables, session=None):
    headers = {"Origin": LEETCODE_GLOBAL, "Referer": f"{LEETCODE_GLOBAL}/"}
    if session:
        headers["x-csrftoken"] = session.value("csrftoken")
    response = request(f"{LEETCODE_GLOBAL}/graphql/", headers=headers, data={
        "query": query, "variables": variables,
    })
    data = nested(response, "data")
    if nested(response, "errors") or not isinstance(data, dict):
        raise SyncError("LeetCode 国际站查询失败，请检查账号或登录会话。")
    return data


def submission_entry(row, handle, verdict):
    slug = row["titleSlug"]
    return submission(
        Platform.LEETCODE, handle, slug, "", verdict, row["timestamp"], title=row.get("title"),
        url=f"{canonical_url(Platform.LEETCODE, slug)}/",
    )


def leetcode_global_public_pages(request, handle):
    data = graphql(request, RECENT_AC, {"username": handle})
    rows = response_rows(data.get("recentAcSubmissionList"))[:PAGE_SIZE]
    page = parse_page(rows, lambda row: submission_entry(row, handle, "AC"), {}, True)
    if rows and not page.items:
        raise SyncError("LeetCode 国际站公开过题列表格式有变化。")
    yield page


def leetcode_global_pages(request, handle, session, checkpoint, cutoff):
    data = graphql(request, "query { userStatus { isSignedIn username userSlug } }", {}, session)
    identity = data.get("userStatus")
    if nested(identity, "isSignedIn") is not True:
        raise SyncError("LeetCode 国际站登录会话已失效，请重新配置。")
    names = (identity.get(field) for field in ("username", "userSlug"))
    if not any(isinstance(name, str) and name.casefold() == handle.casefold() for name in names):
        raise SyncError("LeetCode 国际站登录用户名与绑定账号不一致。")

    def read(page):
        data = graphql(request, SUBMISSIONS, {"offset": (page - 1) * PAGE_SIZE, "limit": PAGE_SIZE}, session)
        listing = data.get("submissionList")
        rows = response_rows(nested(listing, "submissions"))
        more = nested(listing, "hasNext")
        if type(more) is not bool:
            raise SyncError("LeetCode 国际站分页状态格式有变化。")
        return rows, more

    def parse(row):
        status = row["statusDisplay"]
        if not isinstance(status, str) or not status.strip():
            raise ValueError("missing submission status")
        return submission_entry(row, handle, VERDICTS.get(status.strip().casefold(), "OTHER"))

    def key(row):
        return f'{row["titleSlug"]}:{row["timestamp"]}:{row["statusDisplay"]}'

    for page in dated_pages(read, parse, checkpoint, cutoff, key=key):
        if page.fetched and page.skipped == page.fetched and not page.items:
            raise SyncError("LeetCode 国际站提交列表格式有变化。")
        yield page
