"""Competition rosters used by the make-up matrices."""
from collections import Counter, defaultdict
from math import exp
import re

from training.contests.calendar_sources import archive_events, event, parse_events
from training.contests.catalog_sources import (
    ATCODER_RESOURCES, CF_API, LARGE_RESPONSE, LENTILLE, CatalogRow, atcoder_row, cf_problems, cf_row,
    difficulty,
)
from training.contests.contest_sources import (
    Links, cf_index, contest_questions, contest_url, luogu_payload, luogu_roster, problem_order,
)
from training.models import Platform
from training.platforms import InputError, from_url, resolve_problem
from training.sync_adapters import leetcode_global
from training.sync_adapters.common import SyncError, nested, response_rows
from training.sync_adapters.transport import QOJ

KINDS = {"icpc": Platform.QOJ, "codeforces": Platform.CODEFORCES,
         "atcoder": Platform.ATCODER, "nowcoder": Platform.NOWCODER,
         "luogu": Platform.LUOGU, "leetcode-cn": Platform.LEETCODE_CN, "leetcode": Platform.LEETCODE}
ARCHIVE_PLATFORMS = (Platform.LUOGU, Platform.LEETCODE_CN, Platform.LEETCODE)
CATEGORIES = {
    Platform.LUOGU: ("公开赛",),
    Platform.LEETCODE_CN: ("周赛", "双周赛", "其他"),
    Platform.LEETCODE: ("周赛", "双周赛", "其他"),
    Platform.QOJ: ("ICPC", "CCPC", "省赛"),
    Platform.CODEFORCES: ("Div. 1", "Div. 1 + 2", "Div. 2", "Div. 3", "Div. 4", "Educational", "其他"),
    Platform.ATCODER: ("ABC", "ARC", "AGC", "AHC", "每日训练", "AWC", "其他"),
    Platform.NOWCODER: ("周赛", "小白月赛", "练习赛", "挑战赛", "寒假营", "多校", "XCPC", "其他"),
}


def category(platform, key, title):
    if platform == Platform.LUOGU:
        return "公开赛"
    if platform in (Platform.LEETCODE_CN, Platform.LEETCODE):
        if key.startswith("weekly-contest-"):
            return "周赛"
        return "双周赛" if key.startswith("biweekly-contest-") else "其他"
    lower = title.casefold()
    if platform == Platform.CODEFORCES:
        if "educational" in lower:
            return "Educational"
        if "div. 1" in lower and "div. 2" in lower:
            return "Div. 1 + 2"
        return next((label for label in CATEGORIES[platform] if label.lower() in lower), "其他")
    if platform == Platform.ATCODER:
        return next((label for prefix, label in
                     (("abc", "ABC"), ("arc", "ARC"), ("agc", "AGC"), ("ahc", "AHC"),
                      ("adt", "每日训练"), ("awc", "AWC")) if key.startswith(prefix)), "其他")
    if platform == Platform.NOWCODER:
        return next((label for word, label in
                     (("小白月赛", "小白月赛"), ("周赛", "周赛"), ("练习赛", "练习赛"), ("挑战赛", "挑战赛"),
                      ("寒假", "寒假营"), ("多校", "多校"), ("icpc", "XCPC"), ("ccpc", "XCPC"))
                     if word in lower), "其他")
    if re.search(r"provincial|province|省赛|[省市].{0,4}大学生.*程序设计|"
                 r"(fujian|heilongjiang|shandong|jiangsu|zhejiang|hunan|hubei|henan|"
                 r"guangdong|sichuan|shaanxi|shanxi|liaoning|anhui) (?:\w+ ){0,2}collegiate", lower):
        return "省赛"
    return "CCPC" if "ccpc" in lower or "china collegiate" in lower else "ICPC"


def header(platform, key, title, start=None, rows=()):
    return {"key": str(key), "title": title, "start": start, "rows": sorted(rows, key=problem_order),
            "category": category(platform, str(key), title)}


def archive_page(platform, request, page):
    if platform != Platform.LEETCODE:
        return archive_events(platform, request, page)
    data = leetcode_global.graphql(request, leetcode_global.CONTEST_INDEX, {})
    rows = response_rows(data.get("allContests"))
    events = parse_events((row for row in rows if not row.get("isVirtual")),
                          lambda r: event(platform, r["titleSlug"], r["title"], r["startTime"], duration=r["duration"]))
    if not events:
        raise SyncError("LeetCode 国际站目录未返回可识别的比赛。")
    return events, False


def archive_roster(platform, key, request, expected_count):
    if platform == Platform.LEETCODE:
        data = leetcode_global.graphql(request, leetcode_global.CONTEST_ROSTER, {"slug": key})
        contest = data.get("contest") or {}
        if contest.get("titleSlug") != key or contest.get("isVirtual"):
            raise SyncError("力扣比赛标识与公开正式比赛不匹配。")
        rows = [CatalogRow(row["titleSlug"], row["title"], label=f"Q{i}")
                for i, row in enumerate(response_rows(contest.get("questions")), 1)]
        return contest["title"], rows, bool(rows)
    if platform == Platform.LUOGU:
        data = luogu_payload(request(contest_url(platform, key), headers=LENTILLE))
        return luogu_roster(data, key, expected_count)
    title, rows = contest_questions(platform, key, request)
    return title, rows, bool(rows)


def cf_catalog(request):
    contests = [r for r in cf_index(request) if r.get("phase") == "FINISHED"]
    rows = defaultdict(list)
    for problem in cf_problems(request):
        if problem.get("contestId"):
            rows[str(problem["contestId"])].append(cf_row(problem))
    return [header(Platform.CODEFORCES, r["id"], r["name"], r.get("startTimeSeconds"), rows[str(r["id"])])
            for r in contests]


def cf_roster(request, contest):
    result = nested(request(f"{CF_API}/contest.standings?contestId={contest.key}", max_bytes=64 * 1024 * 1024),
                    "result")
    if str(nested(result, "contest", "id")) != contest.key:
        raise SyncError("Codeforces 榜单与比赛编号不匹配。")
    tasks = response_rows(nested(result, "problems"))
    if (not tasks or any(not re.fullmatch(r"[A-Za-z0-9]+", task.get("index", "")) or not task.get("name")
                         for task in tasks) or len({task["index"].casefold() for task in tasks}) != len(tasks)):
        raise SyncError("Codeforces 榜单题单不完整。")
    rows = [cf_row({**task, "contestId": contest.key}) for task in tasks]
    if not set(contest.tasks.values_list("label", flat=True)) <= {row.label for row in rows}:
        raise SyncError("Codeforces 榜单缺少已收录的题目。")
    return header(Platform.CODEFORCES, contest.key, contest.title, contest.tracker_start, rows)


def pair_name(title):
    match = re.search(r"\bround\s*#?\s*(\d+)\b", title, re.I)
    return match[1] if match else re.sub(r"div\.\s*[12]", "div.", title.casefold())


def paired_tasks(first, second):
    counts = [Counter(task.title for task in items) for items in (first, second)]
    peers = {task.title: task.problem_id for task in first
             if counts[0][task.title] == counts[1][task.title] == 1}
    return [(task, peers.get(task.title)) for task in second]


def atcoder_catalog(request):
    endpoint = ATCODER_RESOURCES
    get = lambda name: request(f"{endpoint}/{name}.json", max_bytes=LARGE_RESPONSE)
    contests = response_rows(get("contests"))
    problems = {p["id"]: p for p in response_rows(get("problems"))}
    pairs = response_rows(get("contest-problem"))
    models = get("problem-models")
    if not contests or not problems or not pairs or not isinstance(models, dict) or not models:
        raise SyncError("AtCoder 目录不完整。")
    grouped = defaultdict(list)
    for pair in pairs:
        key = pair["problem_id"]
        cid = pair["contest_id"]
        if key in problems:
            item = atcoder_row(problems[key], cid, pair.get("problem_index", ""))
            raw = nested(models, key, "difficulty")
            rating = round(400 / exp(1 - raw / 400)) if type(raw) in (float, int) and raw < 400 and raw > -10000 else raw
            grouped[cid].append(CatalogRow(item.key, item.title, item.url, label=item.label or item.key,
                                           difficulty=difficulty(rating), scale="AtCoder Problems"))
    return [header(Platform.ATCODER, r["id"], r["title"], r.get("start_epoch_second"), grouped[r["id"]])
            for r in contests]


def nowcoder_tracker_row(contest, position, problem):
    platform = Platform.NOWCODER
    native_id = str(problem.get("problemId") or problem.get("problem_id") or "")
    if re.fullmatch(r"[0-9]{1,18}", native_id) and int(native_id):
        native_id = str(int(native_id))
    else:
        native_id = ""
    index = str(problem.get("index") or problem.get("problemIndex") or "")
    index = index.lower() if re.fullmatch(r"[a-zA-Z][0-9]*", index) else ""
    alias = f"{contest}:{index}" if index else ""
    raw_url = problem.get("questionUrl") or problem.get("problemUrl") or problem.get("url") or ""
    try:
        link = from_url(raw_url) if isinstance(raw_url, str) and raw_url.startswith("https://") else None
    except InputError:
        link = None
    if link and (link.platform != platform or
                 (native_id and link.key.isdecimal() and len(link.key) != 32 and link.key != native_id)):
        link = None
    if link and link.key.startswith(f"{contest}:"):
        if alias and alias != link.key:
            alias = ""
        else:
            alias = link.key
            index = alias.split(":", 1)[1]
    key = native_id or (link.key if link else alias)
    if not key:
        return None
    label = index.upper() or str(position)
    url = link.original_url if link else resolve_problem(platform, alias or key).url
    score = problem.get("difficulty") or problem.get("difficultyScore") or problem.get("rating")
    return CatalogRow(key, problem.get("title") or problem.get("questionTitle") or problem.get("name") or label,
                      url, label=label, difficulty=difficulty(score), scale="牛客 Tracker", contest_alias=alias)


def nowcoder_catalog(request, page):
    data = nested(request(f"https://www.nowcoder.com/problem/tracker/list?contestType=0&page={page}&pageSize=100&limit=100",
                          headers={"Referer": "https://www.nowcoder.com/problem/tracker"}, max_bytes=LARGE_RESPONSE),
                  "data")
    names = ("papers", "list", "records", "result")
    papers = next((data[name] for name in names if isinstance(nested(data, name), list)), None)
    result = []
    for paper in response_rows(papers):
        key = str(paper.get("id") or paper["contestId"])
        title = paper.get("contestName") or paper.get("name") or paper["title"]
        rows = [row for position, problem in enumerate(paper.get("questions", paper.get("problems", [])), 1)
                if (row := nowcoder_tracker_row(key, position, problem)) is not None]
        result.append({"key": key, "title": title, "start": paper.get("beginTime") or paper.get("startTime"),
                       "rows": rows, "category": category(Platform.NOWCODER, key, title)})
    total = nested(data, "totalCount")
    return result, page * 100 < total if type(total) is int else len(result) == 100


class QojRows(Links):
    def __init__(self, html):
        self.table_rows = []
        self.table = False
        self.in_row = False
        self.badges = []
        self.badge = []
        self.badge_tag = None
        self.badge_depth = 0
        super().__init__(html)

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.table = True
        if tag == "tr":
            self.in_row = True
            self.links = []
            self.badges = []
            self.badge_tag = None
        if self.in_row and self.badge_tag == tag:
            self.badge_depth += 1
        elif self.in_row and not self.badge_tag and "badge" in (dict(attrs).get("class") or "").split():
            self.badge_tag = tag
            self.badge_depth = 1
            self.badge = []
        super().handle_starttag(tag, attrs)

    def handle_data(self, data):
        super().handle_data(data)
        if self.badge_tag:
            self.badge.append(data)

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag == self.badge_tag:
            self.badge_depth -= 1
            if not self.badge_depth:
                label = "".join(self.badge).strip().upper()
                if re.fullmatch(r"[A-Z][0-9]?", label):
                    self.badges.append(label)
                self.badge_tag = None
        if tag == "tr" and self.in_row:
            self.table_rows.append((self.links[:], list(dict.fromkeys(self.badges))))
            self.in_row = False
            self.badge_tag = None


def qoj_category(request, key):
    page = QojRows(request(f"{QOJ}/category/{key}", text=True))
    if not page.table or "just a moment" in page.title.casefold():
        raise SyncError("QOJ 分类目录暂不可读取。")
    result, children = [], []
    for links, labels in page.table_rows:
        contest = next(((match[1], text) for url, _, text in links if
                        (match := re.fullmatch(r"(?:https://qoj\.ac)?/contest/(\d+)/?", url))), None)
        if not contest:
            children.extend(m[1] for url, _, _ in links if
                            (m := re.fullmatch(r"(?:https://qoj\.ac)?/category/(\d+)/?", url)))
            continue
        cid, title = contest
        if not title or any(marker in title.casefold() for marker in ("warmup", "warm-up", "热身")):
            continue
        tasks = {}
        for url, hint, text in links:
            match = re.fullmatch(rf"(?:https://qoj\.ac)?/(?:contest/{cid}/)?problem/(\d+)/?(?:[?#].*)?", url)
            if not match:
                continue
            label = re.match(r"[A-Z][0-9]?\b", text)
            pid = match[1]
            if pid not in tasks:
                tasks[pid] = CatalogRow(pid, re.sub(r"^[A-Z][0-9]?\s*[.：:]\s*", "", hint or text),
                                        f"{QOJ}/{url.split('qoj.ac/')[-1].lstrip('/')}",
                                        label=label[0] if label else chr(65 + len(tasks)))
        result.append({**header(Platform.QOJ, cid, title, rows=tasks.values()), "labels": labels})
    return result, list(dict.fromkeys(children))
