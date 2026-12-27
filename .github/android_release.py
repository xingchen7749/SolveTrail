"""Plan a release from annotated Android tags and stamp only the CI checkout."""

import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path("SolveTrail-Android")
INPUTS = ["SolveTrail-Android/" + p for p in (
    "android", "lib", "assets", "pubspec.yaml", "pubspec.lock", ".metadata"
)] + [":(exclude,icase)*.md", ":(exclude)SolveTrail-Android/android/app/src/test",
     ":(exclude)SolveTrail-Android/android/app/src/androidTest"]
TAG = re.compile(r"android-(\d{4}\.\d{1,2}\.\d{1,2})(?:-([2-9]|[1-9]\d+))?")


def git(*args):
    return subprocess.check_output(["git", *args], encoding="utf-8").strip()


def history():
    versions = {}
    for tag in git("tag", "--list", "android-*").splitlines():
        match = TAG.fullmatch(tag)
        if not match:
            continue
        subject = git("for-each-ref", "--format=%(subject)", "refs/tags/" + tag)
        code = re.fullmatch(r"SolveTrail Android " + re.escape(match[1]) + r" \(([1-9]\d*)\)", subject)
        if code:
            number = int(code[1])
        elif tag == "android-2026.12.27":
            number = 3  # The first signed tag predates build numbers in annotations.
        else:
            raise ValueError(f"Unknown Android tag metadata: {tag}")
        if number in versions or git("cat-file", "-t", "refs/tags/" + tag) != "tag":
            raise ValueError(f"Invalid or duplicate Android build: {tag}")
        versions[number] = tag
    return versions


def plan(today):
    versions = history()
    latest = max(versions)
    previous = versions[latest]
    base = git("rev-parse", "refs/tags/" + previous + "^{commit}")
    head = git("rev-parse", "HEAD")
    if git("merge-base", head, base) != base:
        raise ValueError("Refusing to publish an older or divergent commit")
    if base == head:
        # A failed publish may have left a tag. Reuse only for that exact SHA.
        tag = previous
        code = latest
        if latest - 1 not in versions:
            return None
        base = "refs/tags/" + versions[latest - 1]
    else:
        if not git("diff", "--name-only", base, head, "--", *INPUTS):
            return None
        seq = max((int(m[2] or 1) for t in versions.values()
                   if (m := TAG.fullmatch(t))[1] == today), default=0) + 1
        tag = f"android-{today}" + (f"-{seq}" if seq > 1 else "")
        code = latest + 1
    subjects = git("log", "--no-merges", "--format=%s", f"{base}..{head}", "--", *INPUTS)
    notes = []
    for subject in subjects.splitlines():
        text = " ".join(subject.split()).replace("@", "＠")
        if text:
            notes.append("- " + text[:90])
        if len(notes) == 5:
            break
    return dict(tag=tag, version=TAG.fullmatch(tag)[1], code=code, notes="\n".join(notes))


def replace_one(path, pattern, value):
    text, count = re.subn(pattern, value, path.read_text(encoding="utf-8"), flags=re.MULTILINE)
    if count != 1:
        raise ValueError(f"Unexpected version declaration in {path}")
    path.write_text(text, encoding="utf-8")


def stamp(version, code):
    replace_one(ROOT / "pubspec.yaml", r"^version: [\d.]+\+\d+$", f"version: {version}+{code}")
    gradle = ROOT / "android/app/build.gradle.kts"
    replace_one(gradle, r"^        versionCode = \d+$", f"        versionCode = {code}")
    replace_one(gradle, r'^        versionName = "[\d.]+"$', f'        versionName = "{version}"')


if __name__ == "__main__":
    now = datetime.now(timezone(timedelta(hours=8)))
    release = plan(f"{now.year}.{now.month}.{now.day}")
    if release:
        Path("changes.txt").write_text(release.pop("notes") + "\n", encoding="utf-8")
        stamp(release["version"], release["code"])
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            for key, value in release.items():
                print(f"{key}={value}", file=output)
    else:
        print("No Android package changes since the last release.")
