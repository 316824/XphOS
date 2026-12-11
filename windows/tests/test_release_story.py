"""Offline acceptance evidence for diary dates, bounded requests and responsiveness."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QCoreApplication, QTimer
from PySide6.QtWidgets import QApplication
import requests
import release_story as story


def release(tag, day, *, body='## 日记\n\n这一卷有新的故事。', **extra):
    value = dict(tag_name=tag, name='XphOS ' + tag, body=body,
        published_at=f'2026-11-{day:02}T12:00:00Z', draft=False, prerelease=False,
        html_url='https://github.com/316824/XphOS/releases/tag/' + tag, assets=[])
    value.update(extra)
    return value


class Response:
    def __init__(self, value=None, *, text=None, status=200, headers=None, chunks=None):
        self.status_code = status
        self.headers = headers or {'Content-Type': 'application/json' if text is None else 'text/plain'}
        self.body = text.encode('utf-8') if text is not None else json.dumps(value, ensure_ascii=False).encode('utf-8')
        self.chunks = chunks
        self.closed = False

    def iter_content(self, **_):
        yield from self.chunks if self.chunks is not None else [self.body]

    def close(self):
        self.closed = True


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xphos_diary_test_')
        self.root = Path(self.temp.name)
        self.now = [100000.0]
        self.http = Mock()
        self.network_guard = patch('requests.sessions.Session.request',
            side_effect=AssertionError('Diary tests must remain offline'))
        self.network_guard.start()
        self.addCleanup(self.network_guard.stop)
        self.addCleanup(self.temp.cleanup)

    def service(self):
        return story.ReleaseStoryService(self.root, http_get=self.http, clock=lambda: self.now[0])

    def test_episodes_follow_publication_dates_not_tag_semver_and_filter_platforms(self):
        self.http.return_value = Response([
            release('v9.0', 1), release('v1.5', 2), release('v1.4-rollback', 3),
            release('v1.6', 4), release('Android-v99.0.0', 5),
            release('v2.0-beta.1', 6, prerelease=True), release('v3.0', 7, draft=True)])
        service = self.service()
        catalog = service.refresh_catalog('Windows-v1.5')
        self.assertTrue(catalog.known_anchor)
        self.assertEqual(catalog.behind_count, 2)
        self.assertEqual([item.tag for item in catalog.releases], ['v1.4-rollback', 'v1.6'])
        self.assertEqual(catalog.latest.tag, 'v1.6')
        prereleases = service.cached_catalog('v1.5', include_prerelease=True)
        self.assertEqual(prereleases.behind_count, 3)
        self.assertEqual(prereleases.latest.tag, 'v2.0-beta.1')
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(self.http.call_args.args, (story.INDEX_API,))
        self.assertFalse(self.http.call_args.kwargs['allow_redirects'])
        self.assertNotIn('Authorization', self.http.call_args.kwargs['headers'])

    def test_unknown_current_tag_does_not_invent_a_behind_count(self):
        self.http.return_value = Response([release('v1.4', 1), release('v1.6', 3)])
        catalog = self.service().refresh_catalog('v1.5')
        self.assertFalse(catalog.known_anchor)
        self.assertIsNone(catalog.behind_count)
        self.assertEqual(catalog.releases, ())
        self.assertEqual(len(catalog.available), 2)

    def test_twenty_opens_and_a_process_restart_reuse_six_hour_disk_cache(self):
        self.http.return_value = Response([release('v1.5', 1), release('v1.6', 3)])
        service = self.service()
        for _ in range(20):
            self.assertEqual(service.refresh_catalog('v1.5').behind_count, 1)
        self.assertEqual(self.http.call_count, 1)
        reopened = self.service()
        self.assertEqual(reopened.refresh_catalog('v1.5').behind_count, 1)
        self.assertEqual(self.http.call_count, 1)
        self.now[0] += story.CACHE_TTL + 1
        reopened.refresh_catalog('v1.5')
        self.assertEqual(self.http.call_count, 2)

    def test_stale_index_survives_offline_refresh_and_failure_has_bounded_backoff(self):
        self.http.return_value = Response([release('v1.5', 1), release('v1.6', 3)])
        service = self.service(); service.refresh_catalog('v1.5')
        self.now[0] += story.CACHE_TTL + 1
        self.http.side_effect = requests.ConnectionError('offline fixture')
        for _ in range(20):
            catalog = service.refresh_catalog('v1.5')
            self.assertTrue(catalog.offline)
            self.assertTrue(catalog.stale)
            self.assertEqual(catalog.behind_count, 1)
        self.assertEqual(self.http.call_count, 2)

    def test_release_body_and_latest_seed_need_no_readme_request(self):
        service = self.service()
        current = story._release(release('v1.6', 3))
        self.assertEqual(service.load_page(current).source, 'release')
        empty = story._release(release('v1.7', 4, body=''))
        service.seed_latest(dict(tag_name='v1.7', body='Already retrieved release notes'))
        self.assertEqual(service.load_page(empty).body, 'Already retrieved release notes')
        self.http.assert_not_called()

    def test_jsdelivr_failure_falls_back_to_raw_then_reuses_disk(self):
        failed = Response(status=503)
        succeeded = Response(text='# 原始日记')
        self.http.side_effect = [failed, succeeded]
        service = self.service(); item = story._release(release('v1.6', 3, body=''))
        page = service.load_page(item)
        self.assertEqual(page.body, '# 原始日记')
        self.assertFalse(page.offline)
        self.assertIn('cdn.jsdelivr.net', self.http.call_args_list[0].args[0])
        self.assertIn('raw.githubusercontent.com', self.http.call_args_list[1].args[0])
        self.assertTrue(failed.closed and succeeded.closed)
        reopened = self.service()
        self.assertEqual(reopened.load_page(item).body, '# 原始日记')
        self.assertEqual(self.http.call_count, 2)

    def test_both_readme_sources_fail_then_offline_cache_or_local_empty_diary(self):
        self.http.return_value = Response(text='# 曾经读过的日记')
        service = self.service(); item = story._release(release('v1.6', 3, body=''))
        service.load_page(item)
        self.now[0] += story.CACHE_TTL + 1
        self.http.side_effect = requests.Timeout('offline fixture')
        cached = service.load_page(item)
        self.assertTrue(cached.offline)
        self.assertEqual(cached.body, '# 曾经读过的日记')
        blank = story._release(release('v1.7', 4, body=''))
        page = service.load_page(blank)
        self.assertTrue(page.offline)
        self.assertEqual(page.body, story.EMPTY_DIARY)
        calls = self.http.call_count
        for _ in range(20): service.load_page(blank)
        self.assertEqual(self.http.call_count, calls)

    def test_index_refuses_wrong_id_remote_hosts_html_oversized_and_invalid_dates(self):
        redirects = [
            'https://api.github.com/repositories/1439447593/releases?per_page=100',
            'https://api.github.com/repos/other/XphOS/releases?per_page=100',
            'https://api.github.com.evil.test/repositories/1439447592/releases?per_page=100',
            'http://api.github.com/repositories/1439447592/releases?per_page=100',
            story.INDEX_API + '&page=2', '\nhttps://api.github.com/repos/316824/XphOS/releases?per_page=100']
        for index, target in enumerate(redirects):
            with self.subTest(target=target):
                self.http.reset_mock()
                response = Response(status=302, headers={'Location': target})
                self.http.return_value = response
                service = story.ReleaseStoryService(self.root/str(index), http_get=self.http)
                self.assertIsNone(service.refresh_catalog('v1.5'))
                self.assertEqual(self.http.call_count, 1)
                self.assertTrue(response.closed)
        self.http.reset_mock()
        self.http.return_value = Response([release('v1.5', 1),
            release('v1.6', 2, published_at='not-a-date'),
            release('v1.7', 3, published_at='2026-11-03T12:00:00'),
            release('v1.8', 4, html_url='https://evil.test/release')])
        self.assertEqual(len(self.service().refresh_catalog('v1.5').available), 1)

    def test_readme_redirect_never_contacts_third_party_and_streams_are_bounded(self):
        redirected = Response(status=302, headers={'Location': 'https://evil.test/README.md'})
        raw = Response(text='safe raw fallback')
        self.http.side_effect = [redirected, raw]
        item = story._release(release('v1.6', 3, body=''))
        self.assertEqual(self.service().load_page(item).body, 'safe raw fallback')
        self.assertEqual(self.http.call_count, 2)
        self.assertTrue(all('evil.test' not in call.args[0] for call in self.http.call_args_list))
        oversized = Response(text='', chunks=[b'x' * (story.MAX_BODY_BYTES + 1)])
        self.http.side_effect = [oversized, Response(text='<html>', headers={'Content-Type': 'text/html'})]
        empty = story._release(release('v1.7', 4, body=''))
        self.assertEqual(self.service().load_page(empty).body, story.EMPTY_DIARY)
        self.assertTrue(oversized.closed)

    def test_cancellation_before_fetch_makes_zero_requests(self):
        service = self.service()
        self.assertIsNone(service.refresh_catalog('v1.5', interrupted=lambda: True))
        self.assertEqual(service.load_page(story._release(release('v1.6', 3, body='')),
            interrupted=lambda: True).body, story.EMPTY_DIARY)
        self.http.assert_not_called()
        self.http.return_value = Response([release('v1.5', 1)])
        self.assertTrue(service.refresh_catalog('v1.5').known_anchor)

    def test_corrupt_cache_is_ignored_and_private_user_paths_are_never_read(self):
        self.root.joinpath('release-story-v1.json').write_text('[]', encoding='utf-8')
        self.assertIsNone(self.service().cached_catalog('v1.5'))
        self.root.joinpath('release-story-v1.json').write_text('{bad json', encoding='utf-8')
        self.http.return_value = Response([release('v1.5', 1)])
        self.assertTrue(self.service().refresh_catalog('v1.5').known_anchor)


class ControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xphos_diary_async_test_')
        self.root = Path(self.temp.name)
        self.controllers = []

    def tearDown(self):
        for controller in self.controllers:
            controller.close()
        self.app.processEvents()
        self.temp.cleanup()

    def controller(self, service):
        controller = story.ReleaseStoryController(service=service)
        self.controllers.append(controller)
        return controller

    def pump_until(self, condition, timeout=3):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            self.app.processEvents()
            if condition():
                return True
            time.sleep(.002)
        return condition()

    def test_slow_network_is_not_gui_thread_and_window_close_suppresses_results(self):
        entered = threading.Event(); finish = threading.Event(); identities = []
        def get(*args, **kwargs):
            identities.append(threading.get_ident()); entered.set(); finish.wait(2)
            return Response([release('v1.5', 1), release('v1.6', 2)])
        service = story.ReleaseStoryService(self.root, http_get=get)
        controller = self.controller(service); results = []; pulses = []
        controller.catalogReady.connect(results.append)
        timer = QTimer(); timer.setInterval(2); timer.timeout.connect(lambda: pulses.append(True)); timer.start()
        start = time.monotonic(); controller.request_catalog('v1.5')
        self.assertLess(time.monotonic() - start, .1)
        self.assertTrue(entered.wait(1))
        self.assertTrue(self.pump_until(lambda: len(pulses) >= 3))
        self.assertNotEqual(identities[0], threading.get_ident())
        controller.close(); finish.set()
        self.pump_until(lambda: not service.workers()._active)
        timer.stop(); self.assertEqual(results, [])

    def test_fifteen_episode_catalog_fetches_only_current_and_next_bodies(self):
        get = Mock(return_value=Response(text='# 这一页'))
        service = story.ReleaseStoryService(self.root, http_get=get)
        releases = [story._release(release('v1.'+str(i), i+1, body='')) for i in range(15)]
        controller = self.controller(service); pages = []
        controller.pageReady.connect(lambda tag, page: pages.append(tag))
        controller.request_page(releases[0], releases[1])
        self.assertTrue(self.pump_until(lambda: len(pages) == 2))
        self.assertEqual(get.call_count, 2)
        self.assertEqual(set(pages), {'v1.0', 'v1.1'})
        self.assertTrue(all(thread.daemon for thread in threading.enumerate() if thread.name == 'XphOS-release-diary'))

    def test_twenty_simultaneous_dialog_opens_coalesce_one_public_api_request(self):
        entered = threading.Event(); finish = threading.Event()
        def respond(*args, **kwargs):
            entered.set(); finish.wait(2)
            return Response([release('v1.5', 1), release('v1.6', 2)])
        get = Mock(side_effect=respond)
        service = story.ReleaseStoryService(self.root, http_get=get)
        received = []
        for index in range(20):
            controller = self.controller(service)
            controller.catalogReady.connect(lambda catalog, index=index: received.append(index))
            controller.request_catalog('v1.5')
        self.assertTrue(entered.wait(1))
        for controller in self.controllers[:-1]:
            controller.close()
        finish.set()
        self.assertTrue(self.pump_until(lambda: received == [19]))
        self.assertEqual(get.call_count, 1)

    def test_cached_catalog_is_delivered_immediately_then_refreshed_in_background(self):
        now = [100000.0]
        get = Mock(return_value=Response([release('v1.5', 1)]))
        service = story.ReleaseStoryService(self.root, http_get=get, clock=lambda: now[0])
        service.refresh_catalog('v1.5'); now[0] += story.CACHE_TTL + 1
        get.return_value = Response([release('v1.5', 1), release('v1.6', 2)])
        controller = self.controller(service); catalogs = []
        controller.catalogReady.connect(catalogs.append)
        controller.request_catalog('v1.5')
        self.assertTrue(catalogs)
        self.assertTrue(catalogs[0].stale)
        self.assertTrue(self.pump_until(lambda: len(catalogs) == 2))
        self.assertEqual(catalogs[-1].behind_count, 1)


if __name__ == '__main__':
    unittest.main()
