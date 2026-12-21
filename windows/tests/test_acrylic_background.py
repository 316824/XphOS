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

from acrylic_background import (WM_SETTINGCHANGE, WindowsAcrylic, ACCENT_DISABLED,
                                ACCENT_ENABLE_ACRYLICBLURBEHIND)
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
        self.controller = self.window.acrylic_background

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.directory.cleanup()

    def test_activation_is_automatic_and_theme_follows_system(self):
        self.assertFalse(hasattr(self.window, 'acrylic_button'))
        self.assertTrue(self.controller.active)
        self.assertTrue(self.window.property('acrylicBackground'))
        self.assertTrue(self.window.mask().isEmpty())
        self.window.apply_theme(False)
        self.native.apply.assert_called_with(int(self.window.winId()), False)
        self.native.available.return_value = False
        # An actual Windows setting change queues a refresh into the GUI loop.
        from ctypes import addressof, wintypes
        message = wintypes.MSG()
        message.message = WM_SETTINGCHANGE
        self.controller.native_message(b'windows_generic_MSG', addressof(message))
        self.app.processEvents()
        self.assertFalse(self.controller.active)
        self.assertFalse(self.window.property('acrylicBackground'))
        self.assertFalse(self.window.mask().isEmpty())
        self.native.remove.assert_called_once_with(int(self.window.winId()))
        self.native.available.return_value = True
        self.controller.native_message(b'windows_generic_MSG', addressof(message))
        self.app.processEvents()
        self.assertTrue(self.controller.active)
        self.native.apply.assert_called_with(int(self.window.winId()), False)

    def test_custom_configuration_and_reward_skin_take_precedence(self):
        self.window.background_store = store = Mock(spec=BackgroundStore)
        store.has_custom.return_value = True
        store.mode.return_value = 'default'
        store.page_config.return_value = None
        self.window.refresh_background_controls()
        self.assertFalse(self.controller.active)
        store.has_custom.return_value = False
        store.mode.return_value = 'reward'
        self.window.refresh_background_controls()
        self.assertFalse(self.controller.active)
        store.mode.return_value = 'default'
        self.window.reward_skin = 'ocean'
        self.window.refresh_background_controls()
        self.assertFalse(self.controller.active)
        self.window.reward_skin = 'default'
        self.window.refresh_background_controls()
        self.assertTrue(self.controller.active)

    def test_unavailable_or_failed_native_material_keeps_opaque_root(self):
        self.native.available.return_value = False
        self.window.refresh_background_controls()
        self.assertFalse(bool(self.window.property('acrylicBackground')))
        self.native.available.return_value = True
        self.native.apply.return_value = False
        self.window.refresh_background_controls()
        self.assertFalse(self.controller.active)
        self.assertFalse(bool(self.window.property('acrylicBackground')))
        self.assertFalse(self.window.mask().isEmpty())

    def test_remaining_theme_controls_inside_workspace_at_narrow_width(self):
        for portrait, width in ((False, 900), (False, 1180), (True, 640), (True, 820)):
            self.window.set_layout_mode(portrait)
            self.window.resize(width, 740)
            for language in desktop.TEXT:
                with self.subTest(portrait=portrait, width=width, language=language):
                    self.window.set_lang(language)
                    self.window.background_controls.show()
                    self.app.processEvents()
                    theme = self.window.theme.rect().translated(self.window.theme.mapTo(self.window, QPoint()))
                    clear = self.window.clear_cache.rect().translated(self.window.clear_cache.mapTo(self.window, QPoint()))
                    self.assertTrue(self.window.rect().contains(theme))
                    self.assertTrue(self.window.rect().contains(clear))
                    self.assertLess(theme.right(), clear.left())

    def test_old_manual_switch_no_longer_controls_default(self):
        self.settings.setValue('ui/desktop_acrylic', False)
        self.controller.refresh()
        self.assertTrue(self.controller.active)

    def test_window_move_does_not_reconfigure_composition(self):
        self.window.move(self.window.x() + 20, self.window.y() + 20)
        self.app.processEvents()
        self.native.apply.assert_not_called()


class NativeAcrylicPolicyTests(unittest.TestCase):
    def test_accent_applied_with_different_tints_and_disabled_on_removal(self):
        native = WindowsAcrylic()
        native.dwm = Mock()
        native.user32 = Mock()
        native.user32.GetWindowLongW.return_value = 0
        native._set_accent = Mock(return_value=True)
        self.assertTrue(native.apply(123, True))
        self.assertTrue(native.apply(123, False))
        self.assertEqual(native._set_accent.call_args_list[0].args[:2],
                         (123, ACCENT_ENABLE_ACRYLICBLURBEHIND))
        self.assertNotEqual(native._set_accent.call_args_list[0].args[2],
                            native._set_accent.call_args_list[1].args[2])
        native.remove(123)
        native._set_accent.assert_called_with(123, ACCENT_DISABLED)


if __name__ == '__main__':
    unittest.main()
