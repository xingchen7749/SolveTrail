import json
from unittest.mock import Mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from training.credentials import encrypt_session
from training.services.archive import get_account
from training.services.sync import claim_next, enqueue, run_job
from .helpers import KEY


STAMP = 1767225600
UUID = "abc123abc123abc123abc123abc123ab"


def atcoder_row(submission_id, seconds=0, verdict="AC"):
    return {
        "id": submission_id, "epoch_second": STAMP + seconds, "result": verdict,
        "problem_id": "abc001_1", "contest_id": "abc001",
    }


def luogu_row(submission_id, status=12, uid=72):
    return {"id": submission_id, "status": status, "submitTime": STAMP, "user": {"uid": uid},
            "problem": {"pid": "P1001", "title": "示例题"}}


def luogu_list(*rows):
    return {"code": 200, "data": {"records": {"result": list(rows)}}}


def luogu_public(*passed, uid=72):
    return json.dumps(luogu_public_payload(*passed, uid=uid))


def luogu_public_payload(*passed, uid=72):
    return {"status": 200, "data": {"user": {"uid": uid}, "passed": list(passed)}}


def leetcode_list(*ids, more=False):
    return {"data": {"submissionList": {"hasNext": more, "submissions": [
        {"id": str(value), "title": "示例题", "statusDisplay": "Accepted", "timestamp": str(STAMP),
         "url": f"/problems/two-sum/submissions/{value}/"} for value in ids
    ]}}}


def qoj_row(problem=42, user="alice", result="AC ✓", submission_id="1001", stamp="2026-01-01 08:00:00"):
    link = f'<a href="/submission/{submission_id}">#{submission_id}</a>' if submission_id else ""
    return (
        f'<tr><td>{link}</td><td><a href="/contest/9/problem/{problem}">示例题</a></td>'
        f'<td><span class="uoj-username" data-nickname="{user}">{user}</span><sup>#</sup></td>'
        f'<td>{result}</td><td>{stamp}</td></tr>'
    )


def qoj_table(*rows, next_page=False):
    header = "<tr><th>ID</th><th>题目</th><th>提交者</th><th>得分</th><th>提交时间</th></tr>"
    pagination = '<a href="/submissions?page=2">下一页</a>' if next_page else ""
    return f'<table><tr><td>无关表格</td></tr></table><table>{header}{"".join(rows)}</table>{pagination}'


def practice_page(*ids):
    rows = "".join(
        f'<tr><td>{value}</td><td><a href="/acm/problem/52">示例题</a></td><td>答案正确</td>'
        "<td></td><td></td><td></td><td></td><td></td><td>2026-01-01 08:00:00</td></tr>"
        for value in ids
    )
    return f"<table><tr><th>运行ID</th><th>提交时间</th></tr>{rows}</table>"


def nowcoder_reply(**data):
    return {"code": 0, "data": data}


@override_settings(SOLVETRAIL_CREDENTIAL_KEY=KEY)
class PlatformSyncCase(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="test-owner")
        self.client.force_login(self.owner)

    def account(self, platform, handle, **cookies):
        account, _ = get_account(self.owner, platform, handle)
        if cookies:
            account.encrypted_session = encrypt_session(account, cookies)
            account.save(update_fields=["encrypted_session"])
        return account

    def run_sync(self, account, *responses):
        job, _ = enqueue(account)
        client = Mock()
        client.request.side_effect = responses[0] if len(responses) == 1 and callable(responses[0]) else responses
        claimed = claim_next()
        self.assertEqual(claimed.pk, job.pk)
        run_job(claimed, client)
        job.refresh_from_db()
        return job, client
