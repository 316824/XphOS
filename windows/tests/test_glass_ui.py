"""Motion preserves dialog results, accessibility, and effect lifetimes."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QCoreApplication, QEvent, QSettings, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QGraphicsDropShadowEffect, QLabel,
    QMessageBox, QPushButton, QVBoxLayout, QWidget)
import glass_ui as glass


class GlassMotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xphos-glass-tests-')
        self.settings = QSettings(str(Path(self.temp.name)/'settings.ini'), QSettings.Format.IniFormat)
        self.settings.setValue(glass.ANIMATION_KEY, True)
        self.reduced = patch.object(glass, 'system_reduced_motion', return_value=False)
        self.reduced.start()
        self.previous = getattr(self.app, '_xphos_glass_manager', None)
        if self.previous:
            self.app.removeEventFilter(self.previous)
            del self.app._xphos_glass_manager
        self.manager = glass.install_glass(self.app, self.settings, force_motion=True)
        self.windows = []

    def tearDown(self):
        self.manager.set_enabled(False)
        for window in self.windows:
            window.close()
            window.deleteLater()
        self.app.removeEventFilter(self.manager)
        self.manager.deleteLater()
        if self.previous:
            self.app._xphos_glass_manager = self.previous
            self.app.installEventFilter(self.previous)
        else:
            del self.app._xphos_glass_manager
        self.reduced.stop()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.temp.cleanup()

    def dialog(self):
        dialog = glass.GlassDialog()
        QVBoxLayout(dialog).addWidget(QLabel('Readable text'))
        dialog.resize(260, 120)
        self.windows.append(dialog)
        return dialog

    def test_open_and_accept_clean_effect_and_emit_result_after_animation(self):
        dialog = self.dialog()
        finished = []
        dialog.finished.connect(finished.append)
        dialog.show()
        self.assertIsNotNone(dialog.graphicsEffect())
        QTest.qWait(glass.OPEN_MS+80)
        self.assertIsNone(dialog.graphicsEffect())
        original = dialog.pos()
        dialog.accept()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(finished, [])
        QTest.qWait(glass.CLOSE_MS+80)
        self.assertFalse(dialog.isVisible())
        self.assertEqual(finished, [dialog.DialogCode.Accepted])
        self.assertEqual(dialog.pos(), original)
        self.assertIsNone(dialog.graphicsEffect())

    def test_close_event_finishes_once_and_reopens_without_a_faded_surface(self):
        dialog = self.dialog()
        finished = []
        dialog.finished.connect(finished.append)
        dialog.show()
        QTest.qWait(30)
        dialog.close()
        dialog.close()
        QTest.qWait(glass.CLOSE_MS+80)
        self.assertFalse(dialog.isVisible())
        self.assertEqual(finished, [dialog.DialogCode.Rejected])
        dialog.show()
        QTest.qWait(glass.OPEN_MS+80)
        self.assertTrue(dialog.isVisible())
        self.assertIsNone(dialog.graphicsEffect())

    def test_exec_keeps_its_event_loop_until_the_close_transition_is_done(self):
        dialog = self.dialog()
        observations = []
        QTimer.singleShot(30, lambda: (dialog.accept(), observations.append(dialog.isVisible())))
        self.assertEqual(dialog.exec(), dialog.DialogCode.Accepted)
        self.assertEqual(observations, [True])
        self.assertIsNone(dialog.graphicsEffect())

    def test_message_box_buttons_return_native_result_after_the_close_motion(self):
        dialog = glass.GlassMessageBox(QMessageBox.Icon.Question, 'Question', 'Continue?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        self.windows.append(dialog)
        observations = []
        def click():
            dialog.button(QMessageBox.StandardButton.No).click()
            observations.append(dialog.isVisible())
        QTimer.singleShot(30, click)
        self.assertEqual(dialog.exec(), int(QMessageBox.StandardButton.No))
        self.assertEqual(observations, [True])
        self.assertIsNone(dialog.graphicsEffect())

    def test_disabling_motion_persists_and_completes_pending_close_immediately(self):
        dialog = self.dialog()
        dialog.show()
        QTest.qWait(20)
        dialog.reject()
        self.manager.set_enabled(False)
        self.assertFalse(dialog.isVisible())
        self.assertIsNone(dialog.graphicsEffect())
        self.assertFalse(self.settings.value(glass.ANIMATION_KEY, True, bool))
        dialog.show()
        self.assertIsNone(dialog.graphicsEffect())
        dialog.accept()
        self.assertFalse(dialog.isVisible())

    def test_system_reduced_motion_is_respected(self):
        self.manager._motion_checked_at = 0.0
        with patch.object(glass, 'system_reduced_motion', return_value=True):
            dialog = self.dialog()
            dialog.show()
            self.assertIsNone(dialog.graphicsEffect())
            dialog.reject()
            self.assertFalse(dialog.isVisible())

    def test_headless_default_and_embedded_picker_keep_immediate_layout_semantics(self):
        self.manager.force_motion = False
        dialog = self.dialog()
        dialog.show()
        self.assertIsNone(dialog.graphicsEffect())
        dialog.accept()
        self.assertFalse(dialog.isVisible())
        self.manager.force_motion = True
        host = QWidget()
        self.windows.append(host)
        embedded = glass.GlassDialog(host)
        embedded.setWindowFlags(glass.Qt.WindowType.Widget)
        QVBoxLayout(host).addWidget(embedded)
        host.show()
        self.app.processEvents()
        self.assertFalse(embedded.isWindow())
        self.assertIsNone(embedded.graphicsEffect())
        embedded.accept()
        self.assertFalse(embedded.isVisible())

    def test_existing_effect_is_not_destroyed_by_motion(self):
        dialog = self.dialog()
        shadow = QGraphicsDropShadowEffect(dialog)
        dialog.setGraphicsEffect(shadow)
        dialog.show()
        QTest.qWait(glass.OPEN_MS+80)
        self.assertIs(dialog.graphicsEffect(), shadow)

    def test_page_crossfade_changes_contents_now_then_removes_snapshot_effect(self):
        window = QWidget()
        layout = QVBoxLayout(window)
        label = QLabel('Before')
        layout.addWidget(label)
        self.windows.append(window)
        window.show()
        self.app.processEvents()
        animation = glass.animate_content(window, lambda: label.setText('After'))
        self.assertIsNotNone(animation)
        self.assertEqual(label.text(), 'After')
        self.assertIsNone(window.graphicsEffect())
        QTest.qWait(glass.CONTENT_MS+80)
        self.assertIsNone(window._glass_content_overlay)

    def test_feedback_is_mouse_transparent_and_has_no_permanent_effect(self):
        window = QWidget()
        layout = QVBoxLayout(window)
        button = QPushButton('Action')
        layout.addWidget(button)
        self.windows.append(window)
        window.show()
        self.app.processEvents()
        clicks = []
        button.clicked.connect(lambda: clicks.append(True))
        QTest.mouseClick(button, glass.Qt.MouseButton.LeftButton)
        self.assertEqual(clicks, [True])
        self.assertTrue(button._glass_feedback.testAttribute(glass.Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertIsNone(button.graphicsEffect())


if __name__ == '__main__':
    unittest.main()
