"""Read the public schedule, independent of personal contest verification."""
from collections import defaultdict
from datetime import timedelta
from html.parser import HTMLParser
import json

from training.contests.catalog_sources import LENTILLE
from training.contests.contest_sources import CONTEST_HOSTS, cf_index, contest_key, contest_url, luogu_payload
from training.models import Platform
from training.platforms import InputError
from training.sync_adapters.common import SyncError, nested, response_rows, timestamp
from training.sync_adapters.transport import NOWCODER

PLATFORMS = (Platform.CODEFORCES, Platform.ATCODER, Platform.NOWCODER, Platform.LUOGU,
             Platform.LEETCODE_CN, Platform.LEETCODE)


def event(platform, key, title, start, *, end=None, duration=None):
    key = contest_key(platform, str(key))
    start = timestamp(start)
    if end is None:
        end = start + timedelta(seconds=int(duration))
    else:
        end = timestamp(end)
    if end <= start or not isinstance(title, str) or not title.strip():
        raise ValueError("invalid contest")
    return {"key": key, "title": title.strip()[:250], "url": contest_url(platform, key),
            "start": int(start.timestamp()), "end": int(end.timestamp())}


class AtCoderTable(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.rows = []
        self.row = None
        self.cell = None
        self.in_link = False
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = {"cells": [], "title": [], "key": ""}
        if self.row is None:
            return
        if tag == "td":
            self.cell = []
        if tag == "a":
            path = dict(attrs).get("href", "").strip("/").split("/")
            self.in_link = len(path) == 2 and path[0] == "contests"
            if self.in_link:
                self.row["key"] = path[1]

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)
        if self.in_link and self.row is not None:
            self.row["title"].append(data)

    def handle_endtag(self, tag):
        if tag == "a":
            self.in_link = False
        if tag == "td" and self.row is not None and self.cell is not None:
            self.row["cells"].append("".join(self.cell).strip())
            self.cell = None
        if tag == "tr" and self.row is not None:
            if self.row["key"] and len(self.row["cells"]) >= 3:
                self.rows.append(self.row)
            self.row = self.cell = None


class NowcoderSchedule(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.rows = []
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        from html import unescape
        raw = dict(attrs).get("data-json")
        if raw:
            try:
                row = json.loads(unescape(raw))
            except ValueError:
                return
            if isinstance(row, dict) and "contestId" in row:
                self.rows.append(row)


def atcoder_events(request):
    host = CONTEST_HOSTS[Platform.ATCODER]
    result = []
    for page in ("/contests/", "/contests/archive"):
        parsed = AtCoderTable(request(host + page, text=True))
        if not parsed.rows:
            raise SyncError("AtCoder 未返回可识别的赛程。")
        for row in parsed.rows:
            try:
                hours, minutes = map(int, row["cells"][2].split(":"))
                if hours < 0 or not 0 <= minutes < 60:
                    continue
                result.append(event(Platform.ATCODER, row["key"], "".join(row["title"]),
                                    row["cells"][0], duration=hours * 3600 + minutes * 60))
            except (ValueError, InputError, OverflowError):
                continue
    return result


def archive_events(platform, request, page=1):
    host = CONTEST_HOSTS[platform]
    more = False
    if platform == Platform.LUOGU:
        data = luogu_payload(request(f"{host}/contest/list?_contentOnly=1&page={page}", headers=LENTILLE,
                                     anonymous_luogu=True))
        listing = data["contests"]
        rows = response_rows(listing["result"])
        if "count" in listing:
            per_page = int(listing.get("perPage") or len(rows) or 1)
            more = page * per_page < int(listing["count"])
        convert = lambda r: {**event(platform, r["id"], r["name"], r["startTime"], end=r["endTime"]),
                             "problem_count": r.get("problemCount")}
    else:
        rows = response_rows(nested(request(f"{host}/contest/api/list/", max_bytes=16 * 1024 * 1024), "contests"))
        convert = lambda r: (None if r.get("is_virtual") or r.get("is_private") else
                             event(platform, r["title_slug"], r["title"], r["start_time"], duration=r["duration"]))
    events = parse_events(rows, convert)
    if not events and (more or page == 1):
        raise SyncError("比赛目录未返回可识别的场次。")
    return events, more


def parse_events(rows, convert):
    result = []
    for row in rows:
        try:
            item = convert(row)
        except (InputError, KeyError, ValueError, TypeError, OverflowError, OSError):
            continue
        if item:
            result.append(item)
    return result


def read_calendar(platform, request, now):
    if platform == Platform.ATCODER:
        result = atcoder_events(request)
    elif platform in (Platform.LUOGU, Platform.LEETCODE_CN, Platform.LEETCODE):
        result, _ = archive_events(platform, request)
    else:
        if platform == Platform.CODEFORCES:
            rows = cf_index(request)
            convert = lambda r: event(platform, r["id"], r["name"], r["startTimeSeconds"],
                                      duration=r["durationSeconds"])
        elif platform == Platform.NOWCODER:
            rows = NowcoderSchedule(request(f"{NOWCODER}/acm/contest/vip-index", text=True)).rows
            convert = lambda r: event(platform, r["contestId"], r["contestName"], r["contestStartTime"],
                                      end=r["contestEndTime"])
        else:
            raise InputError("不支持此赛事来源。")
        result = parse_events(rows, convert)
    if not result:
        raise SyncError("赛程来源未返回可识别的比赛，已保留上次数据。")
    start, end = now.timestamp() - 7 * 86400, now.timestamp() + 90 * 86400
    return list({item["key"]: item for item in result
                 if item["end"] >= start and item["start"] <= end}.values())


def timeline(items):
    # Build overlapping lanes chronologically, then present days and lanes
    # in the phase-specific priority order supplied by the caller.
    days = defaultdict(list)
    for rank, item in enumerate(items):
        days[item["start_local"].date()].append((rank, item))
    for day, entries in days.items():
        clusters = []
        for rank, item in sorted(entries, key=lambda pair: pair[1]["start_local"]):
            start, end = item["start_local"], item["end_local"]
            if not clusters or start >= clusters[-1]["end"]:
                clusters.append({"end": end, "rank": rank, "lanes": []})
            cluster = clusters[-1]
            cluster["end"] = max(cluster["end"], end)
            cluster["rank"] = min(cluster["rank"], rank)
            lanes = cluster["lanes"]
            if not lanes or lanes[-1]["start"] != start:
                lanes.append({"start": start, "rank": rank, "events": []})
            lanes[-1]["events"].append(item)
        for cluster in clusters:
            cluster["lanes"].sort(key=lambda lane: lane["rank"])
        yield day, sorted(clusters, key=lambda cluster: cluster["rank"])
