import re
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .models import Platform


class InputError(ValueError):
    pass


@dataclass(frozen=True)
class ProblemRef:
    platform: str
    key: str
    url: str = ""
    original_url: str = ""


HOSTS = {
    "codeforces.com": Platform.CODEFORCES,
    "www.codeforces.com": Platform.CODEFORCES,
    "atcoder.jp": Platform.ATCODER,
    "luogu.com.cn": Platform.LUOGU,
    "www.luogu.com.cn": Platform.LUOGU,
    "nowcoder.com": Platform.NOWCODER,
    "www.nowcoder.com": Platform.NOWCODER,
    "ac.nowcoder.com": Platform.NOWCODER,
    "leetcode.cn": Platform.LEETCODE_CN,
    "www.leetcode.cn": Platform.LEETCODE_CN,
    "leetcode.com": Platform.LEETCODE,
    "www.leetcode.com": Platform.LEETCODE,
    "qoj.ac": Platform.QOJ,
    "www.qoj.ac": Platform.QOJ,
    "bs.daimayuan.top": Platform.DAIMAYUAN,
    "dashoj.com": Platform.DASHOJ,
    "www.jisuanke.com": Platform.JISUANKE,
    "nanti.jisuanke.com": Platform.JISUANKE,
    "pintia.cn": Platform.PTA,
    "vjudge.net": Platform.VJUDGE,
}
LINK_PATTERNS = {
    Platform.CODEFORCES: (
        r"/(?:contest|gym)/(\d+)/problem/([a-z]\d*|\d+)",
        r"/problemset/problem/(\d+)/([a-z]\d*|\d+)",
        r"/problemsets/acmsguru/problem/999/(\d+)",
    ),
    Platform.ATCODER: (r"/contests/([a-z0-9_-]+)/tasks/([a-z0-9_]+)",),
    Platform.LUOGU: (r"/problem/([a-z][a-z0-9]*)",),
    Platform.NOWCODER: (
        r"/acm/contest/(\d+)/([a-z]\d*)", r"/acm/problem/(\d+)", r"/practice/([a-f0-9]{32})",
    ),
    Platform.LEETCODE_CN: (r"/problems/([a-z0-9-]+)(?:/(?:description|solutions|submissions(?:/\d+)?))?",),
    Platform.LEETCODE: (r"/problems/([a-z0-9-]+)(?:/(?:description|solutions|submissions))?",),
    Platform.QOJ: (r"/(?:contest/\d+/)?problem/(\d+)",),
    Platform.DAIMAYUAN: (r"/p/([a-z0-9_-]+)",),
    Platform.DASHOJ: (r"/p/([a-z0-9_-]+)",),
    Platform.JISUANKE: (r"/problem/([a-z0-9_-]+)", r"/contest/(\d+)/problem/([a-z0-9]+)"),
    Platform.PTA: (r"/problem-sets/(\d+)/exam/problems/type/7",),
    Platform.VJUDGE: (r"/problem/([^/]+)",),
}
KEY_PATTERNS = {
    Platform.ATCODER: r"[a-z0-9]+(?:_[a-z0-9]+)*",
    Platform.LUOGU: r"[A-Z][A-Z0-9]*\d[A-Z0-9]*",
    Platform.NOWCODER: r"(?:\d+:[a-z]\d*|\d+|[a-f0-9]{32})",
    Platform.LEETCODE_CN: r"[a-z0-9]+(?:-[a-z0-9]+)*",
    Platform.LEETCODE: r"[a-z0-9]+(?:-[a-z0-9]+)*",
    Platform.QOJ: r"\d+",
    Platform.DAIMAYUAN: r"[a-z0-9_-]+",
    Platform.DASHOJ: r"[a-z0-9_-]+",
    Platform.JISUANKE: r"(?:[a-z]\d+|\d+-[a-z0-9]+)",
    Platform.PTA: r"\d+-\d+",
    Platform.VJUDGE: r"[\w.+]+-[\w.+:-]+",
}
VJUDGE_OJS = {
    "cf": ("CodeForces", Platform.CODEFORCES), "gym": ("CodeForces", Platform.CODEFORCES),
    "codeforces": ("CodeForces", Platform.CODEFORCES),
    "atcoder": ("AtCoder", Platform.ATCODER),
    "洛谷": ("洛谷", Platform.LUOGU), "luogu": ("洛谷", Platform.LUOGU),
    "牛客": ("牛客", Platform.NOWCODER), "nowcoder": ("牛客", Platform.NOWCODER),
    "计蒜客": ("计蒜客", Platform.JISUANKE), "jisuanke": ("计蒜客", Platform.JISUANKE),
    "代码源": ("代码源", Platform.DAIMAYUAN), "daimayuan": ("代码源", Platform.DAIMAYUAN),
    "qoj": ("QOJ", Platform.QOJ), "qoj.ac": ("QOJ", Platform.QOJ),
    "dashoj": ("DashOJ", Platform.DASHOJ),
    "loj": ("LibreOJ", None), "libreoj": ("LibreOJ", None),
    "aoj": ("Aizu", None), "aizu": ("Aizu", None),
    "hdu": ("HDU", None), "poj": ("POJ", None), "spoj": ("SPOJ", None),
    "uva": ("UVA", None), "cses": ("CSES", None),
}


def normalize_key(platform, raw):
    raw = raw.strip()
    if not raw or len(raw) > 160:
        raise InputError("题目标识无效。")
    if platform == Platform.CODEFORCES:
        custom = re.fullmatch(r"acmsguru:(\d+)", raw, re.IGNORECASE)
        if custom:
            return f"acmsguru:{int(custom[1])}"
        numeric_index = re.fullmatch(r"(\d+)\s*[:/-]\s*(\d+)", raw, re.ASCII)
        if numeric_index:
            return f"{int(numeric_index[1])}:{numeric_index[2]}"
        match = re.fullmatch(r"(\d+)\s*[:/-]?\s*([a-z]\d*)", raw, re.IGNORECASE)
        if not match:
            raise InputError("Codeforces 题号应类似 2269:A 或 2269A。")
        return f"{int(match[1])}:{match[2].upper()}"
    if platform == Platform.VJUDGE:
        if not re.fullmatch(KEY_PATTERNS[platform], raw):
            raise InputError("VJudge 题号应包含原 OJ 和题号。")
        oj, number = raw.split("-", 1)
        name, original = VJUDGE_OJS.get(oj.casefold(), (oj.casefold(), None))
        if original:
            try:
                number = normalize_key(original, number)
                if original == Platform.CODEFORCES and number.split(":", 1)[1][0].isalpha():
                    number = number.replace(":", "")
            except InputError:
                pass
        return f"{name}-{number}"
    key = raw.upper() if platform == Platform.LUOGU else raw.lower()
    if not re.fullmatch(KEY_PATTERNS[platform], key, re.ASCII):
        raise InputError("题目标识与所选平台不匹配。")
    if platform in {Platform.NOWCODER, Platform.QOJ}:
        number, separator, index = key.partition(":")
        if number.isdecimal() and len(number) != 32:
            return f"{int(number)}{separator}{index}"
    return key


def codeforces_url(key, *, gym=None):
    contest, index = key.split(":")
    if contest == "acmsguru":
        return f"https://codeforces.com/problemsets/acmsguru/problem/999/{index}"
    if gym is None:
        gym = int(contest) >= 100000
    section = "gym" if gym else "contest"
    return f"https://codeforces.com/{section}/{contest}/problem/{index}"


def canonical_url(platform, key):
    if platform == Platform.CODEFORCES:
        return codeforces_url(key)
    if platform == Platform.NOWCODER:
        if ":" in key:
            contest, index = key.split(":")
            return f"https://ac.nowcoder.com/acm/contest/{contest}/{index.upper()}"
        if len(key) == 32:
            return f"https://www.nowcoder.com/practice/{key}"
        return f"https://ac.nowcoder.com/acm/problem/{key}"
    if platform == Platform.JISUANKE and key[0].isdigit():
        contest, problem = key.split("-", 1)
        return f"https://www.jisuanke.com/contest/{contest}/problem/{problem.upper()}"
    if platform == Platform.PTA:
        problem_set, problem = key.split("-", 1)
        return f"https://pintia.cn/problem-sets/{problem_set}/exam/problems/type/7?problemSetProblemId={problem}"
    if platform in {Platform.DAIMAYUAN, Platform.DASHOJ, Platform.JISUANKE} and key[:1] in {"p", "t"}:
        key = key.upper()
    bases = {
        Platform.LUOGU: "https://www.luogu.com.cn/problem/",
        Platform.LEETCODE_CN: "https://leetcode.cn/problems/",
        Platform.LEETCODE: "https://leetcode.com/problems/",
        Platform.QOJ: "https://qoj.ac/problem/",
        Platform.DAIMAYUAN: "https://bs.daimayuan.top/p/",
        Platform.DASHOJ: "https://dashoj.com/p/",
        Platform.JISUANKE: "https://www.jisuanke.com/problem/",
        Platform.VJUDGE: "https://vjudge.net/problem/",
    }
    return f"{bases[platform]}{quote(key, safe='-_.+')}" if platform in bases else ""


def vjudge_original(ref):
    name, number = ref.key.split("-", 1)
    _, platform = VJUDGE_OJS.get(name.casefold(), (None, None))
    if not platform:
        return None
    try:
        key = normalize_key(platform, number)
    except InputError:
        return None
    return ProblemRef(platform, key, canonical_url(platform, key))


def from_url(raw):
    raw = raw.strip()
    if len(raw) > 1000 or any(char.isspace() or ord(char) < 32 for char in raw):
        raise InputError("题目链接无效。")
    try:
        parts = urlsplit(raw)
        platform = HOSTS.get(parts.hostname)
        valid = parts.scheme in {"http", "https"} and not (
            parts.username is not None or parts.password is not None or parts.port is not None
        )
    except ValueError as error:
        raise InputError("题目链接无效。") from error
    if not valid or not platform:
        raise InputError("请输入支持平台的完整题目链接。")
    path = unquote(parts.path).rstrip("/")
    for pattern in LINK_PATTERNS[platform]:
        match = re.fullmatch(pattern, path, re.IGNORECASE | re.ASCII)
        if match:
            break
    else:
        raise InputError("无法从链接识别站内题号。")
    if platform == Platform.ATCODER:
        key = normalize_key(platform, match[2])
        url = f"https://atcoder.jp/contests/{match[1].lower()}/tasks/{key}"
    elif platform == Platform.CODEFORCES and path.lower().startswith("/problemsets/"):
        key = normalize_key(platform, f"acmsguru:{match[1]}")
        url = codeforces_url(key)
    elif platform == Platform.PTA:
        values = parse_qs(parts.query).get("problemSetProblemId", [])
        if len(values) != 1:
            raise InputError("PTA 链接缺少题集内题号。")
        key = normalize_key(platform, f"{match[1]}-{values[0]}")
        url = canonical_url(platform, key)
    elif platform == Platform.VJUDGE:
        raw = match[1]
        key = normalize_key(platform, raw)
        url = canonical_url(platform, key if raw.split("-", 1)[0].casefold() in VJUDGE_OJS else raw)
    else:
        separator = "-" if platform in {Platform.JISUANKE, Platform.PTA} else ":"
        key = normalize_key(platform, separator.join(match.groups()))
        url = canonical_url(platform, key)
        if platform == Platform.CODEFORCES:
            url = codeforces_url(key, gym=path.lower().startswith("/gym/"))
    return ProblemRef(platform, key, url, raw)


def resolve_problem(platform="", key="", url=""):
    platform = platform.strip().lower()
    if platform and platform not in Platform.values:
        raise InputError("平台名称无效。")
    if url.strip():
        ref = from_url(url)
        if platform and platform != ref.platform:
            raise InputError("题目链接与所选平台不匹配。")
        if key.strip() and normalize_key(ref.platform, key) != ref.key:
            raise InputError("题号与链接指向不同的题目。")
        return ref
    if not platform or not key.strip():
        raise InputError("请填写题目链接，或提供平台与题号。")
    key = normalize_key(platform, key)
    return ProblemRef(platform, key, canonical_url(platform, key))


def normalize_handle(platform, raw):
    handle = raw.strip()
    if not handle or len(handle) > 100 or any(char.isspace() or ord(char) < 32 for char in handle):
        raise InputError("请输入有效的 OJ 账号。")
    if platform == Platform.CODEFORCES and not re.fullmatch(r"[a-zA-Z0-9_.-]+", handle):
        raise InputError("Codeforces 账号可包含字母、数字、下划线、句点和连字符。")
    if platform == Platform.PTA and not re.fullmatch(r"[1-9][0-9]{0,24}", handle):
        raise InputError("PTA 需要数字用户 ID。")
    if platform == Platform.VJUDGE and not re.fullmatch(r"[a-zA-Z0-9_-]+", handle):
        raise InputError("请输入 VJudge 用户名。")
    handle_key = handle.lower() if platform in {Platform.CODEFORCES, Platform.VJUDGE} else handle
    return handle, handle_key
