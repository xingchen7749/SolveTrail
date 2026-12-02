from .common import SyncError, dated_pages, nested, parse_page, response_rows, submission
from .grouped import grouped_pages
from .transport import JISUANKE
from ..models import Platform

VERDICTS = {"AC": "AC", "WA": "WA", "PE": "PE", "TL": "TLE", "ML": "MLE", "OL": "RE",
            "RE": "RE", "CE": "CE", "CTL": "CE", 0: "WA", 1: "AC", 4: "AC", 6: "WA",
            7: "TLE", 8: "MLE", 10: "RE", 11: "CE"}
HEADERS = {"X-Requested-With": "XMLHttpRequest"}


def verify_jisuanke(request):
    identity = nested(request(f"{JISUANKE}/api/user/info", headers=HEADERS), "uuid")
    if not isinstance(identity, str) or not identity.strip() or len(identity) > 128:
        raise SyncError("计蒜客会话未登录，请重新配置。")
    return identity


def verdict(value):
    if isinstance(value, str) and value.startswith("RE_"):
        return "RE"
    return VERDICTS[value]


def entry(row, handle, key, title):
    raw = row.get("hashId") or row.get("id")
    stamp = row.get("submitTime") or row.get("time")
    return submission(Platform.JISUANKE, handle, key, str(raw) if raw else "",
                      verdict(row["status"]), stamp, title=title)


def public_id(value):
    value = str(value)
    if not value.isascii() or not value.isdecimal():
        raise SyncError("计蒜客返回了无效标识。")
    return value


def jisuanke_contests(request, handle, checkpoint):
    groups = {}
    for page in range(1, 201):
        data = request(f"{JISUANKE}/api/contests?page={page}&hasParticipated=true", headers=HEADERS)
        if isinstance(data, list):
            rows = data
        else:
            rows = response_rows(nested(data, "past", "contests") or nested(data, "contests"))
        current = {public_id(row["contestId"]): row for row in rows}
        if not current.keys() - groups.keys():
            break
        groups.update(current)
    else:
        raise SyncError("计蒜客参赛列表超过分页上限。")

    def read(group, _data, _cursor):
        result = request(f"{JISUANKE}/api/contest/submissions?contestId={group}", headers=HEADERS)
        rows = [] if nested(result, "error") == "HasNoSubmissions" else response_rows(result)
        details = {}
        if any(not row.get("problemId") for row in rows):
            raw = request(f"{JISUANKE}/api/contest/problems?contestId={group}", headers=HEADERS)
            details = {row["identifier"]: row["problemId"]
                       for row in (raw if isinstance(raw, list) else response_rows(nested(raw, "problems")))}
        def parse(row):
            number = row.get("problemId") or details.get(row.get("identifier")) or row["identifier"]
            return entry(row, handle, f"{group}-{number}", row.get("title"))
        yield parse_page(rows, parse, {}, True)

    yield from grouped_pages(groups, checkpoint, read)


def jisuanke_practice(request, handle, checkpoint, cutoff):
    groups = {}
    for status in ("passed", "attempted"):
        for page in range(1, 301):
            data = request(f"{JISUANKE}/api/problems?page={page}&status={status}", headers=HEADERS)
            rows = response_rows(nested(data, "problems"))
            groups.update((public_id(row["problemId"]), row) for row in rows)
            total = data.get("total")
            if not rows or (page * 20 >= total if type(total) is int else len(rows) < 20):
                break
        else:
            raise SyncError("计蒜客练习目录超过分页上限。")

    def read(group, data, cursor):
        def get_page(page):
            payload = request(f"{JISUANKE}/api/problem/submissions?problemId={group}&page={page}", headers=HEADERS)
            rows = response_rows(nested(payload, "submissions"))
            total = payload.get("total")
            return rows, page * 20 < total if type(total) is int else len(rows) >= 20

        def parse(row):
            return entry(row, handle, data["problemIdentifier"], data.get("title"))

        def key(row):
            return str(row.get("hashId") or row.get("id") or (row.get("time"), row.get("status")))
        yield from dated_pages(get_page, parse, cursor, cutoff, key=key)

    yield from grouped_pages(groups, checkpoint, read)
