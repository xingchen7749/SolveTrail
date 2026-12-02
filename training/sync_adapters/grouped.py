from dataclasses import replace

from .common import Page, SyncError


def grouped_pages(groups, checkpoint, read_group):
    """Keep completed parent IDs and the current child's cursor across attempts."""
    completed = set(checkpoint.get("completed", ()))
    pending = checkpoint.get("group")
    if pending and pending not in groups:
        raise SyncError("已保存的同步位置暂不可读取。")
    order = [pending, *(group for group in groups if group != pending)] if pending else groups
    for group in order:
        if group in completed:
            continue
        cursor = checkpoint.get("cursor", {}) if group == pending else {}
        for page in read_group(group, groups[group], cursor):
            done = page.done
            if done:
                completed.add(group)
            yield replace(page, done=False, checkpoint={
                "group": "" if done else group, "cursor": page.checkpoint or {}, "completed": sorted(completed),
            })
    yield Page([], 0, {}, True)
