from unittest.mock import patch

from django.test import SimpleTestCase

from training.platforms import InputError, from_url, resolve_problem
from training.sync_adapters.codeforces import CodeforcesClient
from training.sync_adapters.common import SyncError


class PlatformTests(SimpleTestCase):
    def test_normalizes_supported_links(self):
        examples = [
            ("https://codeforces.com/problemset/problem/2269/a", "codeforces", "2269:A"),
            ("https://codeforces.com/gym/105979/problem/C1", "codeforces", "105979:C1"),
            ("https://codeforces.com/contest/921/problem/01", "codeforces", "921:01"),
            ("https://atcoder.jp/contests/abc001/tasks/abc001_1?lang=en", "atcoder", "abc001_1"),
            ("https://atcoder.jp/contests/joi2011ho/tasks/joi2011ho1", "atcoder", "joi2011ho1"),
            ("https://www.luogu.com.cn/problem/p1001", "luogu", "P1001"),
            ("https://ac.nowcoder.com/acm/contest/1123/A", "nowcoder", "1123:a"),
            ("https://ac.nowcoder.com/acm/problem/15553", "nowcoder", "15553"),
            ("https://leetcode.cn/problems/two-sum/description/", "leetcode-cn", "two-sum"),
            ("https://leetcode.com/problems/two-sum/", "leetcode", "two-sum"),
            ("https://qoj.ac/problem/23602", "qoj", "23602"),
        ]
        for link, platform, key in examples:
            with self.subTest(link=link):
                ref = from_url(link)
                self.assertEqual((ref.platform, ref.key, ref.original_url), (platform, key, link))
                self.assertEqual(from_url(ref.url).key, key)

    def test_rejects_other_hosts_and_mismatched_key(self):
        for link in ("https://codeforces.com.example.org/contest/1/problem/A",
                     "https://user@codeforces.com/contest/1/problem/A", "javascript:alert(1)"):
            with self.subTest(link=link), self.assertRaises(InputError):
                from_url(link)
        with self.assertRaises(InputError):
            resolve_problem("leetcode", "two-sum", "https://leetcode.cn/problems/two-sum/")
        with self.assertRaises(InputError):
            resolve_problem("codeforces", "2269B", "https://codeforces.com/contest/2269/problem/A")

    @patch("training.sync_adapters.codeforces.urlopen")
    @patch("training.sync_adapters.codeforces.time.sleep")
    @patch("training.sync_adapters.codeforces.time.monotonic", side_effect=[10.0, 10.0, 11.0, 12.1])
    def test_rate_limit_and_error_mapping(self, clock, sleep, open_url):
        body = open_url.return_value.__enter__.return_value
        body.read.side_effect = [b'{"status":"OK","result":[]}', b'{"status":"OK","result":[]}']
        client = CodeforcesClient()
        self.assertEqual(client.submissions("sample", 1, 500), [])
        self.assertEqual(client.submissions("sample", 500, 500), [])
        self.assertAlmostEqual(sleep.call_args.args[0], 1.1)
        with self.assertRaisesMessage(SyncError, "过于频繁"):
            client.read_response({"status": "FAILED", "comment": "Call limit exceeded"})
        with self.assertRaisesMessage(SyncError, "未找到"):
            client.read_response({"status": "FAILED", "comment": "handle not found"})
