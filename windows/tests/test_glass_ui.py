"""Motion preserves dialog results, accessibility, and effect lifetimes."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QAbstractAnimation, QCoreApplication, QEasingCurve, QEvent, QPoint, QSettings, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QButtonGroup, QGraphicsDropShadowEffect, QLabel,
    QMenu, QMessageBox, QPushButton, QVBoxLayout, QWidget, QCheckBox, QComboBox,
    QDateTimeEdit, QLineEdit, QSlider, QSpinBox, QToolButton)
import glass_ui as glass
from download_pawchive_images import GlowButton, GlowCheckBox, SoftComboBox, ThemeSwitch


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

    def test_form_fields_and_nested_editors_never_get_a_second_frame(self):
        window = QWidget()
        self.windows.append(window)
        layout = QVBoxLayout(window)
        widgets = [QCheckBox('Label'), QComboBox(), QDateTimeEdit(), QLineEdit(),
                   QSlider(), QSpinBox(), QToolButton(), ThemeSwitch(lambda *_: None)]
        widgets[1].setEditable(True)
        for widget in widgets:
            layout.addWidget(widget)
        window.show()
        self.app.processEvents()
        for widget in widgets + window.findChildren(QLineEdit):
            widget.setFocus()
            QTest.mouseMove(widget, widget.rect().center())
            self.app.processEvents()
        self.assertEqual(window.findChildren(glass._FeedbackOverlay), [])

    def test_hover_leaves_no_residue_or_old_geometry_after_diary_label_change(self):
        window = QWidget()
        self.windows.append(window)
        window.setStyleSheet(glass.glass_stylesheet(True))
        window.resize(350, 100)
        button = QPushButton('跳到最新', window)
        button.setGeometry(10, 10, 90, 35)
        window.show()
        button.setFocus()
        QTest.mouseMove(window, QPoint(320, 80))
        QTest.qWait(180)
        original = button.grab().toImage()
        for _ in range(3):
            QTest.mouseMove(button, QPoint(5, 15))
            QTest.mouseMove(button, QPoint(80, 15))
            QTest.qWait(30)
            QTest.mouseMove(window, QPoint(320, 80))
        QTest.qWait(200)
        overlay = button._glass_feedback
        self.assertFalse(overlay.isVisible())
        self.assertEqual(button.grab().toImage(), original)
        QTest.mouseClick(button, glass.Qt.MouseButton.LeftButton)
        button.setText('看完了！开始更新吧～')
        button.resize(210, 35)
        self.assertFalse(overlay.isVisible())
        QTest.mouseMove(button, QPoint(165, 15))
        self.app.processEvents()
        self.assertEqual(overlay.geometry(), button.rect())
        button.setDisabled(True)
        self.assertFalse(overlay.isVisible())
        self.assertEqual(overlay.animation.state(), QAbstractAnimation.State.Stopped)

    def test_rapid_navigation_does_not_stack_graphics_effects_or_stale_snapshots(self):
        dialog = self.dialog()
        label = dialog.findChild(QLabel)
        dialog.show()
        self.assertIsNone(glass.animate_content(label, lambda: label.setText('Opening')))
        QTest.qWait(glass.OPEN_MS + 80)
        for number in range(5):
            glass.animate_content(label, lambda: label.setText(str(number)))
            current = label._glass_content_overlay
            self.assertIsNone(current.graphicsEffect())
            visible = [child for child in label.findChildren(glass._ContentOverlay) if child.isVisible()]
            self.assertEqual(visible, [current])
        dialog.reject()
        self.manager.set_enabled(False)
        self.assertFalse(dialog.isVisible())
        self.assertIsNone(label._glass_content_overlay)
        self.assertEqual(label.text(), '4')

    def legacy_controls(self):
        window = QWidget()
        layout = QVBoxLayout(window)
        button = GlowButton('Download')
        check = GlowCheckBox('Option')
        calls = []
        switch = ThemeSwitch(calls.append)
        combo = SoftComboBox()
        combo.addItems(['One', 'Two'])
        for control in (button, check, switch, combo):
            layout.addWidget(control)
        self.windows.append(window)
        window.show()
        self.app.processEvents()
        return button, check, switch, combo, calls

    def test_disabling_motion_settles_legacy_controls_and_never_restarts_them(self):
        button, check, switch, combo, calls = self.legacy_controls()
        button.animate_hover(1.0)
        check.setChecked(True)
        switch.toggle()
        combo.showPopup()
        self.assertEqual(button.hover_animation.state(), QAbstractAnimation.State.Running)
        self.assertEqual(check.ripple_anim.state(), QAbstractAnimation.State.Running)
        self.assertEqual(switch.animation.state(), QAbstractAnimation.State.Running)
        self.assertIsNotNone(combo.popup_animation)
        popup_target = combo.popup_animation.endValue()
        self.manager.set_enabled(False)
        self.assertEqual(button.hover_animation.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(check.ripple_anim.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(check.getRipple(), 0.0)
        self.assertEqual(switch.animation.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(switch.getOffset(), 44.0)
        self.assertEqual(combo.view().window().geometry(), popup_target)
        self.assertIsNone(combo.popup_animation)
        combo.hidePopup()
        button.animate_hover(0.0)
        check.setChecked(False)
        check.setChecked(True)
        switch.toggle()
        combo.showPopup()
        self.assertEqual(button.hover_animation.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(check.ripple_anim.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(switch.animation.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(switch.getOffset(), 4.0)
        self.assertIsNone(combo.popup_animation)
        self.assertEqual(calls, [False, True])
        combo.hidePopup()

    def test_disabling_motion_removes_page_overlay_but_keeps_functional_timers(self):
        window = QWidget()
        label = QLabel('Before', window)
        window.resize(200, 100)
        self.windows.append(window)
        window.show()
        self.app.processEvents()
        ticks = []
        progress = QTimer(window)
        progress.setInterval(5)
        progress.timeout.connect(lambda: ticks.append(True))
        progress.start()
        glass.animate_content(window, lambda: label.setText('After'))
        overlay = window._glass_content_overlay
        self.assertIsNotNone(overlay)
        self.manager.set_enabled(False)
        self.assertIsNone(window._glass_content_overlay)
        self.assertFalse(overlay.isVisible())
        self.assertIsNone(overlay.graphicsEffect())
        self.assertEqual(label.text(), 'After')
        QTest.qWait(25)
        self.assertTrue(progress.isActive())
        self.assertTrue(ticks)

    def test_reduced_motion_menu_explains_effective_state_and_preserves_preference(self):
        window = QWidget()
        self.windows.append(window)
        menu = QMenu(window)
        action = menu.addAction('Motion')
        system_action = glass.bind_motion_menu(menu, action, self.app, self.settings)
        button = GlowButton('Download', window)
        window.show()
        button.animate_hover(1.0)
        with patch.object(glass, 'system_reduced_motion', return_value=True):
            self.manager.refresh_policy()
            self.assertFalse(action.isChecked())
            self.assertFalse(action.isEnabled())
            self.assertIn('系统已关闭', action.text())
            self.assertTrue(self.settings.value(glass.ANIMATION_KEY, False, bool))
            self.assertTrue(self.manager.user_enabled)
            self.assertEqual(button.hover_animation.state(), QAbstractAnimation.State.Stopped)
            with patch.object(glass.QDesktopServices, 'openUrl') as open_url:
                system_action.trigger()
                self.assertEqual(open_url.call_args.args[0].toString(), 'ms-settings:easeofaccess-visualeffects')
        self.manager.refresh_policy()
        self.assertTrue(action.isChecked())
        self.assertTrue(action.isEnabled())

    def test_feedback_uses_context_without_changing_clicks_or_text_effects(self):
        window = QWidget()
        layout = QVBoxLayout(window)
        cases = [('primaryButton', 'primary'), ('toolButton', 'tool'), ('stopButton', 'danger')]
        buttons = []
        clicks = []
        for name, kind in cases:
            button = QPushButton('Readable action')
            button.setObjectName(name)
            layout.addWidget(button)
            button.clicked.connect(lambda checked=False, key=name: clicks.append(key))
            buttons.append(button)
        self.windows.append(window)
        window.show()
        self.app.processEvents()
        for button, (name, expected) in zip(buttons, cases):
            QTest.mousePress(button, glass.Qt.MouseButton.LeftButton)
            feedback = button._glass_feedback
            self.assertEqual(feedback.kind, expected)
            self.assertTrue(feedback._pressed)
            QTest.mouseRelease(button, glass.Qt.MouseButton.LeftButton)
            expected_curve = QEasingCurve.Type.OutBack if expected == 'primary' else QEasingCurve.Type.OutCubic
            self.assertEqual(feedback.press_animation.easingCurve().type(), expected_curve)
            self.assertIsNone(button.graphicsEffect())
        self.assertEqual(clicks, [name for name, kind in cases])
        self.manager.set_enabled(False)
        for button in buttons:
            self.assertFalse(button._glass_feedback.isVisible())
            self.assertEqual(button._glass_feedback.press_animation.state(), QAbstractAnimation.State.Stopped)

    def test_exclusive_choice_lens_travels_and_snaps_without_changing_selection(self):
        window = QWidget()
        layout = QVBoxLayout(window)
        group = QButtonGroup(window)
        buttons = [QPushButton('Pawchive'), QPushButton('Pixiv')]
        for button in buttons:
            button.setCheckable(True)
            group.addButton(button)
            layout.addWidget(button)
        buttons[0].setChecked(True)
        self.windows.append(window)
        window.show()
        self.app.processEvents()
        lens = group._glass_lens
        buttons[1].click()
        self.assertEqual(lens.animation.state(), QAbstractAnimation.State.Running)
        self.assertTrue(lens.testAttribute(glass.Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.manager.set_enabled(False)
        self.assertEqual(lens.animation.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(lens.get_rect(), lens._target)
        self.assertFalse(lens.isVisible())
        self.assertIs(group.checkedButton(), buttons[1])
        buttons[0].click()
        self.assertEqual(lens.animation.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(lens.get_rect(), lens._target)


if __name__ == '__main__':
    unittest.main()
