from urllib.parse import quote, urlencode

from .common import SyncError, dated_pages, nested, response_rows, submission
from .transport import VJUDGE
from ..models import Platform
from ..platforms import normalize_key

VERDICTS = {"accepted": "AC", "wrong answer": "WA", "time limit exceeded": "TLE",
            "memory limit exceeded": "MLE", "runtime error": "RE", "compilation error": "CE",
            "compile error": "CE", "presentation error": "PE", "output limit exceeded": "RE"}


def vjudge_pages(request, handle, checkpoint, cutoff):
    def read(page):
        query = urlencode({"draw": page, "start": (page - 1) * 20, "length": 20, "un": handle, "res": 0})
        data = request(f"{VJUDGE}/status/data?{query}", headers={"Referer": f"{VJUDGE}/user/{handle}"})
        original_rows = response_rows(nested(data, "data"))
        rows = [row for row in original_rows if str(row.get("userName", "")).casefold() == handle.casefold()]
        if original_rows and not rows:
            raise SyncError("VJudge 返回的提交账号与绑定账号不一致。")
        return rows, len(original_rows) >= 20

    def parse(row):
        if row.get("processing"):
            raise ValueError("pending submission")
        label = row["status"].casefold().split(" on ", 1)[0]
        raw_key = f'{row["oj"]}-{row["probNum"]}'
        key = normalize_key(Platform.VJUDGE, raw_key)
        return submission(Platform.VJUDGE, handle, key, str(row["runId"]), VERDICTS[label], row["time"],
                          url=f"{VJUDGE}/problem/{quote(raw_key, safe='-_.+')}")

    yield from dated_pages(read, parse, checkpoint, cutoff, key=lambda row: str(row["runId"]))
