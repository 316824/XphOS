"""Verify worker-local adapters and GET-specific retry/timeout policy."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from http_sessions import create_session, TimedGetAdapter


class SessionFactoryTests(unittest.TestCase):
    def test_headers_proxy_and_adapters_are_independent(self):
        with create_session(user_agent='tester', timeout=(3, 7),
                            proxies={'https': 'http://127.0.0.1:32100'}) as first, \
             create_session(user_agent='different', adapter_retries=0) as second:
            self.assertEqual(first.headers['User-Agent'], 'tester')
            self.assertEqual(second.headers['User-Agent'], 'different')
            self.assertEqual(first.proxies['https'], 'http://127.0.0.1:32100')
            self.assertNotIn('https', second.proxies)
            self.assertTrue(first.verify)
            adapter = first.get_adapter('https://source.invalid/')
            self.assertIsInstance(adapter, TimedGetAdapter)
            self.assertIsNot(adapter, second.get_adapter('https://source.invalid/'))
            self.assertEqual(adapter.get_retry.connect, 1)
            self.assertEqual(adapter.get_retry.read, 0)
            self.assertEqual(second.get_adapter('https://source.invalid/').get_retry.total, 0)
            with patch('requests.adapters.HTTPAdapter.send') as send:
                adapter.send(requests.Request('GET', 'https://source.invalid/').prepare())
                self.assertEqual(send.call_args.kwargs['timeout'], (3, 7))
                self.assertEqual(adapter.max_retries.allowed_methods, {'GET', 'HEAD'})
                adapter.send(requests.Request('POST', 'https://source.invalid/').prepare(), timeout=5)
                self.assertEqual(send.call_args.kwargs['timeout'], 5)
                self.assertEqual(adapter.max_retries.total, 0)


if __name__ == '__main__':
    unittest.main()
