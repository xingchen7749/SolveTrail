from dataclasses import dataclass

from training.sync_adapters.common import SyncError, nested, response_rows
from training.sync_adapters.transport import ATCODER, LUOGU

CF_API = "https://codeforces.com/api"
ATCODER_RESOURCES = f"{ATCODER}/atcoder/resources"
LARGE_RESPONSE = 32 * 1024 * 1024
LENTILLE = {"x-lentille-request": "content-only", "Referer": f"{LUOGU}/"}


@dataclass(frozen=True)
class CatalogRow:
    key: str
    title: str
    url: str = ""
    tags: tuple = ()
    difficulty: str = ""
    scale: str = ""
    label: str = ""
    native_key: str = ""
    contest_alias: str = ""


def difficulty(value):
    return str(value) if type(value) in (int, float, str) and value not in ("", 0, "0") else ""


def tag_names(values):
    return tuple(value for value in values if isinstance(value, str)) if isinstance(values, (list, tuple)) else ()


def pages(read, *, first=1):
    previous = None
    for page in range(first, first + 600):
        rows, more = read(page)
        if rows and rows == previous or not rows and more:
            raise SyncError("比赛目录分页未前进，已保留上次的目录。")
        yield from rows
        if not more:
            return
        previous = rows
    raise SyncError("比赛目录页数超过上限，已保留上次的目录。")


def cf_problems(request):
    data = request(f"{CF_API}/problemset.problems", max_bytes=LARGE_RESPONSE)
    return response_rows(nested(data, "result", "problems"))


def cf_row(row):
    contest_id = row.get("contestId")
    index = str(row["index"])
    key = f"{contest_id}:{index}" if contest_id else f"acmsguru:{index}"
    return CatalogRow(key, row["name"], tags=tag_names(row.get("tags")), difficulty=difficulty(row.get("rating")),
                      scale="CF rating", label=index)


def atcoder_problems(request):
    return response_rows(request(f"{ATCODER_RESOURCES}/problems.json"))


def atcoder_contests(request):
    return response_rows(request(f"{ATCODER_RESOURCES}/contests.json"))


def atcoder_row(row, contest=None, label=""):
    key = row["id"]
    contest = contest or row["contest_id"]
    return CatalogRow(key, row.get("name") or row["title"], f"https://atcoder.jp/contests/{contest}/tasks/{key}",
                      label=label or row.get("problem_index") or "")
