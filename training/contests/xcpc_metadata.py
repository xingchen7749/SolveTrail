import re
from collections import defaultdict
from urllib.parse import urlsplit

from training.contests.catalog_sources import LARGE_RESPONSE
from training.models import Contest, Platform, ProblemMetadata
from training.sync_adapters.common import SyncError, nested, response_rows

RAW = "https://raw.githubusercontent.com"
GITHUB_API = "https://api.github.com"
RANKLAND = "https://rl.algoux.cn"
XCPCRATING = "https://cdn.jsdelivr.net/gh/Hei-MaoM/xcpcrating@main/data"
XCPCIO_INDEX = f"{GITHUB_API}/repos/xcpcio/board-data/git/trees/main?recursive=1"
RANK_INDEX = f"{RANKLAND}/api/v2/public/contests"
BOARD_LIMIT = 8
RANK_FILE_ORIGINS = {RANKLAND, "https://cdn.algoux.cn", RAW}


def external(request, url, allowed, *, text=False):
    return request(url, limits=(2, allowed), max_bytes=LARGE_RESPONSE, text=text)


def mapping(payload):
    rows = nested(payload, "problems")
    if not isinstance(rows, dict):
        raise SyncError("xcpcrating 数据格式有变化。")
    result = {}
    for identity, row in rows.items():
        target = nested(row, "canonicalId")
        if not isinstance(target, str) or not re.fullmatch(r"qoj:[0-9]+", target):
            continue
        event, separator, label = identity.rpartition(":")
        if not separator or not label or not event:
            continue
        key = target[4:]
        item = (event, str(row.get("alias") or label).upper(), row.get("detailTags") or [])
        if key in result and result[key][:2] != item[:2]:
            result[key] = ("", "", item[2])
        else:
            result[key] = item
    return result


def normalized(value):
    return "".join(char for char in value.casefold() if char.isalnum())


def rank_index(request):
    data = external(request, RANK_INDEX, {RANKLAND})
    result = []
    for row in response_rows(nested(data, "data", "contests")):
        if not row.get("srkFileID"):
            continue
        title = row.get("title")
        names = list(map(str, title.values())) if isinstance(title, dict) else [str(title or "")]
        result.append({"source": "RankLand", "key": str(row.get("uk") or ""), "id": str(row["srkFileID"]),
                       "titles": [str(row.get("name") or ""), *names]})
    return result


def xcpc_index(request):
    data = external(request, XCPCIO_INDEX, {GITHUB_API})
    result = []
    for row in response_rows(nested(data, "tree")):
        path = row.get("path", "")
        if not re.fullmatch(r"data/[a-zA-Z0-9._/-]+/config\.json", path) or ".." in path.split("/"):
            continue
        directory = path.rsplit("/", 1)[0]
        parts = directory.split("/")
        names = [parts[-1], "".join(parts[1:])]
        match = re.search(r"/(icpc|ccpc)/(\d+)(?:st|nd|rd|th)/", path)
        if match:
            year = int(match[2]) + (1975 if match[1] == "icpc" else 2014)
            names.append(f"{match[1]}{year}{parts[-1]}")
        result.append({"source": "XCPCIO", "key": directory, "titles": names})
    return result


def matching_board(event, title, boards):
    identity = {normalized(event.rsplit("/", 1)[-1]), normalized(title)}
    identity.discard("")
    candidates = []
    for board in boards:
        identifiers = {normalized(name) for name in [board["key"], *board["titles"]]}
        if identifiers & identity:
            candidates.append(board)
    return candidates[0] if len(candidates) == 1 else None


def rank_stats(request, board):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", board["id"]):
        return {}
    metadata = external(request, f"{RANKLAND}/api/v2/public/files/{board['id']}", {RANKLAND})
    url = nested(metadata, "data", "url")
    if not isinstance(url, str):
        return {}
    parts = urlsplit(url)
    if f"{parts.scheme}://{parts.netloc}" not in RANK_FILE_ORIGINS:
        return {}
    data = external(request, url, RANK_FILE_ORIGINS)
    teams = len(response_rows(nested(data, "rows")))
    return {str(row["alias"]).upper(): (row["statistics"]["accepted"], teams)
            for row in response_rows(nested(data, "problems"))
            if type(nested(row, "statistics", "accepted")) is int}


def value_rows(data):
    return list(data.values()) if isinstance(data, dict) else response_rows(data)


def xcpc_stats(request, board):
    root = f"{RAW}/xcpcio/board-data/main/{board['key']}"
    config = external(request, f"{root}/config.json", {RAW})
    teams = value_rows(external(request, f"{root}/team.json", {RAW}))
    runs = response_rows(external(request, f"{root}/run.json", {RAW}))
    official = [row for row in teams if row.get("official") or "official" in (row.get("group") or [])]
    eligible = {str(row["team_id"]) for row in (official or teams)}
    accepted = defaultdict(set)
    for row in runs:
        team = str(row["team_id"])
        if team in eligible and str(row["status"]).casefold() in {"accepted", "correct"}:
            accepted[str(row["problem_id"])].add(team)
    return {str(row["label"]).upper(): (len(accepted[str(row["id"])]), len(eligible))
            for row in response_rows(nested(config, "problems"))}


def tier(accepted, total):
    if not 0 <= accepted <= total or not total:
        return ""
    percentage = accepted * 100 / total
    if percentage <= 10:
        return "金"
    if percentage <= 30:
        return "银"
    if percentage <= 60:
        return "铜"
    return "铁"


def qoj_updates(problems, request):
    by_key = {problem.key: problem.pk for problem in problems}
    types, catalog = {}, {}
    errors = 0
    for name in ("problem-catalog.json", "problem-types/2023-present-all-qoj-v2.json"):
        try:
            rows = mapping(external(request, f"{XCPCRATING}/{name}", {"https://cdn.jsdelivr.net"}))
        except SyncError:
            errors += 1
            continue
        if name == "problem-catalog.json":
            catalog = rows
        else:
            types = rows
    refs = {**types, **catalog}
    updates = []
    for key, (event, label, tags) in types.items():
        if key in by_key:
            event, label, _ = refs[key]
            updates.append(ProblemMetadata(problem_id=by_key[key], source="xcpcrating",
                                            tags=[tag for tag in tags if isinstance(tag, str)],
                                            evidence={"event": event, "label": label}))
    for key, (event, label, _) in catalog.items():
        if key in by_key and key not in types:
            updates.append(ProblemMetadata(problem_id=by_key[key], source="xcpcrating",
                                            evidence={"event": event, "label": label}))
    contest_links = defaultdict(list)
    for contest in Contest.objects.filter(platform=Platform.QOJ, account__isnull=True).prefetch_related("tasks"):
        tasks = list(contest.tasks.all())
        labels = {task.label.upper() for task in tasks}
        if not tasks or len(labels) != len(tasks):
            continue
        for task in tasks:
            contest_links[task.problem_id].append((contest.title, task.label.upper(), labels))
    known = set(ProblemMetadata.objects.filter(problem__platform=Platform.QOJ,
        source__in=["RankLand", "XCPCIO"]).exclude(difficulty="").values_list("problem_id", flat=True))
    candidates = [(key, pk) for key, pk in by_key.items() if pk not in known and (key in refs or pk in contest_links)]
    if not candidates:
        if errors == 2:
            raise SyncError("xcpcrating 暂不可读取。")
        return updates
    indexes = {}
    for source, load in (("XCPCIO", xcpc_index), ("RankLand", rank_index)):
        try:
            indexes[source] = load(request)
        except (SyncError, AttributeError, TypeError, KeyError):
            indexes[source] = []
    cache = {}
    for key, pk in candidates:
        event, label, _ = refs.get(key, ("", "", []))
        fallback = contest_links[pk]
        title, fallback_label, labels = fallback[0] if len(fallback) == 1 else ("", "", set())
        for provider, load in (("XCPCIO", xcpc_stats), ("RankLand", rank_stats)):
            board = matching_board(event, title, indexes[provider])
            if not board:
                continue
            identity = (provider, board.get("id", board["key"]))
            if identity not in cache:
                if len(cache) >= BOARD_LIMIT:
                    continue
                try:
                    cache[identity] = load(request, board)
                except (SyncError, AttributeError, TypeError, KeyError, ValueError):
                    cache[identity] = {}
            stats = cache[identity]
            mapped = bool(event and matching_board(event, "", [board]))
            selected = label if mapped else fallback_label
            if not selected or selected not in stats or (not mapped and labels != stats.keys()):
                continue
            accepted, total = stats[selected]
            if rating := tier(accepted, total):
                updates.append(ProblemMetadata(problem_id=pk, source=provider, difficulty=rating, scale="XCPC 榜单估算",
                                               evidence={"accepted": accepted, "total": total, "label": selected}))
                break
    if not updates and errors == 2 and not any(indexes.values()):
        raise SyncError("XCPC 题型与榜单来源暂不可读取。")
    return updates
