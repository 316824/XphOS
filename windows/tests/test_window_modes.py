"""Normal/portrait/maximized transitions must keep a usable window geometry."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QSettings
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QWidget

import download_pawchive_images as desktop


class WindowModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        # The offscreen plugin does not automatically discover Windows fonts.
        fonts = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'
        for name in ('segoeui.ttf', 'seguisb.ttf', 'msyh.ttc', 'msyhbd.ttc'):
            if (fonts / name).is_file():
                QFontDatabase.addApplicationFont(str(fonts / name))

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='pawchive_window_test_')
        settings = QSettings(str(Path(self.directory.name)/'settings.ini'), QSettings.Format.IniFormat)
        with patch.object(desktop, 'QSettings', return_value=settings):
            self.window = desktop.App()
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.directory.cleanup()

    def test_localized_reward_badge_has_room_for_ink_and_adjacent_controls(self):
        from feature_text import reward_tr
        window = self.window
        badge = window.reward_badge
        for portrait, width in ((False, 1100), (False, 1000), (False, 900), (True, 640)):
            window.set_layout_mode(portrait)
            window.resize(width, 760)
            window.background_controls.show()
            window.artist_cards_button.set_archive_state(1234, True)
            for language in desktop.TEXT:
                with self.subTest(language=language, width=width):
                    level = reward_tr(language, 'level_legend')
                    title = reward_tr(language, 'badge_hundred_day_streak')
                    badge.setText(f'✦ {level} · {title}')
                    self.app.processEvents()
                    self.app.processEvents()
                    self.assertIn(level, badge.text())
                    self.assertIn(title, badge.text())
                    if portrait:
                        caption = f'{level} · {title}'
                        expected = (caption.replace(' · ', '\n', 1)
                                    if badge.fontMetrics().horizontalAdvance(caption) > 112 else caption)
                        self.assertEqual(badge.text(), expected)
                    else:
                        self.assertEqual(badge.text(), f'{level} · {title}')
                        self.assertEqual(badge.height(), badge.sizeHint().height())
                    for line in badge.text().splitlines():
                        self.assertGreaterEqual(badge.contentsRect().width(),
                                                badge.fontMetrics().horizontalAdvance(line) + 2)
                    self.assertGreaterEqual(badge.height(), badge.sizeHint().height())
                    self.assertFalse(badge.grab().isNull())
                    for widget in (window.heading, window.artist_cards_button, window.language):
                        bounds = widget.rect().translated(widget.mapTo(window, QPoint()))
                        self.assertFalse(badge.geometry().intersects(bounds))
                        self.assertTrue(window.rect().contains(bounds))
                    self.assertTrue(window.rect().contains(badge.geometry()))

    def test_expanded_window_blocks_portrait_until_restored(self):
        for expand in (self.window.showMaximized, self.window.showFullScreen):
            expand()
            self.app.processEvents()
            self.assertFalse(self.window.layout_button.isEnabled())
            self.window.set_layout_mode(True)
            self.assertFalse(self.window.portrait_mode)
            self.window.showNormal()
            self.app.processEvents()
            self.assertTrue(self.window.layout_button.isEnabled())

    def test_earned_star_stays_clear_of_toolbar_and_badge_while_switching_layouts(self):
        window = self.window
        star = window._directory_companion.cat
        star.present('star')
        for portrait, width in ((True, 640), (True, 820), (False, 900), (False, 1180)):
            with self.subTest(portrait=portrait, width=width):
                window.set_layout_mode(portrait)
                window.resize(width, 740)
                window.reward_badge.setText('✦ 初见画师 · 第一束灵感')
                window.background_controls.show()
                window.artist_cards_button.set_archive_state(16, True)
                self.app.processEvents()
                self.assertTrue(star.isVisible())
                self.assertTrue(window.header_layout.geometry().contains(star.geometry()))
                for widget in (window.heading, window.reward_badge, window.artist_cards_button,
                               window.tools_button, window.layout_button, window.language):
                    position = widget.mapTo(window, QPoint())
                    self.assertFalse(star.geometry().intersects(widget.rect().translated(position)),
                                     widget.objectName() or type(widget).__name__)

    def test_portrait_blocks_buttons_methods_and_native_expansion(self):
        self.window.set_layout_mode(True)
        self.app.processEvents()
        geometry = self.window.geometry()
        self.assertFalse(self.window._pawchive_window_chrome.maximize.isEnabled())
        self.window._pawchive_window_chrome.toggle_maximized()
        self.window.showMaximized()
        self.window.showFullScreen()
        self.assertFalse(self.window.isMaximized() or self.window.isFullScreen())
        # Shell shortcuts can bypass the Python method override entirely.
        QWidget.showMaximized(self.window)
        self.app.processEvents()
        self.app.processEvents()
        self.assertFalse(self.window.isMaximized())
        self.assertEqual(self.window.geometry(), geometry)
        self.window.set_layout_mode(False)
        self.assertTrue(self.window._pawchive_window_chrome.maximize.isEnabled())


if __name__ == '__main__':
    unittest.main()
