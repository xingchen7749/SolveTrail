import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit

from ..models import Platform
from ..platforms import InputError
from .common import (
    Page, SyncError, dated_pages, nested, numbered_pages, positive_id, rating_event, rating_summary, response_rows,
    submission,
)
from .transport import NOWCODER, NOWCODER_COMMUNITY

NOWCODER_PAGE_SIZE = 20
NOWCODER_VERDICTS = {
    "答案正确": "AC", "答案错误": "WA", "格式错误": "PE", "运行超时": "TLE",
    "编译错误": "CE", "运行错误": "RE", "段错误": "RE", "内存超限": "MLE", "输出超限": "RE",
    "部分正确": "PARTIAL",
}


class PracticeTable(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = None
        self.cell = None
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        elif tag == "td" and self.row is not None:
            self.cell = ([], [])
        elif tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)
                if self.cell is not None:
                    self.cell[1].append(href)

    def handle_data(self, data):
        if self.cell is not None:
            self.cell[0].append(data)

    def handle_endtag(self, tag):
        if tag == "td" and self.cell is not None and self.row is not None:
            chunks, links = self.cell
            self.row.append((" ".join("".join(chunks).split()), links))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if len(self.row) >= 9:
                self.rows.append(self.row)
            self.row = None
            self.cell = None


def nowcoder_practice_pages(request, handle, uid, checkpoint, cutoff):
    def read(page):
        query = urlencode({
            "page": page, "pageSize": NOWCODER_PAGE_SIZE, "search": "", "statusTypeFilter": -1,
            "languageCategoryFilter": -1, "orderType": "DESC",
        })
        html = request(f"{NOWCODER}/acm/contest/profile/{uid}/practice-coding?{query}",
                       headers={"Referer": f"{NOWCODER}/acm/home/{uid}"}, text=True)
        table = PracticeTable()
        table.feed(html)
        if not table.rows and not re.search(r"运行\s*ID|提交时间|暂无[^<>]{0,12}(?:记录|数据)|没有[^<>]{0,12}记录", html):
            raise SyncError("牛客 ACM 练习页格式有变化。")
        next_page = any(str(page + 1) in parse_qs(urlsplit(link).query).get("page", ())
                        for link in table.links)
        return table.rows, next_page or len(table.rows) >= NOWCODER_PAGE_SIZE

    def parse(row):
        external_id = row[0][0]
        for link in row[0][1]:
            values = parse_qs(urlsplit(link).query).get("submissionId")
            if values:
                external_id = values[0]
                break
        problem_id = next(
            (match[1] for link in row[1][1] if
             (match := re.fullmatch(r"/acm/problem/(\d+)/?", urlsplit(link).path))), "",
        )
        return submission(
            Platform.NOWCODER, handle, positive_id(problem_id), positive_id(external_id),
            NOWCODER_VERDICTS[row[2][0]], row[8][0], title=row[1][0],
        )

    yield from dated_pages(read, parse, checkpoint, cutoff, key=lambda row: row[0][0])


def nowcoder_community_pages(request, handle, uid, checkpoint, cutoff):
    def read(page):
        data = nowcoder_data(
            request, f"{NOWCODER_COMMUNITY}/api/sparta/user/question-training/submission-history",
            headers={"Origin": "https://www.nowcoder.com"},
            data={"userId": int(uid), "pageNo": page, "pageSize": NOWCODER_PAGE_SIZE},
        )
        rows = response_rows(nested(data, "records"))
        return rows, len(rows) >= NOWCODER_PAGE_SIZE

    def parse(row):
        problem = row["problem"]
        raw = row["submission"]
        uuid = problem["questionUuid"]
        if not re.fullmatch(r"[a-fA-F0-9]{32}", uuid):
            raise ValueError("invalid problem UUID")
        return submission(
            Platform.NOWCODER, handle, uuid, f'community:{positive_id(raw["id"])}',
            NOWCODER_VERDICTS[row["status"]["desc"]], raw["createdDate"], title=problem.get("title"),
        )

    yield from dated_pages(read, parse, checkpoint, cutoff, key=lambda row: str(row["submission"]["id"]))


def nowcoder_data(request, url, **kwargs):
    response = request(url, **kwargs)
    data = nested(response, "data")
    if nested(response, "code") != 0 or not isinstance(data, dict):
        raise SyncError("牛客记录接口返回异常。")
    return data


def nowcoder_page_count(data, metadata):
    count = nested(data, metadata, "pageCount")
    if type(count) is not int or count < 0:
        raise SyncError("牛客分页状态格式有变化。")
    return count


def nowcoder_contest_pages(request, handle, uid, checkpoint, cutoff):
    def history(page):
        query = urlencode({
            "uid": uid, "page": page, "pageSize": 10, "onlyJoinedFilter": "true",
            "onlyRatingFilter": "false", "contestEndFilter": "false",
        })
        data = nowcoder_data(request, f"{NOWCODER}/acm-heavy/acm/contest/profile/contest-joined-history?{query}")
        return response_rows(nested(data, "dataList")), page < nowcoder_page_count(data, "pageInfo")

    def submissions(contest, page):
        query = urlencode({
            "id": contest, "page": page, "pageSize": NOWCODER_PAGE_SIZE, "searchUserName": uid,
            "orderBy": "submitTime", "orderType": "DESC",
        })
        data = nowcoder_data(request, f"{NOWCODER}/acm-heavy/acm/contest/status-list?{query}")
        return response_rows(nested(data, "data")), page < nowcoder_page_count(data, "basicInfo")

    def parse(contest, row):
        if positive_id(row["userId"]) != uid:
            raise ValueError("different user")
        index = row.get("index")
        alias = f"{contest}:{index.lower()}" if isinstance(index, str) and re.fullmatch(r"[a-zA-Z]\d*", index) else None
        return submission(
            Platform.NOWCODER, handle, positive_id(row["problemId"]), positive_id(row["submissionId"]),
            NOWCODER_VERDICTS[row["statusMessage"]], row["submitTime"], title=row.get("problemName"), alias=alias,
        )

    state = dict(checkpoint)
    remaining = list(state.get("remaining", ()))
    seen = set(state.get("seen", ()))
    history_position = state.get("history", {})
    history_done = state.get("history_done", False)
    submission_position = state.get("submissions", {})
    history_pages = numbered_pages(history, history_position, key=lambda row: str(row["contestId"]))

    while True:
        while remaining:
            contest = remaining[0]
            try:
                for page in dated_pages(
                    lambda number: submissions(contest, number), lambda row: parse(contest, row),
                    submission_position, cutoff, key=lambda row: str(row["submissionId"]),
                ):
                    submission_position = {} if page.done else page.checkpoint
                    if page.done:
                        seen.add(remaining.pop(0))
                    page.checkpoint = {"history": history_position, "history_done": history_done,
                                       "remaining": list(remaining), "seen": sorted(seen),
                                       "submissions": submission_position}
                    page.done = False
                    yield page
            except SyncError as error:
                raise SyncError(f"比赛 {contest}：{error}", retryable=error.retryable) from None
        if history_done:
            yield Page([], 0, {}, True)
            return
        contests, history_position, history_done, _ = next(history_pages)
        try:
            remaining = list(dict.fromkeys(
                positive_id(row["contestId"]) for row in contests
                if positive_id(row["contestId"]) not in seen
            ))
        except (InputError, KeyError, TypeError, ValueError):
            raise SyncError("牛客参赛记录格式有变化。") from None
        yield Page([], 0, {"history": history_position, "history_done": history_done,
                          "remaining": remaining, "seen": sorted(seen), "submissions": {}}, False)


def nowcoder_rating(request, handle):
    uid = positive_id(handle)
    response = request(f"{NOWCODER}/acm/contest/rating-history?uid={uid}",
                       headers={"Referer": f"{NOWCODER}/acm/contest/profile/{uid}"})
    if nested(response, "code") != 0:
        raise SyncError("牛客比赛资料暂不可用。")
    rows = response["data"]
    if isinstance(rows, dict):
        rows = next((rows[k] for k in ("list", "records", "ratingHistory", "ratingList")
                     if isinstance(rows.get(k), list)), None)
    events = {}
    for row in response_rows(rows):
        when = row.get("time") or row.get("contestTime") or row["startTime"]
        name = row.get("contestName") or row["name"]
        rating = next((row[k] for k in ("rating", "ratingValue", "newRating") if row.get(k) is not None), None)
        key = row.get("contestId")
        events[key or row.get("id") or (when, name)] = rating_event(when, name, rating, key, row.get("oldRating"))
    return rating_summary(events.values())
