from html.parser import HTMLParser
import re
from urllib.parse import urlsplit, urljoin

from training.contests.catalog_sources import (
    ATCODER_RESOURCES, CF_API, LARGE_RESPONSE, LENTILLE, CatalogRow, atcoder_contests, atcoder_problems,
    atcoder_row, cf_problems, cf_row, difficulty, pages,
)
from training.models import Platform
from training.platforms import InputError
from training.sync_adapters.common import SyncError, nested, response_rows
from training.sync_adapters.transport import LEETCODE, LEETCODE_GLOBAL, LUOGU, NOWCODER, QOJ

CONTEST_HOSTS = {
    Platform.CODEFORCES: "https://codeforces.com",
    Platform.ATCODER: "https://atcoder.jp",
    Platform.LUOGU: LUOGU,
    Platform.NOWCODER: NOWCODER,
    Platform.LEETCODE_CN: LEETCODE,
    Platform.LEETCODE: LEETCODE_GLOBAL,
    Platform.QOJ: QOJ,
}


def contest_url(platform, key):
    path = {Platform.ATCODER: "contests", Platform.NOWCODER: "acm/contest"}.get(platform, "contest")
    return f"{CONTEST_HOSTS[platform]}/{path}/{key}"


def contest_key(platform, value):
    if re.fullmatch(r"[A-Za-z0-9_-]{1,120}", value):
        key = value
    else:
        key = urlsplit(value).path.rstrip("/").rsplit("/", 1)[-1]
        urls = {contest_url(platform, key)}
        if platform == Platform.NOWCODER:
            urls.add(f"{NOWCODER}/contest/{key}")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", key) or value.rstrip("/") not in urls:
            raise InputError("请输入该平台的比赛编号或比赛链接。")
    if platform in {Platform.CODEFORCES, Platform.NOWCODER, Platform.LUOGU, Platform.QOJ} and not key.isdecimal():
        raise InputError("请输入数字比赛编号。")
    return key


class Links(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.current = None
        self.title = ""
        self.in_title = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href"):
            self.current = (attrs["href"], attrs.get("title") or attrs.get("data-original-title"), [])
        if tag == "title":
            self.in_title = True

    def handle_data(self, data):
        if self.current:
            self.current[2].append(data)
        if self.in_title:
            self.title += data

    def handle_endtag(self, tag):
        if tag == "a" and self.current:
            href, title, chunks = self.current
            self.links.append((href, title, " ".join("".join(chunks).split())))
            self.current = None
        if tag == "title":
            self.in_title = False


def cf_index(request):
    data = request(f"{CF_API}/contest.list?gym=false")
    return response_rows(nested(data, "result"))


def problem_order(row):
    return tuple((0, int(part)) if part.isdecimal() else (1, part.casefold())
                 for part in re.split(r"([0-9]+)", row.label))


def luogu_payload(data):
    if not isinstance(data, dict) or data.get("status", 200) != 200 or data.get("template") == "error":
        raise SyncError("洛谷页面不可读取。")
    return data.get("data", data.get("currentData", data))


def qoj_index(request):
    found = {}
    seen = set()
    queue = [("21", 0), ("205", 0), ("212", 0)]
    while queue:
        key, depth = queue.pop(0)
        if key in seen:
            continue
        if len(seen) >= 150:
            raise SyncError("QOJ 分类目录超过读取上限。")
        seen.add(key)
        parser = Links(request(f"{QOJ}/category/{key}", text=True))
        valid = False
        for link, _, text in parser.links:
            if match := re.fullmatch(r"(?:https://qoj\.ac)?/contest/(\d+)/?", link):
                valid = True
                if text and not any(word in text.casefold() for word in ("warmup", "warm-up", "热身")):
                    found[match[1]] = text
            elif depth == 0 and (match := re.fullmatch(r"(?:https://qoj\.ac)?/category/(\d+)/?", link)):
                if match[1] not in seen:
                    queue.append((match[1], 1))
        if not valid and "just a moment" in parser.title.casefold():
            raise SyncError("QOJ 返回访问验证页面。")
    return list(found.items())


def contest_index(platform, request):
    if platform == Platform.CODEFORCES:
        return [(str(r["id"]), r["name"]) for r in cf_index(request) if r.get("phase") == "FINISHED"]
    if platform == Platform.ATCODER:
        return [(r["id"], r["title"]) for r in atcoder_contests(request)]
    if platform == Platform.NOWCODER:
        def read(page):
            data = nested(request(f"https://www.nowcoder.com/problem/tracker/list?contestType=0&page={page}&pageSize=100&limit=100",
                                  headers={"Referer": "https://www.nowcoder.com/problem/tracker"},
                                  max_bytes=LARGE_RESPONSE), "data")
            rows = next((data[name] for name in ("papers", "list", "records", "result")
                         if isinstance(nested(data, name), list)), None)
            total = nested(data, "totalCount")
            rows = response_rows(rows)
            return rows, page * 100 < total if type(total) is int else len(rows) == 100
        return [(str(r.get("id") or r["contestId"]), r.get("contestName") or r.get("name") or r["title"])
                for r in pages(read)]
    if platform == Platform.LUOGU:
        def read(page):
            data = luogu_payload(request(f"{LUOGU}/contest/list?page={page}", headers=LENTILLE))
            listing = data.get("contests")
            rows = response_rows(nested(listing, "result"))
            total = nested(listing, "count")
            per_page = nested(listing, "perPage")
            return rows, page * per_page < total if type(total) is int and type(per_page) is int else False
        return [(str(r["id"]), r["name"]) for r in pages(read)]
    if platform in {Platform.LEETCODE_CN, Platform.LEETCODE}:
        data = request(f"{CONTEST_HOSTS[platform]}/contest/api/list/", max_bytes=LARGE_RESPONSE)
        return [(r["title_slug"], r["title"]) for r in response_rows(nested(data, "contests"))]
    return qoj_index(request)


def qoj_contest(key, request):
    parser = Links(request(f"{QOJ}/contest/{key}", text=True))
    if "just a moment" in parser.title.casefold():
        raise SyncError("QOJ 返回访问验证页面。")
    rows = {}
    for href, title, text in parser.links:
        match = re.fullmatch(rf"(?:https://qoj\.ac)?/(?:contest/{key}/)?problem/(\d+)/?", href)
        if not match:
            continue
        label = re.match(r"([A-Z][0-9]?)\b", text)
        cleaned = re.sub(r"^[A-Z][0-9]?\s*[.：:]\s*", "", title or text)
        existing = rows.get(match[1])
        if existing is None or len(existing.title) < len(cleaned):
            rows[match[1]] = CatalogRow(match[1], cleaned, urljoin(QOJ, href),
                                        label=label[1] if label else existing.label if existing else chr(65 + len(rows)))
    return parser.title.strip().removesuffix(" - QOJ.ac") or key, list(rows.values())


def luogu_roster(data, key, expected_count=None):
    meta = data.get("contest") or {}
    if str(meta.get("id", key)) != key:
        raise SyncError("洛谷比赛编号不匹配。")
    problems = response_rows(data.get("contestProblems", data.get("problems")))
    rows = []
    for i, item in enumerate(problems, 1):
        row = item.get("problem") or item
        if not row.get("pid"):
            continue
        rows.append(CatalogRow(row["pid"], row.get("title") or row.get("name") or row["pid"],
                               label=str(item.get("no") or i), difficulty=difficulty(row.get("difficulty")),
                               scale="洛谷"))
    counts = [len(problems), *[n for n in (expected_count, meta.get("problemCount")) if type(n) is int]]
    return meta.get("name") or key, rows, bool(rows) and len(rows) >= max(counts)


def contest_questions(platform, key, request):
    if platform == Platform.CODEFORCES:
        title = next((r["name"] for r in cf_index(request) if str(r["id"]) == key), key)
        rows = (cf_row(r) for r in cf_problems(request) if str(r.get("contestId")) == key)
        return title, sorted(rows, key=problem_order)
    if platform == Platform.ATCODER:
        title = next((r["title"] for r in atcoder_contests(request) if r["id"] == key), key)
        tasks = {r["id"]: r for r in atcoder_problems(request)}
        pairs = response_rows(request(f"{ATCODER_RESOURCES}/contest-problem.json"))
        rows = (atcoder_row(tasks[r["problem_id"]], key, r.get("problem_index", ""))
                for r in pairs if r["contest_id"] == key and r["problem_id"] in tasks)
        return title, sorted(rows, key=problem_order)
    if platform == Platform.NOWCODER:
        meta = nested(request(f"{NOWCODER}/acm/contest/contest-info?id={key}"), "data") or {}
        def read(page):
            data = nested(request(f"{NOWCODER}/acm/contest/problem-list?id={key}&page={page}"), "data")
            rows = response_rows(nested(data, "data"))
            total = nested(data, "basicInfo", "pageCount")
            return rows, type(total) is int and page < total
        rows = []
        for row in pages(read):
            label = str(row.get("index") or row.get("problemIndex") or chr(65 + len(rows)))
            # Use the same contest-label identity as personal contest records. Verified aliases resolve later.
            rows.append(CatalogRow(f"{key}:{label}", row.get("title") or label,
                                   f"{NOWCODER}/acm/contest/{key}/{label}", label=label,
                                   native_key=str(row.get("problemId") or "")))
        return meta.get("name") or key, rows
    if platform == Platform.LUOGU:
        data = luogu_payload(request(f"{LUOGU}/contest/{key}", headers=LENTILLE))
        title, rows, complete = luogu_roster(data, key)
        if not complete:
            raise SyncError("洛谷比赛题单待补全。")
        return title, rows
    if platform in {Platform.LEETCODE_CN, Platform.LEETCODE}:
        data = request(f"{CONTEST_HOSTS[platform]}/contest/api/info/{key}/")
        meta = data.get("contest") or {}
        if meta.get("title_slug", key) != key or meta.get("is_virtual") or meta.get("is_private"):
            raise SyncError("力扣比赛标识与公开正式比赛不匹配。")
        levels = {1: "简单", 2: "中等", 3: "困难"}
        return meta.get("title") or key, [
            CatalogRow(r["title_slug"], r["title"], label=f"Q{i}", difficulty=levels.get(r.get("difficulty"), ""),
                       scale=Platform(platform).label)
            for i, r in enumerate(response_rows(nested(data, "questions")), 1)
        ]
    return qoj_contest(key, request)
