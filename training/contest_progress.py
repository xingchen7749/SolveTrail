"""Discover participation and verify account-specific contest evidence in bounded steps."""
import re
from urllib.parse import quote, urlencode

from .calendar_sources import event
from .catalog_sources import ATCODER_RESOURCES, CF_API, LARGE_RESPONSE, LENTILLE, CatalogRow
from .contest_sources import CONTEST_HOSTS, Links, cf_index, contest_key, contest_questions, contest_url, luogu_payload, problem_order
from .credentials import numeric_uid
from .models import Platform
from .platforms import InputError, resolve_problem
from .sync_adapters.codeforces import CodeforcesClient
from .sync_adapters.common import SyncError, nested, response_rows, timestamp
from .sync_adapters.leetcode import ranking_history, weekly_contest_slug
from .sync_adapters.nowcoder import nowcoder_data, nowcoder_page_count
from .sync_adapters.transport import ATCODER, LUOGU, NOWCODER

HISTORY_COUNT = 500
LEETCODE = (Platform.LEETCODE_CN, Platform.LEETCODE)


def official_link(value):
    for platform, host in CONTEST_HOSTS.items():
        if platform != Platform.QOJ and value.startswith(host + "/"):
            key = contest_key(platform, value)
            if value.rstrip("/") == contest_url(platform, key):
                return platform, key
    raise InputError("请输入支持核验的平台官方比赛链接。")


def stamp(value):
    try:
        return int(timestamp(value).timestamp())
    except (ValueError, TypeError, OSError, OverflowError):
        return None


def cf(request, method, **query):
    data = request(f"{CF_API}/{method}?{urlencode(query)}", max_bytes=LARGE_RESPONSE)
    return CodeforcesClient.read_response(data)


def get_headers(platform, request):
    if platform == Platform.CODEFORCES:
        rows = cf_index(request)
        parse = lambda r: event(platform, r["id"], r["name"], r["startTimeSeconds"], duration=r["durationSeconds"])
    else:
        rows = response_rows(request(f"{ATCODER_RESOURCES}/contests.json", max_bytes=LARGE_RESPONSE))
        parse = lambda r: event(platform, r["id"], r["title"], r["start_epoch_second"],
                                duration=r["duration_second"])
    result = {}
    for row in rows:
        try:
            item = parse(row)
        except (InputError, KeyError, TypeError, ValueError, OverflowError):
            continue
        result[item["key"]] = item
    if not result:
        raise SyncError("未找到可用于核验的比赛时间。")
    return result


def history_page(account, request, state, since):
    """Return one page of candidate IDs and hints. State contains no secrets."""
    platform = account.platform
    handle = account.handle
    if platform in {Platform.CODEFORCES, Platform.ATCODER}:
        if "headers" not in state:
            state["headers"] = get_headers(platform, request)
            if platform == Platform.CODEFORCES:
                rows = cf(request, "user.rating", handle=handle)
                return {str(r["contestId"]): {"attended": True} for r in rows}, False
            rows = response_rows(request(f"https://atcoder.jp/users/{quote(handle, safe='')}/history/json"))
            return {r["ContestScreenName"].removesuffix(".contest.atcoder.jp"): {"attended": True}
                    for r in rows}, False
        result = {}
        headers = state["headers"]
        if platform == Platform.CODEFORCES:
            position = state.get("position", 1)
            rows = cf(request, "user.status", handle=handle, **{"from": position}, count=HISTORY_COUNT)
            check_page(state, rows, "id")
            state["position"] = position + len(rows)
            for row in rows:
                key = str(row.get("contestId"))
                item = headers.get(key)
                when = stamp(row.get("creationTimeSeconds"))
                if item and when is not None and item["start"] <= when < item["end"] and cf_author(row, handle):
                    result[key] = {"attended": True}
            oldest = min((stamp(row.get("creationTimeSeconds")) or 0 for row in rows), default=0)
            return result, len(rows) < HISTORY_COUNT or bool(since and oldest < since)
        second = state.get("second", since or 0)
        rows = atcoder_submissions(request, handle, second)
        for row in rows:
            key = row.get("contest_id")
            item = headers.get(key)
            when = stamp(row.get("epoch_second"))
            if item and when is not None and item["start"] <= when < item["end"] and atcoder_author(row, handle):
                result[key] = {"attended": True}
        state["second"], done = atcoder_next(rows, second)
        return result, done
    if platform == Platform.NOWCODER:
        uid = numeric_uid(handle)
        page = state.get("page", 1)
        query = urlencode({"uid": uid, "page": page, "pageSize": 10, "onlyJoinedFilter": "true",
                           "onlyRatingFilter": "false", "contestEndFilter": "false"})
        data = nowcoder_data(request, f"{NOWCODER}/acm-heavy/acm/contest/profile/contest-joined-history?{query}")
        rows = response_rows(nested(data, "dataList"))
        check_page(state, rows, "contestId")
        state["page"] = page + 1
        dated = [stamp(r.get("startTime") or r.get("contestStartTime")) for r in rows]
        return ({str(r["contestId"]): {"attended": True} for r in rows},
                page >= nowcoder_page_count(data, "pageInfo") or bool(since and dated and
                                                                    all(t and t < since for t in dated)))
    if platform == Platform.LUOGU:
        uid = numeric_uid(handle)
        if not state.get("profile_read"):
            profile = luogu_payload(request(f"{LUOGU}/user/{uid}", headers=LENTILLE))
            reported = nested(profile, "user", "uid")
            if str(reported) != uid:
                raise SyncError("洛谷资料页的 UID 与绑定账号不一致。")
            ratings = response_rows(profile.get("elo", []))
            state["profile_read"] = True
            return {str(r["contest"]["id"]): {"attended": True} for r in ratings if nested(r, "contest", "id")}, (
                not account.encrypted_session)
        page = state.get("page", 1)
        rows = luogu_submissions(request, uid, page)
        check_page(state, rows, "id")
        state["page"] = page + 1
        times = [stamp(row.get("submitTime")) for row in rows]
        result = {str(row["contest"]["id"]): {} for row in rows if nested(row, "contest", "id")}
        return result, not rows or bool(since and all(t and t < since for t in times))
    return leetcode_history(platform, handle, request), True


def check_page(state, rows, field):
    signature = [str(row[field]) for row in rows]
    if signature and signature == state.get("signature"):
        raise SyncError("比赛记录分页未前进，请稍后重试。")
    state["signature"] = signature


def atcoder_submissions(request, handle, second):
    query = urlencode({"user": handle, "from_second": second})
    return response_rows(request(f"{ATCODER}/atcoder/atcoder-api/v3/user/submissions?{query}"))


def atcoder_next(rows, second):
    done = len(rows) < HISTORY_COUNT
    latest = max((stamp(row.get("epoch_second")) or 0 for row in rows), default=second)
    if not done and latest <= second:
        raise SyncError("AtCoder 同秒记录达到接口上限，暂无法继续核验。")
    return max(latest, second), done


def leetcode_history(platform, handle, request):
    result = {}
    for row in ranking_history(request, platform, handle):
        if not row.get("attended"):
            continue
        title = row["contest"]["title"]
        slug = weekly_contest_slug(title)
        if not slug:
            # Older localized titles are candidates until lookup confirms the official start time.
            match = re.search(r"\d+", title)
            if match:
                prefix = "biweekly" if "双周" in title or "biweekly" in title.lower() else "weekly"
                slug = f"{prefix}-contest-{match[0]}"
        if slug:
            result[slug] = {"attended": True, "rank": row.get("ranking"), "start": stamp(row["contest"]["startTime"])}
    return result


def luogu_submissions(request, uid, page):
    query = urlencode({"user": uid, "page": page})
    payload = luogu_payload(request(f"{LUOGU}/record/list?{query}", headers=LENTILLE, private=True))
    rows = response_rows(nested(payload, "records", "result"))
    if any(str(nested(row, "user", "uid")) != uid for row in rows):
        raise SyncError("洛谷返回的提交账号与绑定 UID 不一致。")
    return rows


def cf_author(row, handle):
    party = row.get("author") or {}
    return party.get("participantType") not in {"VIRTUAL", "PRACTICE"} and any(
        str(member.get("handle", "")).casefold() == handle.casefold() for member in party.get("members", []))


def atcoder_author(row, handle):
    return str(row.get("user_id", "")).casefold() == handle.casefold()


def lookup(platform, key, request, cached, hints, private=False):
    if key in cached:
        return cached[key], []
    if platform in {Platform.CODEFORCES, Platform.ATCODER}:
        item = get_headers(platform, request).get(key)
        if item is None:
            raise SyncError("未找到此比赛的官方时间。")
        return item, []
    if platform == Platform.NOWCODER:
        meta = nowcoder_data(request, f"{NOWCODER}/acm/contest/contest-info?id={key}")
        meta = meta.get("contest") or meta
        if str(meta.get("id") or meta.get("contestId") or key) != key:
            raise SyncError("牛客比赛编号不匹配。")
        return event(platform, key, meta.get("name") or meta["contestName"], meta["startTime"],
                     end=meta["endTime"]), []
    if platform == Platform.LUOGU:
        data = luogu_payload(request(f"{LUOGU}/contest/{key}", headers=LENTILLE, private=private))
        meta = data["contest"]
        if str(meta.get("id") or key) != key:
            raise SyncError("洛谷比赛编号不匹配。")
        tasks = []
        for i, item in enumerate(response_rows(data.get("contestProblems", data.get("problems"))), 1):
            problem = item.get("problem") or item
            tasks.append(CatalogRow(problem["pid"], problem.get("title") or problem.get("name") or problem["pid"],
                                    label=str(item.get("no") or i)))
        return event(platform, key, meta["name"], meta["startTime"], end=meta["endTime"]), tasks
    host = CONTEST_HOSTS[platform]
    data = request(f"{host}/contest/api/info/{key}/")
    meta = data["contest"]
    if meta.get("is_virtual") or meta.get("title_slug", key) != key or (
        hints.get("start") and stamp(meta["start_time"]) != hints["start"]
    ):
        raise SyncError("力扣比赛链接或时间与正式比赛记录不匹配。")
    tasks = [CatalogRow(row["title_slug"], row["title"], label=f"Q{i}")
             for i, row in enumerate(response_rows(data["questions"]), 1)]
    hints["question_ids"] = {str(row["question_id"]): row["title_slug"] for row in data["questions"]}
    return event(platform, key, meta["title"], meta["start_time"], duration=meta["duration"]), tasks


def roster(platform, key, rows):
    result = []
    for row in sorted(rows, key=problem_order):
        ref = resolve_problem(platform, row.key, row.url)
        aliases = [resolve_problem(platform, row.native_key).key] if row.native_key.isdecimal() else []
        result.append({"key": ref.key, "label": row.label, "title": row.title[:250], "url": ref.original_url or ref.url,
                       "aliases": aliases})
    if not result:
        raise SyncError("比赛题单暂不可读取。")
    return result


def read_roster(platform, key, request):
    if platform == Platform.CODEFORCES:
        data = nested(request(f"{CF_API}/contest.standings?contestId={key}", max_bytes=64 * 1024 * 1024), "result")
        if str(nested(data, "contest", "id")) != key:
            raise SyncError("Codeforces 榜单和请求的比赛不匹配。")
        return [CatalogRow(f"{key}:{p['index']}", p["name"], label=p["index"])
                for p in response_rows(data.get("problems"))]
    if platform == Platform.ATCODER:
        url = contest_url(platform, key)
        links = Links(request(f"{url}/tasks", text=True)).links
        result = {}
        for href, title, text in links:
            match = re.fullmatch(rf"/contests/{re.escape(key)}/tasks/([A-Za-z0-9_-]+)", href)
            if match and text:
                task = match[1]
                if task in result:
                    old = result[task]
                    result[task] = CatalogRow(task, title or text, url + "/tasks/" + task, label=old.label)
                else:
                    result[task] = CatalogRow(task, title or text, url + "/tasks/" + task, label=text)
        return list(result.values())
    return contest_questions(platform, key, request)[1]


def leetcode_page(account, row, request, state):
    host = CONTEST_HOSTS[account.platform]
    region = "CN" if account.platform == Platform.LEETCODE_CN else "US"
    rank = row.hints.get("rank")
    if rank and "hint_pages" not in state:
        target = max(1, (int(rank) + 24) // 25)
        state["hint_pages"] = list(dict.fromkeys([target, max(1, target - 1), target + 1]))
    hints = state.get("hint_pages", [])
    page = hints[0] if hints else state.get("page", 1)
    board = request(f"{host}/contest/api/ranking/{row.key}/?pagination={page}&region=global")
    ranks = response_rows(board.get("total_rank"))
    submissions = response_rows(board.get("submissions"))
    if len(ranks) != len(submissions):
        raise SyncError("力扣榜单缺少提交记录。")
    if not hints:
        signature = [(r.get("user_slug"), r.get("data_region")) for r in ranks]
        if signature and [list(item) for item in signature] == state.get("signature"):
            raise SyncError("力扣榜单分页未前进。")
        state["signature"] = [list(item) for item in signature]
    questions = row.hints.get("question_ids", {})
    for person, submitted in zip(ranks, submissions):
        if str(person.get("user_slug", "")).casefold() == account.handle.casefold() and person.get("data_region") == region:
            return [(questions[q], stamp(s.get("date"))) for q, s in submitted.items()
                    if q in questions and s.get("status") == 10], True, True, ""
    if hints:
        state["hint_pages"] = hints[1:]
        return [], False, False, ""
    state["page"] = page + 1
    return [], False, not ranks, "榜单中未找到该账号的同站参赛记录。" if not ranks else ""


def evidence_page(account, row, request, state):
    platform = account.platform
    key = row.key
    start, end = int(row.starts_at.timestamp()), int(row.ends_at.timestamp())
    if platform in LEETCODE:
        return leetcode_page(account, row, request, state)
    if platform == Platform.CODEFORCES:
        position = state.get("position", 1)
        rows = cf(request, "contest.status", contestId=key, handle=account.handle,
                  **{"from": position}, count=HISTORY_COUNT)
        check_page(state, rows, "id")
        state["position"] = position + len(rows)
        relevant = [r for r in rows if str(r.get("contestId")) == key and
                    str(nested(r, "problem", "contestId") or key) == key and
                    any(str(m.get("handle", "")).casefold() == account.handle.casefold()
                        for m in nested(r, "author", "members") or [])]
        acs = [(f"{key}:{r['problem']['index']}", stamp(r.get("creationTimeSeconds"))) for r in relevant
               if r.get("verdict") == "OK" and (cf_author(r, account.handle) or
                                               (stamp(r.get("creationTimeSeconds")) or 0) >= end)]
        attended = any(start <= (stamp(r.get("creationTimeSeconds")) or 0) < end and
                       cf_author(r, account.handle) for r in relevant)
        return acs, attended, len(rows) < HISTORY_COUNT, ""
    if platform == Platform.ATCODER:
        second = state.get("second", start)
        rows = atcoder_submissions(request, account.handle, second)
        relevant = [r for r in rows if r.get("contest_id") == key and atcoder_author(r, account.handle)]
        acs = [(r["problem_id"], stamp(r.get("epoch_second"))) for r in relevant if r.get("result") == "AC"]
        attended = any(start <= (stamp(r.get("epoch_second")) or 0) < end for r in relevant)
        state["second"], done = atcoder_next(rows, second)
        observed = state.get("observed", False) or bool(rows)
        state["observed"] = observed
        return acs, attended, done or state["second"] >= end, \
            "提交镜像未覆盖本场比赛。" if done and not observed else ""
    page = state.get("page", 1)
    uid = numeric_uid(account.handle)
    if platform == Platform.NOWCODER:
        query = urlencode({"id": key, "page": page, "pageSize": 100, "searchUserName": uid,
                           "orderBy": "submitTime", "orderType": "DESC"})
        listing = nowcoder_data(request, f"{NOWCODER}/acm-heavy/acm/contest/status-list?{query}")
        rows = response_rows(listing.get("data"))
        check_page(state, rows, "submissionId")
        relevant = [r for r in rows if str(r.get("userId")) == uid and
                    str(r.get("contestId") or key) == key]
        acs = []
        for row_data in relevant:
            if row_data.get("statusMessage") in {"答案正确", "Accepted", "AC"}:
                label = row_data.get("index") or row_data.get("problemIndex")
                problem = f"{key}:{label}" if label else str(row_data["problemId"])
                acs.append((problem, stamp(row_data.get("submitTime"))))
        done = page >= nowcoder_page_count(listing, "basicInfo")
    else:
        if not account.encrypted_session:
            return [], False, True, "保存本人洛谷会话后可核验提交时间和比赛归属。"
        rows = luogu_submissions(request, uid, page)
        check_page(state, rows, "id")
        relevant = [r for r in rows if str(nested(r, "contest", "id")) == key]
        acs = [(r["problem"]["pid"], stamp(r.get("submitTime"))) for r in relevant if r.get("status") == 12]
        done = not rows or all(0 < (stamp(r.get("submitTime")) or 0) < start for r in rows)
    state["page"] = page + 1
    attended = any(start <= (stamp(r.get("submitTime")) or 0) < end for r in relevant)
    return acs, attended, done, ""


def merge_acs(row, acs):
    """Keep distinct in-window and post-contest earliest evidence."""
    start, end = int(row.starts_at.timestamp()), int(row.ends_at.timestamp())
    roster_keys = {key: task["key"] for task in row.roster for key in [task["key"], *task.get("aliases", [])]}
    for key, when in acs:
        ref = resolve_problem(row.account.platform, key)
        if ref.key not in roster_keys:
            continue
        evidence = row.evidence.setdefault(roster_keys[ref.key], {})
        if when is None:
            evidence["unknown"] = True
        elif when >= start:
            field = "during" if when < end else "after"
            evidence[field] = min(evidence.get(field, when), when)
