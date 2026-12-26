from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone

from training.credentials import numeric_uid
from training.platforms import InputError
from training.services.archive import build_entry

CHINA_TIME = timezone(timedelta(hours=8))


class SyncError(RuntimeError):
    def __init__(self, message, *, retryable=False):
        super().__init__(message)
        self.retryable = retryable


@dataclass
class Page:
    items: list
    fetched: int
    checkpoint: dict | None = None
    done: bool = False
    skipped: int = 0


def parse_page(rows, parse, checkpoint=None, done=False, *, replayed=()):
    items = []
    skipped = 0
    for index, row in enumerate([*rows, *replayed]):
        try:
            item = parse(row)
        except (InputError, KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError):
            skipped += int(index < len(rows))
            continue
        items.append(item)
    return Page(items, len(rows), checkpoint, done, skipped)


def response_rows(value):
    if not isinstance(value, list):
        raise SyncError("平台提交列表格式有变化。")
    return value


def nested(value, *keys):
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def positive_id(value):
    if type(value) not in (str, int):
        raise ValueError("invalid identifier")
    return numeric_uid(str(value))


def timestamp(value):
    if type(value) not in (str, int, float):
        raise ValueError("invalid timestamp")
    if isinstance(value, str) and not value.isdecimal():
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=CHINA_TIME)
    seconds = int(value)
    if seconds <= 0:
        raise ValueError("invalid timestamp")
    return datetime.fromtimestamp(seconds / 1000 if seconds >= 10**12 else seconds, tz=UTC)


def submission(platform, handle, key, external_id, verdict, when, *, title="", url="", alias=None):
    return build_entry(
        platform=platform, handle=handle, key=key, verdict=verdict, external_id=external_id,
        submitted_at=timestamp(when).isoformat(), title=title if isinstance(title, str) else "", url=url,
    ), alias


def numbered_pages(read, checkpoint, *, first=1, step=1, key=lambda row: str(row["id"])):
    checkpoint = checkpoint or {}
    page = checkpoint.get("position", first)
    stored_ids = set(checkpoint.get("ids", ()))
    previous = None
    while True:
        rows, more = read(page)
        try:
            ids = [key(row) for row in rows]
        except (KeyError, TypeError, IndexError, ValueError):
            raise SyncError("平台提交标识格式有变化。") from None
        if stored_ids and page != first and stored_ids.isdisjoint(ids):
            # Restart this source if the resumed page no longer overlaps its last committed page.
            page, stored_ids = first, set()
            continue
        if ids and ids == previous:
            raise SyncError("平台重复返回同一页，请稍后重试。")
        if not rows and more:
            raise SyncError("平台分页状态异常，请稍后重试。")
        known = stored_ids | set(previous or ())
        new_rows = [row for row, row_id in zip(rows, ids) if row_id not in known]
        replayed = [row for row, row_id in zip(rows, ids) if row_id in stored_ids]
        state = {"position": page, "ids": ids}
        yield new_rows, state, not more, replayed
        if not more:
            return
        stored_ids = set()
        previous = ids
        page += step


def dated_pages(read, parse, checkpoint, cutoff, **pagination):
    for rows, state, done, replayed in numbered_pages(read, checkpoint, **pagination):
        page = parse_page(rows, parse, state, done, replayed=replayed)
        if cutoff and rows and len(page.items) == len(rows) + len(replayed):
            if all(entry.submitted_at and datetime.fromisoformat(entry.submitted_at).timestamp() < cutoff
                   for entry, _ in page.items):
                page.done = True
                yield page
                return
        yield page


def contest_event(when, name, key=None):
    if not isinstance(name, str) or not name.strip():
        raise SyncError("平台比赛资料格式有变化。")
    return {"time": int(timestamp(when).timestamp()), "name": name, "key": str(key or "")}


def rating_event(when, name, rating, key=None, previous=None):
    if isinstance(rating, bool):
        raise SyncError("平台比赛资料格式有变化。")
    event = contest_event(when, name, key)
    event["rating"] = round(float(rating))
    if previous is not None:
        event["previous"] = round(float(previous))
    return event


def rating_summary(events):
    history = sorted(events, key=lambda event: event["time"], reverse=True)
    return {
        "rating": history[0]["rating"] if history else None,
        "max_rating": max((row["rating"] for row in history), default=None),
        "contests": len(history),
        "history": history,
    }
