import hashlib
from io import BytesIO
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from django.test import SimpleTestCase

from training.models import Platform
from training.sync_adapters.codeforces import sign_codeforces
from training.sync_adapters.common import SyncError
from training.sync_adapters.transport import (
    LEETCODE, LEETCODE_GLOBAL, QOJ, QojContestLoginRequired, WebSyncClient,
)


class SyncTransportTests(SimpleTestCase):
    def test_qoj_contest_distinguishes_same_origin_login_from_other_redirects(self):
        client = WebSyncClient()
        url = f"{QOJ}/contest/845"
        with patch.object(client.opener, "open") as send, patch("training.sync_adapters.transport.time.sleep"):
            for target in ("/login?redirect=%2Fcontest%2F845", f"{QOJ}/login"):
                send.side_effect = HTTPError(url, 302, "Found", {"Location": target}, BytesIO())
                with self.assertRaises(QojContestLoginRequired):
                    client.request(Platform.QOJ, url, before_request=Mock(), text=True)
            for target in ("https://another.example/login", "/contest/7", "/login-again"):
                send.side_effect = HTTPError(url, 302, "Found", {"Location": target}, BytesIO())
                with self.assertRaises(SyncError) as result:
                    client.request(Platform.QOJ, url, before_request=Mock(), text=True)
                self.assertNotIsInstance(result.exception, QojContestLoginRequired)
            self.assertEqual(send.call_count, 5)

    def test_new_sessions_are_only_sent_to_their_platform_origin(self):
        client = WebSyncClient()
        session = Mock(cookie="fake-cookie=value")
        before = Mock()
        with patch.object(client.opener, "open") as send, patch("training.sync_adapters.transport.time.sleep"):
            for platform, url in (
                (Platform.QOJ, f"{LEETCODE_GLOBAL}/graphql/"),
                (Platform.LEETCODE, f"{LEETCODE}/graphql"),
                (Platform.LEETCODE_CN, f"{LEETCODE_GLOBAL}/graphql/"),
                (Platform.LEETCODE, f"{QOJ}/submissions"),
            ):
                with self.subTest(platform=platform, url=url), self.assertRaisesMessage(SyncError, "地址不受支持"):
                    client.request(platform, url, session=session, before_request=before)
            send.assert_not_called()
            for platform, url in ((Platform.QOJ, f"{QOJ}/submissions"), (Platform.LEETCODE, f"{LEETCODE_GLOBAL}/graphql/")):
                response = send.return_value.__enter__.return_value
                response.read.return_value = b"{}"
                self.assertEqual(client.request(platform, url, session=session, before_request=before), {})
                self.assertEqual(send.call_args.args[0].get_header("Cookie"), session.cookie)

    def test_codeforces_signature_matches_official_query_order(self):
        sign_input = "123456/user.status?apiKey=example-key&count=2&from=1&handle=alice&time=1000000000#example-secret"
        expected = "123456" + hashlib.sha512(sign_input.encode()).hexdigest()
        query = sign_codeforces(
            {"handle": "alice", "from": 1, "count": 2},
            {"api_key": "example-key", "api_secret": "example-secret"}, now=1000000000, prefix="123456",
        )
        self.assertEqual(parse_qs(query)["apiSig"], [expected])
        self.assertNotIn("example-secret", query)

    def test_rate_limit_and_redirect_are_sanitized_and_hosts_restricted(self):
        client = WebSyncClient()
        session = Mock()
        session.cookie = "LEETCODE_SESSION=sample-fake-secret"
        before = Mock()
        with patch.object(client.opener, "open") as send, patch("training.sync_adapters.transport.time.sleep"):
            for status, reason in [(429, "请求过于频繁"), (302, "更新登录会话")]:
                with self.subTest(status=status):
                    send.side_effect = HTTPError(
                        f"{LEETCODE}/graphql", status, "do not expose upstream error", {}, BytesIO(),
                    )
                    with self.assertRaisesMessage(SyncError, reason):
                        client.request(Platform.LEETCODE_CN, f"{LEETCODE}/graphql",
                                       session=session, before_request=before)
            with self.assertRaisesMessage(SyncError, "地址不受支持"):
                client.request(Platform.LEETCODE_CN, "https://example.com/", session=session, before_request=before)
            self.assertEqual(send.call_count, 2)
