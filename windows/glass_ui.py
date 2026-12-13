"""Native Qt glass surfaces and bounded, optional interface motion.

Visual direction: bilalgursen/liquid-glass (MIT). This is a Qt adaptation;
no web renderer or downloaded decoration is needed at runtime.
"""
import os
import time
from weakref import WeakSet

from PySide6.QtCore import (QEasingCurve, QEvent, QObject, Signal, QSignalBlocker,
    QParallelAnimationGroup, QPoint, QPropertyAnimation, Qt, QTimer, QUrl)
from PySide6.QtGui import QDesktopServices, QPainter
from PySide6.QtWidgets import (QAbstractButton, QAbstractSpinBox, QApplication,
    QComboBox, QDialog, QGraphicsOpacityEffect, QLineEdit, QMenu, QMessageBox,
    QSlider, QTabBar, QWidget)
from shiboken6 import isValid
from glass_interactions import FeedbackOverlay as _FeedbackOverlay, SelectionLens


ANIMATION_KEY = 'ui/animations_enabled'
OPEN_MS = 225
CLOSE_MS = 175
CONTENT_MS = 250
RISE_PX = 10
_FEEDBACK_EVENTS = frozenset((
    QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.MouseButtonPress,
    QEvent.Type.MouseButtonRelease, QEvent.Type.MouseMove,
    QEvent.Type.FocusIn, QEvent.Type.FocusOut,
))


def _truth(value):
    if isinstance(value, str):
        return value.strip().lower() not in {'0', 'false', 'no', 'off', ''}
    return bool(value)


def system_reduced_motion():
    """Follow Windows' 'Show animations in Windows' accessibility setting."""
    if os.name != 'nt':
        return False
    try:
        import ctypes
        from ctypes import wintypes
        enabled = wintypes.BOOL(True)
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return not bool(enabled.value)
    except (AttributeError, OSError, ValueError):
        pass
    return False


def animations_enabled(widget=None):
    app = QApplication.instance()
    manager = getattr(app, '_xphos_glass_manager', None) if app else None
    # Test-only window construction and imported tools retain immediate Qt
    # semantics until the application explicitly installs the presentation.
    return bool(manager and manager.enabled())


def _read_setting(settings):
    if settings is None:
        return True
    if hasattr(settings, 'get_setting'):
        return _truth(settings.get_setting(ANIMATION_KEY, True))
    return _truth(settings.value(ANIMATION_KEY, True))


def _write_setting(settings, enabled):
    if settings is None:
        return
    if hasattr(settings, 'set_setting'):
        settings.set_setting(ANIMATION_KEY, bool(enabled))
    else:
        settings.setValue(ANIMATION_KEY, bool(enabled))


class SurfaceMotion(QObject):
    """Only holds an opacity effect during a running transition."""
    def __init__(self, widget):
        super().__init__(widget)
        self.widget = widget
        self.group = None
        self.effect = None
        self.final_pos = None
        self.callback = None

    def _clear_effect(self):
        widget = self.widget
        if isValid(widget) and self.effect is not None:
            if widget.graphicsEffect() is self.effect:
                widget.setGraphicsEffect(None)
        self.effect = None

    def stop(self, finish=False):
        callback, self.callback = self.callback, None
        if self.group is not None:
            self.group.stop()
            self.group.deleteLater()
            self.group = None
        self._clear_effect()
        if isValid(self.widget) and self.final_pos is not None:
            self.widget.move(self.final_pos)
        self.final_pos = None
        if finish and callback and isValid(self.widget):
            callback()

    def run(self, opening, callback=None):
        widget = self.widget
        self.stop()
        if not isValid(widget):
            return
        if not animations_enabled(widget) or not widget.isVisible():
            if callback:
                callback()
            return
        self.callback = callback
        self.final_pos = QPoint(widget.pos())
        group = QParallelAnimationGroup(self)
        duration = OPEN_MS if opening else CLOSE_MS
        curve = QEasingCurve.Type.OutCubic if opening else QEasingCurve.Type.InCubic
        # A pre-existing effect belongs to that window. Never replace it with
        # an opacity effect, since Qt would delete the window's effect.
        if widget.graphicsEffect() is None and not widget.property('glassOpacityDisabled'):
            self.effect = QGraphicsOpacityEffect(widget)
            widget.setGraphicsEffect(self.effect)
            opacity = QPropertyAnimation(self.effect, b'opacity', group)
            opacity.setDuration(duration)
            opacity.setEasingCurve(curve)
            opacity.setStartValue(0.0 if opening else 1.0)
            opacity.setEndValue(1.0 if opening else 0.0)
            self.effect.setOpacity(0.0 if opening else 1.0)
            group.addAnimation(opacity)
        position = QPropertyAnimation(widget, b'pos', group)
        position.setDuration(duration)
        position.setEasingCurve(curve)
        position.setStartValue(self.final_pos + QPoint(0, RISE_PX) if opening else self.final_pos)
        position.setEndValue(self.final_pos if opening else self.final_pos + QPoint(0, RISE_PX))
        if opening:
            widget.move(self.final_pos + QPoint(0, RISE_PX))
        group.addAnimation(position)
        self.group = group
        group.finished.connect(self._finished)
        group.start()

    def _finished(self):
        callback, self.callback = self.callback, None
        group, self.group = self.group, None
        self._clear_effect()
        if isValid(self.widget) and self.final_pos is not None:
            self.widget.move(self.final_pos)
        self.final_pos = None
        if group is not None:
            group.deleteLater()
        if callback and isValid(self.widget):
            callback()


class _MotionDialogMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._glass_motion = SurfaceMotion(self)
        self._glass_closing = False
        self._glass_finalizing = False
        self._glass_close_pass = False

    def showEvent(self, event):
        self._glass_closing = False
        super().showEvent(event)
        if self.isWindow():
            self._glass_motion.run(True)

    def hideEvent(self, event):
        self._glass_motion.stop()
        self._glass_closing = False
        super().hideEvent(event)

    def done(self, result):
        if (self._glass_finalizing or not self.isVisible() or not self.isWindow()
                or not animations_enabled(self)):
            self._glass_motion.stop()
            return super().done(result)
        if self._glass_closing:
            return
        self._glass_closing = True

        def finish():
            self._glass_finalizing = True
            try:
                super(_MotionDialogMixin, self).done(result)
            finally:
                if isValid(self):
                    self._glass_finalizing = False
                    self._glass_closing = False
        self._glass_motion.run(False, finish)

    def closeEvent(self, event):
        if self._glass_close_pass or self._glass_finalizing or not animations_enabled(self):
            return super().closeEvent(event)
        event.ignore()
        if self._glass_closing:
            return
        self._glass_closing = True

        def finish():
            self._glass_close_pass = True
            self._glass_finalizing = True
            try:
                self.close()
            finally:
                if isValid(self):
                    self._glass_close_pass = False
                    self._glass_finalizing = False
                    self._glass_closing = False
        self._glass_motion.run(False, finish)


class GlassDialog(_MotionDialogMixin, QDialog):
    """QDialog result/exec semantics with a completed close transition."""
    def accept(self):
        self.done(QDialog.DialogCode.Accepted)

    def reject(self):
        self.done(QDialog.DialogCode.Rejected)


class GlassMessageBox(_MotionDialogMixin, QMessageBox):
    """Native message-box buttons and result values, with the same motion."""
    @classmethod
    def _static(cls, icon, parent, title, text, buttons, defaultButton):
        dialog = cls(icon, title, text, buttons, parent)
        if defaultButton != QMessageBox.StandardButton.NoButton:
            dialog.setDefaultButton(defaultButton)
        try:
            return QMessageBox.StandardButton(dialog.exec())
        finally:
            dialog.deleteLater()

    @classmethod
    def information(cls, parent, title, text, buttons=QMessageBox.StandardButton.Ok,
                    defaultButton=QMessageBox.StandardButton.NoButton):
        return cls._static(QMessageBox.Icon.Information, parent, title, text, buttons, defaultButton)

    @classmethod
    def warning(cls, parent, title, text, buttons=QMessageBox.StandardButton.Ok,
                defaultButton=QMessageBox.StandardButton.NoButton):
        return cls._static(QMessageBox.Icon.Warning, parent, title, text, buttons, defaultButton)

    @classmethod
    def critical(cls, parent, title, text, buttons=QMessageBox.StandardButton.Ok,
                 defaultButton=QMessageBox.StandardButton.NoButton):
        return cls._static(QMessageBox.Icon.Critical, parent, title, text, buttons, defaultButton)

    @classmethod
    def question(cls, parent, title, text,
                 buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                 defaultButton=QMessageBox.StandardButton.NoButton):
        return cls._static(QMessageBox.Icon.Question, parent, title, text, buttons, defaultButton)


class GlassPresentation(QObject):
    motion_changed = Signal()

    def __init__(self, app, settings=None, force_motion=False):
        super().__init__(app)
        self.app = app
        self.settings = settings
        self.user_enabled = _read_setting(settings)
        self.force_motion = bool(force_motion)
        self._motion_checked_at = 0.0
        self._reduced = False
        self._feedback = WeakSet()
        self._lenses = WeakSet()
        self._policy_enabled = None
        self._message_box_methods = {}
        # Keep the public Qt type and every existing call/mock site intact.
        # Real desktop static dialogs use the animated subclass; offscreen
        # tests retain their original, immediately mockable Qt API.
        if app.platformName() not in {'offscreen', 'minimal'}:
            for name in ('information', 'warning', 'critical', 'question'):
                self._message_box_methods[name] = getattr(QMessageBox, name)
                setattr(QMessageBox, name, getattr(GlassMessageBox, name))
            app.aboutToQuit.connect(self._restore_message_boxes)
        app.installEventFilter(self)
        # Check a changed Windows preference even while the UI is idle. This
        # timer only updates policy; download/progress timers are untouched.
        self.policy_timer = QTimer(self)
        self.policy_timer.setInterval(2000)
        self.policy_timer.timeout.connect(self.refresh_policy)
        self.policy_timer.start()

    def _restore_message_boxes(self):
        for name, original in self._message_box_methods.items():
            if getattr(QMessageBox, name) == getattr(GlassMessageBox, name):
                setattr(QMessageBox, name, original)
        self._message_box_methods.clear()

    def refresh_policy(self):
        self._motion_checked_at = 0.0
        return self.enabled()

    def reduced_motion(self):
        self.enabled()
        return self._reduced

    def enabled(self):
        now = time.monotonic()
        if now-self._motion_checked_at > 2.0:
            self._reduced = system_reduced_motion()
            self._motion_checked_at = now
        platform_has_motion = self.force_motion or self.app.platformName() not in {'offscreen', 'minimal'}
        effective = self.user_enabled and platform_has_motion and not self._reduced
        if effective != self._policy_enabled:
            self._policy_enabled = effective
            self.app.setProperty('xphosAnimationsEnabled', effective)
            if not effective:
                self._settle_all()
            self.motion_changed.emit()
        return effective

    def set_enabled(self, enabled):
        self.user_enabled = bool(enabled)
        _write_setting(self.settings, self.user_enabled)
        self.refresh_policy()
        self.motion_changed.emit()

    def _settle_all(self):
        for widget in self.app.allWidgets():
            if not isValid(widget):
                continue
            surface = getattr(widget, '_glass_motion', None)
            if surface and isValid(surface):
                surface.stop(finish=True)
            settle = getattr(widget, '_settle_motion', None)
            if callable(settle):
                settle()
            overlay = getattr(widget, '_glass_content_overlay', None)
            if overlay is not None and isValid(overlay):
                overlay.finish()
        for feedback in list(self._feedback):
            if isValid(feedback):
                feedback.settle()
        for lens in list(self._lenses):
            if isValid(lens):
                lens.settle()

    def _selection(self, control):
        """Animate an existing exclusive choice, without changing its value."""
        if isinstance(control, QTabBar):
            if getattr(control, '_glass_lens', None) is None:
                lens = SelectionLens(control, self.enabled)
                control._glass_lens = lens
                self._lenses.add(lens)
                def update(index):
                    if isValid(control) and 0 <= index < control.count():
                        lens.travel(control.tabRect(index))
                control.currentChanged.connect(update)
                update(control.currentIndex())
            return
        if not isinstance(control, QAbstractButton) or not control.isCheckable():
            return
        group = control.group()
        if group is None or not group.exclusive():
            return
        buttons = group.buttons()
        parent = control.parentWidget()
        if len(buttons) < 2 or parent is None or any(b.parentWidget() is not parent for b in buttons):
            return
        if getattr(group, '_glass_lens', None) is None:
            lens = SelectionLens(parent, self.enabled)
            group._glass_lens = lens
            self._lenses.add(lens)
            def update(button, checked):
                if checked and isValid(button):
                    lens.travel(button.geometry())
            group.buttonToggled.connect(update)
            if group.checkedButton() is not None:
                lens.travel(group.checkedButton().geometry())

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind not in _FEEDBACK_EVENTS and kind not in (QEvent.Type.Show, QEvent.Type.Close):
            return False
        if not isinstance(watched, QWidget):
            return False
        if kind == QEvent.Type.Show:
            self._selection(watched)
        # Policy changes are delivered by the settings action and policy timer.
        # Avoid a system query on every mouse movement or large list relayout.
        if not self._policy_enabled:
            return False
        if kind == QEvent.Type.Show and watched.isWindow():
            if isinstance(watched, (QDialog, QMenu)) and not isinstance(watched, _MotionDialogMixin):
                surface = getattr(watched, '_glass_motion', None)
                if surface is None:
                    surface = SurfaceMotion(watched)
                    watched._glass_motion = surface
                surface.run(True)
        elif kind == QEvent.Type.Close and watched.isWindow():
            if (isinstance(watched, QDialog) and not isinstance(watched, _MotionDialogMixin)
                    and not watched.property('glassClosePass') and self.enabled()):
                event.ignore()
                surface = getattr(watched, '_glass_motion', None)
                if surface is None:
                    surface = SurfaceMotion(watched)
                    watched._glass_motion = surface
                if not surface.callback:
                    def finish():
                        if isValid(watched):
                            watched.setProperty('glassClosePass', True)
                            watched.close()
                            if isValid(watched):
                                watched.setProperty('glassClosePass', False)
                    surface.run(False, finish)
                return True
        elif kind in _FEEDBACK_EVENTS:
            eligible = isinstance(watched, (QAbstractButton, QLineEdit, QComboBox, QSlider, QAbstractSpinBox))
            if eligible and watched.isEnabled() and not watched.property('glassFeedbackDisabled'):
                feedback = getattr(watched, '_glass_feedback', None)
                if feedback is None:
                    feedback = _FeedbackOverlay(watched)
                    watched._glass_feedback = feedback
                    self._feedback.add(feedback)
                    watched.setMouseTracking(True)
                if kind in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress, QEvent.Type.Enter):
                    feedback.point_at(event.position())
                    if kind == QEvent.Type.MouseMove and feedback.isVisible():
                        return False
                pressed = (kind == QEvent.Type.MouseButtonPress or
                           feedback._pressed and kind not in (QEvent.Type.MouseButtonRelease, QEvent.Type.FocusOut))
                active = pressed or watched.underMouse() or watched.hasFocus()
                feedback.transition(1.0 if active else 0.0, pressed)
        return False


def install_glass(app=None, settings=None, force_motion=None):
    """Call once after QApplication creation; settings can be attached later."""
    app = app or QApplication.instance()
    if app is None:
        raise RuntimeError('Create QApplication before installing glass presentation')
    manager = getattr(app, '_xphos_glass_manager', None)
    if manager is None:
        manager = GlassPresentation(app, settings, bool(force_motion))
        app._xphos_glass_manager = manager
    elif settings is not None:
        manager.settings = settings
        manager.user_enabled = _read_setting(settings)
    if force_motion is not None:
        manager.force_motion = bool(force_motion)
    manager.refresh_policy()
    return manager


def set_animations_enabled(app, enabled):
    install_glass(app).set_enabled(enabled)


def bind_motion_menu(menu, action, app, settings, on_preference=None):
    """Show effective accessibility policy without erasing the user's choice."""
    action.setCheckable(True)
    system_action = menu.addAction('打开 Windows 动画设置…')
    system_action.triggered.connect(
        lambda: QDesktopServices.openUrl(QUrl('ms-settings:easeofaccess-visualeffects')))

    def refresh():
        if not isValid(action) or not isValid(system_action):
            return
        manager = getattr(app, '_xphos_glass_manager', None)
        reduced = manager.reduced_motion() if manager else system_reduced_motion()
        preference = manager.user_enabled if manager else _read_setting(settings)
        blocker = QSignalBlocker(action)
        action.setText('界面动效（系统已关闭）' if reduced else '界面动效')
        action.setChecked(preference and not reduced)
        action.setEnabled(not reduced)
        action.setToolTip('Windows 已减少动画；开启系统动画后可使用此开关。' if reduced else '控制按钮、切换、弹窗、翻页与盖章动效')
        del blocker
        system_action.setVisible(reduced and os.name == 'nt')

    def toggle(enabled):
        _write_setting(settings, enabled)
        manager = install_glass(app)
        manager.set_enabled(enabled)
        if on_preference:
            on_preference(bool(enabled))
        refresh()

    def opening():
        manager = getattr(app, '_xphos_glass_manager', None)
        if manager:
            manager.refresh_policy()
        refresh()

    action.toggled.connect(toggle)
    menu.aboutToShow.connect(opening)
    manager = getattr(app, '_xphos_glass_manager', None)
    if manager:
        manager.motion_changed.connect(refresh)
    refresh()
    return system_action


class _ContentOverlay(QWidget):
    def __init__(self, widget, snapshot):
        super().__init__(widget)
        self.snapshot = snapshot
        self.setGeometry(widget.rect())
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def finish(self):
        if hasattr(self, 'animation'):
            self.animation.stop()
        self.setGraphicsEffect(None)
        widget = self.parentWidget()
        if widget is not None and getattr(widget, '_glass_content_overlay', None) is self:
            widget._glass_content_overlay = None
        self.hide()
        self.deleteLater()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(self.rect(), self.snapshot)
        painter.end()


def animate_content(widget, change, duration=CONTENT_MS):
    """Capture once, change now, then reveal the new contents for 250 ms."""
    previous = getattr(widget, '_glass_content_overlay', None)
    if previous is not None and isValid(previous):
        previous.finish()
    if not animations_enabled(widget) or not widget.isVisible():
        change()
        return None
    snapshot = widget.grab()
    change()
    overlay = _ContentOverlay(widget, snapshot)
    widget._glass_content_overlay = overlay
    effect = QGraphicsOpacityEffect(overlay)
    overlay.setGraphicsEffect(effect)
    animation = QPropertyAnimation(effect, b'opacity', overlay)
    animation.setDuration(max(200, min(300, int(duration))))
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)
    animation.setStartValue(1.0)
    animation.setEndValue(0.0)
    overlay.animation = animation
    def finished():
        if isValid(overlay):
            overlay.finish()
    animation.finished.connect(finished)
    overlay.show()
    overlay.raise_()
    animation.start()
    return animation


def glass_stylesheet(dark=True):
    """Layer after the existing theme, without changing layout or text sizes."""
    if dark:
        surface, lower, rim, field, text, muted = (
            'rgba(53,69,94,218)', 'rgba(23,32,48,238)', 'rgba(174,205,245,54)',
            'rgba(12,22,37,174)', '#edf5ff', '#a7bad2')
    else:
        surface, lower, rim, field, text, muted = (
            'rgba(255,255,255,238)', 'rgba(228,239,253,218)', 'rgba(112,151,207,70)',
            'rgba(250,253,255,210)', '#203349', '#627b97')
    return f'''
        QFrame#mainCard,QFrame#taskCard,QFrame#logCard,QFrame#queueCard {{
            background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 {surface},stop:1 {lower});
            border:1px solid {rim};border-radius:19px;
        }}
        QFrame#queueItem {{border:1px solid {rim};border-radius:12px;}}
        QLineEdit,QComboBox,QSpinBox,QDoubleSpinBox,QDateTimeEdit {{
            border:1px solid {rim};color:{text};
        }}
        QPushButton,QToolButton {{
            background:qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 {surface},stop:1 {lower});
            border:1px solid {rim};color:{text};
        }}
        QPushButton:disabled,QToolButton:disabled {{color:{muted};}}
        QMenu {{background:{lower};border:1px solid {rim};border-radius:12px;padding:7px;}}
        QMenu::item:selected {{background:{surface};border-radius:7px;}}
        QToolTip {{background:{lower};color:{text};border:1px solid {rim};border-radius:8px;padding:8px;}}
        QProgressBar {{background:{field};border:1px solid {rim};border-radius:7px;text-align:center;}}
        QProgressBar::chunk {{background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #88c8ff,stop:1 #b3a3f8);border-radius:6px;}}
    '''
