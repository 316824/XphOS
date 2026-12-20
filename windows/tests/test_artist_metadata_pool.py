"""Batch completion and shutdown through the real artist metadata workers."""
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QSettings
from PySide6.QtWidgets import QApplication

from app_state import AppState
from artist_cards import list_cards, remove_card
from desktop_runtime import DesktopRuntime
from download_journal import DownloadJournal
import download_pawchive_images as desktop


class MetadataRequestProbe:
    """A controlled transport boundary that measures actual worker concurrency."""

    def __init__(self, profiles):
        self._lock = threading.Lock()
        self._release = {profile: threading.Event() for profile in profiles}
        self.started = []
        self.active = 0
        self.peak = 0
        self.fail = set()

    def read(self, session, profile, worker, max_bytes, **options):
        with self._lock:
            self.started.append(profile)
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            while not self._release[profile].wait(0.01):
                if worker.isInterruptionRequested():
                    raise InterruptedError('cancelled')
            if profile in self.fail:
                raise OSError('simulated metadata error')
            artist_id = profile.rsplit('/', 1)[-1]
            body = (
                '<div class="user-header"><a class="user-header__profile">'
                f'<span itemprop="name">Artist {artist_id}</span></a></div>'
            )
            return body.encode('utf-8'), 'utf-8'
        finally:
            with self._lock:
                self.active -= 1

    def release(self, profile):
        self._release[profile].set()

    def release_all(self):
        for gate in self._release.values():
            gate.set()


class ArtistMetadataPoolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xphos_metadata_pool_')
        self.root = Path(self.temp.name)
        self.store = AppState(self.root / 'state')
        self.runtime = DesktopRuntime(self.app, self.store, DownloadJournal(self.store.data_dir),
                                      task_scheduler=object(), tray_enabled=False)
        self.profiles = [f'https://pawchive.pw/fanbox/user/{number}' for number in range(1, 21)]
        self.probe = MetadataRequestProbe(self.profiles)
        self.no_feed = patch.object(desktop.App, 'start_subscription_check')
        self.no_feed.start()
        self.network = patch('requests.sessions.Session.request', side_effect=AssertionError('unexpected network'))
        self.request = self.network.start()
        self.transport = patch('popular_features._read_bytes', side_effect=self.probe.read)
        self.transport.start()
        self.window = desktop.App(
            settings=QSettings(str(self.root / 'settings.ini'), QSettings.Format.IniFormat),
            services=self.runtime,
        )
        self.runtime.attach(self.window)
        self.runtime.timer.stop()
        self.window.show()
        self.pool = self.window._artist_metadata_pool

    def tearDown(self):
        self.probe.release_all()
        self.pool.close()
        try:
            self.wait_for(lambda: not self.pool.busy)
        finally:
            self.runtime.prepare_exit()
            self.window.close()
            self.runtime.close()
            self.window.deleteLater()
            self.app.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.transport.stop()
            self.network.stop()
            self.no_feed.stop()
            self.temp.cleanup()
        self.request.assert_not_called()

    def wait_for(self, predicate, timeout=4):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.002)
        self.assertTrue(predicate(), 'metadata workers did not reach expected state')

    def enqueue_twenty(self):
        for profile in self.profiles:
            self.window._maybe_artist_card(profile, posts=2, files=3, latest_download_ts=123)
        self.wait_for(lambda: len(self.probe.started) == 3)

    def test_twenty_completed_creators_and_duplicate_requests_never_exceed_three(self):
        self.enqueue_twenty()
        for index in (0, 9):
            self.window._maybe_artist_card(self.profiles[index] + '/', posts=1, files=2)
        # Both a running and a queued duplicate increment local counters
        # without causing an extra network operation.
        self.app.processEvents()
        self.assertEqual(len(self.pool.workers), 3)
        self.assertEqual(len(self.probe.started), 3)
        self.probe.release(self.profiles[0])
        self.wait_for(lambda: len(self.probe.started) == 4)
        self.assertEqual(len(self.pool.workers), 3)
        self.probe.fail.add(self.profiles[1])
        self.probe.release_all()
        self.wait_for(lambda: not self.pool.busy)
        self.assertEqual(self.probe.peak, 3)
        self.assertCountEqual(self.probe.started, self.profiles)
        cards = {card['profile']: card for card in list_cards(self.store)}
        self.assertEqual(len(cards), 20)
        self.assertEqual(cards[self.profiles[1]]['name'], 'Unknown Artist')
        for index, profile in enumerate(self.profiles):
            card = cards[profile]
            expected_counts = (3, 5) if index in (0, 9) else (2, 3)
            self.assertEqual((card['posts'], card['files']), expected_counts)
            self.assertEqual(card['latest_download_ts'], 123)
            subscription = self.window.subscription_store.get(profile)
            self.assertEqual(subscription['name'], card['name'])
            self.assertEqual(subscription['baseline_ts'], 123)
            if index != 1:
                self.assertEqual(card['name'], f'Artist {index + 1}')

    def test_shutdown_discards_pending_work_and_retains_active_threads_until_finished(self):
        self.enqueue_twenty()
        # Metadata results must not recreate artist cards removed while
        # their optional display information was being obtained.
        remove_card(self.store, self.profiles[0])
        self.pool.close()
        self.assertFalse(self.pool.request(self.profiles[10]))
        self.wait_for(lambda: not self.pool.busy)
        self.assertCountEqual(self.probe.started, self.profiles[:3])
        self.assertEqual(len(list_cards(self.store)), 19)
        self.assertFalse(self.pool.workers)

        # Failed update installation may give control back to the app.
        self.probe.release_all()
        self.pool.reopen()
        self.assertTrue(self.pool.request(self.profiles[10]))
        self.wait_for(lambda: not self.pool.busy)
        self.assertIn(self.profiles[10], self.probe.started)

    def test_main_window_waits_for_metadata_threads_on_exit(self):
        self.enqueue_twenty()
        self.runtime.prepare_exit()
        self.assertFalse(self.window.close())
        self.assertTrue(self.window.isVisible())
        self.wait_for(lambda: not self.window.isVisible())
        self.assertFalse(self.pool.busy)
        self.assertCountEqual(self.probe.started, self.profiles[:3])
        self.assertEqual(self.probe.active, 0)
        self.assertEqual(len(list_cards(self.store)), 20)


if __name__ == '__main__':
    unittest.main()
