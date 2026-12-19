"""Regression coverage for the native material and its background-selection gate."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QSettings
from PySide6.QtWidgets import QApplication

from acrylic_background import PREFERENCE
from background_store import BackgroundStore
import download_pawchive_images as desktop


class AcrylicBackgroundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='xphos_acrylic_')
        self.settings = QSettings(str(Path(self.directory.name) / 'ui.ini'),
                                  QSettings.Format.IniFormat)
        self.native = Mock()
        self.native.available.return_value = True
        self.native.apply.return_value = True
        with patch('acrylic_background.WindowsAcrylic', return_value=self.native):
            self.window = desktop.App(settings=self.settings)
        self.window.show()
        self.app.processEvents()
        self.window.acrylic_background.timer.stop()
        self.native.reset_mock()
        self.button = self.window.acrylic_button
        self.controller = self.window.acrylic_background

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.directory.cleanup()

    def test_activation_is_native_and_toggle_and_theme_settings_persist(self):
        self.assertTrue(self.button.isEnabled())
        self.assertFalse(self.button.isChecked())
        self.button.click()
        self.assertTrue(self.controller.active)
        self.assertTrue(self.window.property('acrylicBackground'))
        self.assertTrue(self.window.mask().isEmpty())
        self.assertTrue(self.settings.value(PREFERENCE, False, type=bool))
        self.native.apply.assert_called_once_with(int(self.window.winId()), True)
        self.window.apply_theme(False)
        self.native.apply.assert_called_with(int(self.window.winId()), False)
        self.button.click()
        self.assertFalse(self.controller.active)
        self.assertFalse(self.window.property('acrylicBackground'))
        self.assertFalse(self.window.mask().isEmpty())
        self.assertFalse(self.settings.value(PREFERENCE, True, type=bool))
        self.native.remove.assert_called_once_with(int(self.window.winId()))

    def test_custom_configuration_and_reward_skin_disable_without_losing_preference(self):
        self.button.click()
        self.window.background_store = store = Mock(spec=BackgroundStore)
        store.has_custom.return_value = True
        store.mode.return_value = 'default'
        store.page_config.return_value = None
        self.window.refresh_background_controls()
        self.assertFalse(self.button.isEnabled())
        self.assertFalse(self.controller.active)
        self.assertTrue(self.settings.value(PREFERENCE, False, type=bool))
        store.has_custom.return_value = False
        store.mode.return_value = 'reward'
        self.window.refresh_background_controls()
        self.assertFalse(self.button.isEnabled())
        store.mode.return_value = 'default'
        self.window.reward_skin = 'ocean'
        self.window.refresh_background_controls()
        self.assertFalse(self.button.isEnabled())
        self.window.reward_skin = 'default'
        self.window.refresh_background_controls()
        self.assertTrue(self.button.isEnabled())
        self.assertTrue(self.controller.active)

    def test_unavailable_or_failed_native_material_keeps_opaque_root(self):
        self.native.available.return_value = False
        self.window.refresh_background_controls()
        self.assertFalse(self.button.isEnabled())
        self.assertFalse(bool(self.window.property('acrylicBackground')))
        self.native.available.return_value = True
        self.native.apply.return_value = False
        self.window.refresh_background_controls()
        self.button.click()
        self.assertFalse(self.controller.active)
        self.assertFalse(bool(self.window.property('acrylicBackground')))
        self.assertFalse(self.button.isChecked())

    def test_new_button_adjacent_and_inside_workspace_at_narrow_width(self):
        for portrait, width in ((False, 900), (False, 1180), (True, 640), (True, 820)):
            self.window.set_layout_mode(portrait)
            self.window.resize(width, 740)
            for language in desktop.TEXT:
                with self.subTest(portrait=portrait, width=width, language=language):
                    self.window.set_lang(language)
                    self.window.background_controls.show()
                    self.app.processEvents()
                    bounds = self.button.rect().translated(self.button.mapTo(self.window, QPoint()))
                    theme = self.window.theme.rect().translated(self.window.theme.mapTo(self.window, QPoint()))
                    clear = self.window.clear_cache.rect().translated(self.window.clear_cache.mapTo(self.window, QPoint()))
                    self.assertTrue(self.window.rect().contains(bounds))
                    self.assertLess(theme.right(), bounds.left())
                    self.assertLess(bounds.right(), clear.left())


if __name__ == '__main__':
    unittest.main()
