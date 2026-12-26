import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlsplit

from training.models import Platform
from training.services.archive import build_entry
from .common import SyncError, dated_pages, timestamp
from .transport import QOJ

PROBLEM_PATH = re.compile(r"/(?:contest/[0-9]+/)?problem/([0-9]+)/?")
SUBMISSION_PATH = re.compile(r"/submission/([1-9][0-9]*)/?")
PROFILE_PATH = re.compile(r"/user/profile/([^/]+)/?")
ACCEPTED = re.compile(r"(?:AC\s*[✓✔]?|Accepted|通过|已通过|答案正确|100(?:\.0+)?\s*(?:分|points?|[✓✔])?)", re.I)
SUBMIT_TIME = re.compile(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?")
COLUMN_NAMES = {
    "problem": {"problem", "题目"},
    "submitter": {"submitter", "提交者", "提交人"},
    "result": {"result", "score", "status", "结果", "得分", "分数", "评测结果", "状态"},
    "time": {"submit time", "submission time", "提交时间"},
}


@dataclass
class Cell:
    heading: bool
    chunks: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    users: list[str] = field(default_factory=list)

    @property
    def text(self):
        return " ".join("".join(self.chunks).split())


class SubmissionTables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.links = []
        self.table = self.row = self.cell = None
        self.name_tag = None
        self.name_chunks = []
        self.disabled_item = self.blocked = self.login_required = False

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        classes = (attrs.get("class") or "").split()
        if attrs.get("id") in {"challenge-form", "cf-challenge-running"}:
            self.blocked = True
        if tag == "input" and attrs.get("name") == "password":
            self.login_required = True
        if tag == "table":
            self.table = []
            self.tables.append(self.table)
        elif tag == "tr" and self.table is not None:
            self.row = []
            self.table.append(self.row)
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = Cell(tag == "th")
            self.row.append(self.cell)
        elif tag == "li":
            self.disabled_item = "disabled" in classes

        if tag == "a" and (href := attrs.get("href")):
            if not self.disabled_item and "disabled" not in classes and attrs.get("aria-disabled") != "true":
                self.links.append(href)
            if self.cell is not None:
                self.cell.links.append(href)
        if self.cell is not None and "uoj-username" in classes:
            if nickname := attrs.get("data-nickname"):
                self.cell.users.append(nickname)
            else:
                self.name_tag = tag
                self.name_chunks = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.chunks.append(data)
        if self.name_tag:
            self.name_chunks.append(data)

    def handle_endtag(self, tag):
        if tag == self.name_tag and self.cell is not None:
            self.cell.users.append("".join(self.name_chunks))
            self.name_tag = None
        if tag in {"td", "th", "tr", "table"}:
            self.cell = self.name_tag = None
        if tag in {"tr", "table"}:
            self.row = None
        if tag == "table":
            self.table = None
        if tag == "li":
            self.disabled_item = False


def local_link(href):
    try:
        parts = urlsplit(href)
    except ValueError:
        return None
    if parts.scheme in {"", "https"} and parts.netloc in {"", "qoj.ac"}:
        return parts
    return None


def matching_link(cells, pattern):
    for cell in cells:
        for href in cell.links:
            parts = local_link(href)
            if parts and (match := pattern.fullmatch(parts.path)):
                return match[1], href
    return "", ""


def submitters(cell):
    names = list(cell.users)
    for href in cell.links:
        parts = local_link(href)
        if parts and (match := PROFILE_PATH.fullmatch(parts.path)):
            names.append(unquote(match[1]))
    return {name.strip().casefold() for name in names if name.strip()}


def table_columns(table):
    for row in table:
        headings = [cell.text.casefold().rstrip(":：") if cell.heading else "" for cell in row]
        columns = {name: index for index, label in enumerate(headings)
                   for name, options in COLUMN_NAMES.items() if label in options}
        if {"problem", "submitter", "result"} <= columns.keys():
            return columns
    return {}


def submission_table(tables):
    for table in tables:
        if columns := table_columns(table):
            return table, columns
    for table in tables:
        if any(matching_link(row, PROBLEM_PATH)[0] for row in table):
            return table, {}
    raise SyncError("未识别到 QOJ 提交记录表。")


def submission_time(cells):
    for cell in cells:
        if item := SUBMIT_TIME.search(cell.text):
            try:
                return timestamp(item[0]).isoformat()
            except ValueError:
                continue
    return ""


@dataclass(frozen=True)
class Row:
    problem_key: str
    url: str
    title: str
    external_id: str
    submitted_at: str
    result: str

    @property
    def page_key(self):
        if self.external_id:
            return f"id:{self.external_id}"
        return f"{self.problem_key}/{self.submitted_at}/{self.result}"


def read_rows(html, handle, page):
    parsed = SubmissionTables()
    parsed.feed(html)
    if parsed.blocked or re.search(r"<title\b[^>]*>\s*just a moment", html, re.I):
        raise SyncError("QOJ 返回访问验证页面，请检查站点访问状态。")
    if parsed.login_required or "must now be logged in" in html.casefold():
        raise SyncError("QOJ 登录会话已失效，请重新配置。")
    table, columns = submission_table(parsed.tables)
    rows = []
    foreign = False
    for cells in table:
        if len(cells) <= 1 or all(cell.heading for cell in cells):
            continue
        key, href = matching_link(cells, PROBLEM_PATH)
        if not key:
            raise SyncError("未识别到 QOJ 提交的题目链接。")
        if columns:
            user_index = columns["submitter"]
            result_index = columns["result"]
        else:
            user_index = next((index for index, cell in enumerate(cells) if submitters(cell)), len(cells))
            result_index = user_index + 1
        if user_index >= len(cells) or not (names := submitters(cells[user_index])):
            raise SyncError("未识别到 QOJ 提交者字段。")
        if handle.casefold() not in names:
            foreign = True
            continue
        if result_index >= len(cells) or not (result := cells[result_index].text):
            raise SyncError("未识别到 QOJ 提交结果。")
        problem_cell = next(cell for cell in cells if href in cell.links)
        external_id, _ = matching_link(cells, SUBMISSION_PATH)
        time_cells = cells[columns["time"]:columns["time"] + 1] if "time" in columns else cells
        rows.append(Row(key, urljoin(QOJ, href), problem_cell.text[:250], external_id, submission_time(time_cells), result))
    if foreign and not rows:
        raise SyncError("QOJ 返回的提交者与绑定账号不一致。")
    more = any(parts.path in {"", "/submissions", "/submissions/"}
               and str(page + 1) in parse_qs(parts.query).get("page", ())
               for href in parsed.links if (parts := local_link(href)))
    return rows, more


def qoj_pages(request, handle, checkpoint, cutoff):
    def read(page):
        query = urlencode({"submitter": handle, "min_score": 100, "max_score": 100, "page": page})
        return read_rows(request(f"{QOJ}/submissions?{query}", text=True), handle, page)

    def parse(row):
        if not ACCEPTED.fullmatch(row.result):
            raise ValueError("submission did not achieve full score")
        entry = build_entry(
            platform=Platform.QOJ, handle=handle, key=row.problem_key, url=row.url,
            external_id=row.external_id, submitted_at=row.submitted_at, title=row.title,
        )
        return entry, None

    yield from dated_pages(read, parse, checkpoint, cutoff, key=lambda row: row.page_key)
