import hashlib
import json
import secrets
import time
from datetime import UTC, datetime
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import build_opener, urlopen

from django.views.decorators.debug import sensitive_variables

from training.models import Platform
from training.platforms import InputError
from training.services.archive import build_entry
from .common import SyncError, dated_pages, rating_event, rating_summary
from .transport import NoRedirect

PAGE_SIZE = 500
REQUEST_INTERVAL = 2.1


@sensitive_variables()
def sign_codeforces(params, credentials, *, now, prefix):
    ordered = sorted({**params, "apiKey": credentials["api_key"], "time": now}.items())
    signed_query = urlencode(ordered)
    message = f'{prefix}/user.status?{signed_query}#{credentials["api_secret"]}'
    return f"{signed_query}&apiSig={prefix}{hashlib.sha512(message.encode()).hexdigest()}"


class CodeforcesClient:
    def __init__(self, next_request=None):
        self.next_request = {} if next_request is None else next_request
        self.signed_opener = build_opener(NoRedirect())

    @sensitive_variables()
    def submissions(self, handle, start, count, *, credentials=None):
        time.sleep(max(0, self.next_request.get(Platform.CODEFORCES, 0) - time.monotonic()))
        self.next_request[Platform.CODEFORCES] = time.monotonic() + REQUEST_INTERVAL
        params = {"handle": handle, "from": start, "count": count}
        query = (sign_codeforces(params, credentials, now=int(time.time()), prefix=secrets.token_hex(3))
                 if credentials else urlencode(params))
        open_request = self.signed_opener.open if credentials else urlopen
        try:
            with open_request(f"https://codeforces.com/api/user.status?{query}", timeout=15) as response:
                payload = json.load(response)
        except HTTPError as error:
            if error.code == 429:
                error.close()
                raise SyncError("Codeforces 请求过于频繁，请稍后重试。", retryable=True) from None
            if 500 <= error.code < 600:
                error.close()
                raise SyncError("Codeforces 服务暂时不可用。", retryable=True) from None
            if credentials and (300 <= error.code < 400 or error.code in {401, 403}):
                error.close()
                raise SyncError("Codeforces API 凭据未通过验证，请更新或清除后继续。") from None
            try:
                self.read_response(json.loads(error.read(65536)), signed=bool(credentials))
            except (ValueError, UnicodeError):
                pass
            finally:
                error.close()
            raise SyncError(f"Codeforces 请求失败（HTTP {error.code}）。") from None
        except (TimeoutError, URLError, OSError, HTTPException):
            raise SyncError("Codeforces 连接失败或超时，请稍后重试。", retryable=True) from None
        except (ValueError, UnicodeError):
            raise SyncError("无法读取 Codeforces 的响应，请稍后重试。") from None
        return self.read_response(payload, signed=bool(credentials))

    @staticmethod
    def read_response(payload, *, signed=False):
        if not isinstance(payload, dict):
            raise SyncError("Codeforces 响应格式异常。")
        if payload.get("status") == "FAILED":
            comment = str(payload.get("comment", "")).lower()
            if "limit" in comment:
                raise SyncError("Codeforces 请求过于频繁，请稍后重试。", retryable=True)
            if signed and any(value in comment for value in ("api key", "apikey", "signature", "apisig", "time",
                                                              "authorization", "access denied", "auth")):
                raise SyncError("Codeforces API 凭据或签名未通过验证，请检查密钥及服务器时间。")
            if "handle" in comment or "not found" in comment:
                raise SyncError("未找到 Codeforces 账号，请核对用户名。")
            raise SyncError("Codeforces 拒绝了请求，请稍后重试。")
        if payload.get("status") != "OK" or not isinstance(payload.get("result"), list):
            raise SyncError("Codeforces 响应格式异常。")
        return payload["result"]


def submission_entry(row, handle):
    problem = row["problem"]
    index = problem["index"]
    if problem.get("problemsetName") == "acmsguru":
        key = f"acmsguru:{index}"
    else:
        contest_id = problem.get("contestId") or row.get("contestId")
        if contest_id is None:
            raise InputError("无法识别题目所属比赛。")
        key = f"{contest_id}:{index}"
    stamp = datetime.fromtimestamp(row["creationTimeSeconds"], tz=UTC)
    return build_entry(
        platform=Platform.CODEFORCES, key=key, verdict=row.get("verdict") or "PENDING",
        handle=handle, title=problem.get("name", ""), submitted_at=stamp.isoformat(),
        external_id=str(row["id"]),
    )


def codeforces_pages(client, handle, credentials, checkpoint, cutoff, before_request):
    def read(offset):
        before_request()
        rows = (client.submissions(handle, offset, PAGE_SIZE, credentials=credentials) if credentials
                else client.submissions(handle, offset, PAGE_SIZE))
        if any(not isinstance(row, dict) or type(row.get("id")) is not int for row in rows):
            raise SyncError("Codeforces 返回了无法识别的提交。")
        return rows, len(rows) >= PAGE_SIZE

    yield from dated_pages(
        read, lambda row: (submission_entry(row, handle), None), checkpoint, cutoff,
        step=max(1, PAGE_SIZE - 1),
    )


def codeforces_rating(request, handle):
    def read(method, **params):
        return CodeforcesClient.read_response(request(f"https://codeforces.com/api/{method}?{urlencode(params)}"))

    users = read("user.info", handles=handle)
    if len(users) != 1 or users[0]["handle"].casefold() != handle.casefold():
        raise SyncError("Codeforces 返回的用户名与绑定账号不一致。")
    rows = read("user.rating", handle=handle)
    summary = rating_summary(rating_event(r["ratingUpdateTimeSeconds"], r["contestName"], r["newRating"],
                                          r.get("contestId"), r.get("oldRating")) for r in rows)
    user = users[0]
    for field, key in (("rating", "rating"), ("maxRating", "max_rating")):
        if field in user:
            summary[key] = int(user[field])
    summary["rank"] = user.get("rank", "")
    return summary
