"""Settings UI, restart persistence, scheduler and shared Pixiv admission."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QSettings
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QSpinBox

from download_performance import (ALBUM_WORKERS_KEY, POLITE_DELAY_KEY, album_workers, polite_delay,
                                  create_performance_dialog, normalize_album_workers,
                                  normalize_polite_delay)
from download_scheduler import DownloadScheduler
import download_pawchive_images as desktop
import pixiv_plugin


class PerformancePreferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xphos_dl_preferences_')
        self.settings_path = str(Path(self.temp.name) / 'ui.ini')
        self.settings = QSettings(self.settings_path, QSettings.Format.IniFormat)
        self.original_delay = pixiv_plugin._POLITE_DELAY
        self.window = None

    def tearDown(self):
        self.close_window()
        pixiv_plugin.set_polite_delay(self.original_delay)
        self.temp.cleanup()

    def close_window(self):
        if self.window is not None:
            self.window.close()
            self.window.deleteLater()
            self.window = None
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()

    def test_setting_bounds_defaults_and_bad_values(self):
        self.assertEqual(album_workers(self.settings), 5)
        self.assertEqual(polite_delay(self.settings), .35)
        self.assertEqual(normalize_album_workers(0), 1)
        self.assertEqual(normalize_album_workers(20), 10)
        self.assertEqual(normalize_album_workers('nan'), 5)
        self.assertEqual(normalize_polite_delay(0), .2)
        self.assertEqual(normalize_polite_delay(20), 2.)
        self.assertEqual(normalize_polite_delay(float('nan')), .35)

    def test_real_menu_dialog_updates_running_scheduler_and_survives_restart(self):
        self.window = desktop.App(settings=self.settings)
        self.assertEqual(self.window.download_settings_action.text(), '下载设置')
        scheduler = DownloadScheduler(lambda task: None, self.window, max_album_workers=album_workers(self.settings))
        self.window.queue_scheduler = scheduler
        dialog = create_performance_dialog(self.window)
        try:
            count = dialog.findChild(QSpinBox, 'maxAlbumWorkers')
            delay = dialog.findChild(QDoubleSpinBox, 'pixivPoliteDelay')
            self.assertEqual((count.minimum(), count.maximum(), count.value()), (1, 10, 5))
            self.assertEqual((delay.minimum(), delay.maximum(), delay.value()), (.2, 2., .35))
            count.setValue(8)
            delay.setValue(1.25)
            self.assertEqual(scheduler.max_album_workers, 8)
            self.assertEqual(pixiv_plugin._POLITE_DELAY, 1.25)
        finally:
            dialog.reject()
            dialog.deleteLater()
            self.window.queue_scheduler = None
        self.close_window()
        reopened = QSettings(self.settings_path, QSettings.Format.IniFormat)
        self.assertEqual(reopened.value(ALBUM_WORKERS_KEY, type=int), 8)
        self.assertEqual(reopened.value(POLITE_DELAY_KEY, type=float), 1.25)
        pixiv_plugin.set_polite_delay(.35)
        self.window = desktop.App(settings=reopened)
        self.assertEqual(pixiv_plugin._POLITE_DELAY, 1.25)
        dialog = create_performance_dialog(self.window)
        try:
            self.assertEqual(dialog.findChild(QSpinBox, 'maxAlbumWorkers').value(), 8)
            self.assertEqual(dialog.findChild(QDoubleSpinBox, 'pixivPoliteDelay').value(), 1.25)
        finally:
            dialog.reject()
            dialog.deleteLater()

    def test_clients_share_the_admission_gate_and_use_live_delay(self):
        # Substitute a deterministic clock while using real client instances.
        now = [100.]
        waits = []
        def sleep(seconds):
            waits.append(seconds)
            now[0] += seconds
        clock = SimpleNamespace(monotonic=lambda: now[0], sleep=sleep)
        first, second = pixiv_plugin._SharedClient(), pixiv_plugin._SharedClient()
        try:
            with patch.object(pixiv_plugin, 'time', clock), patch.object(pixiv_plugin, '_LAST_REQUEST', 0.):
                pixiv_plugin.set_polite_delay(.35)
                first._throttle_request()
                second._throttle_request()
                self.assertAlmostEqual(waits[-1], .35)
                pixiv_plugin.set_polite_delay(2.)
                first._throttle_request()
                self.assertAlmostEqual(waits[-1], 2.)
                pixiv_plugin.set_polite_delay(.2)
                second._throttle_request()
                self.assertAlmostEqual(waits[-1], .2)
                self.assertEqual(len(waits), 3)
        finally:
            first.session.close()
            second.session.close()


if __name__ == '__main__':
    unittest.main()
