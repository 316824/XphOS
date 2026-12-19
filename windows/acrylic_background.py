"""Native Windows 11 desktop acrylic, owned entirely by DWM composition."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import weakref

from PySide6.QtCore import QObject, QEvent, QSignalBlocker, QTimer
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid


PREFERENCE = 'ui/desktop_acrylic'
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMWCP_ROUND = 2
DWMSBT_NONE = 1
DWMSBT_TRANSIENTWINDOW = 3
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x80000


class _Margins(ctypes.Structure):
    _fields_ = [('left', ctypes.c_int), ('right', ctypes.c_int),
                ('top', ctypes.c_int), ('bottom', ctypes.c_int)]


class _HighContrast(ctypes.Structure):
    _fields_ = [('size', wintypes.UINT), ('flags', wintypes.DWORD),
                ('scheme', wintypes.LPWSTR)]


class WindowsAcrylic:
    """Configure only non-layered HWNDs via the documented DWM API."""

    def __init__(self):
        self.dwm = None
        if (sys.platform != 'win32' or QApplication.platformName() != 'windows'
                or sys.getwindowsversion().build < 22621):
            return
        try:
            dwm = ctypes.WinDLL('dwmapi')
            dwm.DwmIsCompositionEnabled.argtypes = [ctypes.POINTER(wintypes.BOOL)]
            dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                                  ctypes.c_void_p, wintypes.DWORD]
            dwm.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.POINTER(_Margins)]
            for method in (dwm.DwmIsCompositionEnabled, dwm.DwmSetWindowAttribute,
                           dwm.DwmExtendFrameIntoClientArea):
                method.restype = ctypes.c_long
            self.user32 = ctypes.WinDLL('user32')
            self.user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            self.user32.GetWindowLongW.restype = ctypes.c_long
            self.user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT,
                                                           ctypes.c_void_p, wintypes.UINT]
            self.user32.SystemParametersInfoW.restype = wintypes.BOOL
            self.dwm = dwm
        except (AttributeError, OSError):
            pass

    def available(self):
        if self.dwm is None:
            return False
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                'Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize') as key:
                if not winreg.QueryValueEx(key, 'EnableTransparency')[0]:
                    return False
        except OSError:
            # The preference may not exist on a fresh Windows profile.
            pass
        enabled = wintypes.BOOL()
        if self.dwm.DwmIsCompositionEnabled(ctypes.byref(enabled)) != 0 or not enabled.value:
            return False
        contrast = _HighContrast()
        contrast.size = ctypes.sizeof(contrast)
        if self.user32.SystemParametersInfoW(0x0042, contrast.size, ctypes.byref(contrast), 0):
            if contrast.flags & 1:
                return False
        return True

    def _attribute(self, hwnd, key, value):
        argument = ctypes.c_int(value)
        return self.dwm.DwmSetWindowAttribute(hwnd, key, ctypes.byref(argument),
                                               ctypes.sizeof(argument)) == 0

    def apply(self, hwnd, dark):
        if (self.dwm is None or not hwnd
                or self.user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_LAYERED):
            return False
        # A black client surface with extended frame margins reveals the
        # system material, while Qt's ordinary non-layered controls stay crisp.
        self._attribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, int(dark))
        self._attribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND)
        margins = _Margins(-1, -1, -1, -1)
        if (self.dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins)) == 0
                and self._attribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_TRANSIENTWINDOW)):
            return True
        self.remove(hwnd)
        return False

    def remove(self, hwnd):
        if self.dwm is None or not hwnd:
            return
        self._attribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_NONE)
        self._attribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 0)
        self._attribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, 0)
        self.dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(_Margins()))


_LABELS = {
    '简体中文': ('开启亚克力背景', '关闭亚克力背景', '请先移除自定义背景并使用默认主题',
                 '当前系统或透明效果设置不支持原生亚克力'),
    '繁體中文': ('開啟壓克力背景', '關閉壓克力背景', '請先移除自訂背景並使用預設主題',
                 '目前系統或透明效果設定不支援原生壓克力'),
    'English': ('Enable acrylic backdrop', 'Disable acrylic backdrop', 'Remove custom backgrounds and use the default theme first',
                'Native acrylic is unavailable with the current system or transparency settings'),
    '日本語': ('アクリル背景を有効にする', 'アクリル背景を無効にする', 'カスタム背景を削除して既定のテーマに戻してください',
                '現在のシステムまたは透明効果設定ではアクリルを利用できません'),
}


class AcrylicBackground(QObject):
    """Persist preference separately from the custom/reward background."""

    def __init__(self, window, *, native=None):
        super().__init__(window)
        self._window_ref = weakref.ref(window)
        self.native = native if native is not None else WindowsAcrylic()
        self.active = False
        self._applied = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._window_changed)
        window.acrylic_button.clicked.connect(self.toggle)
        window.installEventFilter(self)

    @property
    def window(self):
        return self._window_ref()

    @property
    def button(self):
        return self.window.acrylic_button

    def eligible(self):
        window = self.window
        if window is None or not isValid(window):
            return False
        store = window.background_store
        return (window.reward_skin == 'default'
                and (store is None or (not store.has_custom() and store.mode() == 'default')))

    def eventFilter(self, obj, event):
        if (event.type() in (QEvent.Type.Show, QEvent.Type.WinIdChange, QEvent.Type.WindowActivate,
                             QEvent.Type.ApplicationPaletteChange) and isValid(self.timer)):
            self.timer.start(0)
        return False

    def _window_changed(self):
        self.refresh(force=True)

    def toggle(self, checked):
        if self.eligible() and self.native.available():
            self.window.settings.setValue(PREFERENCE, bool(checked))
        self.refresh()

    def refresh(self, *, force=False):
        window = self.window
        if window is None or not isValid(window) or not isValid(self.button):
            return
        eligible = self.eligible()
        supported = self.native.available()
        wanted = eligible and supported and window.settings.value(PREFERENCE, False, type=bool)
        key = (int(window.winId()), bool(window._dark)) if wanted and window.isVisible() else None
        active = self.active
        if key is None or force or self._applied != key:
            if self._applied is not None and key is None:
                # If Qt already destroyed the HWND, do not use its stale ID.
                if window.windowHandle() is not None:
                    self.native.remove(int(window.winId()))
            active = bool(key and self.native.apply(*key))
            self._applied = key if active else None
        if active != self.active:
            self.active = active
            window.setProperty('acrylicBackground', active)
            from window_chrome import _apply_round_mask
            _apply_round_mask(window)
            window.style().unpolish(window)
            window.style().polish(window)
            window.update()
        labels = _LABELS.get(window.lang, _LABELS['简体中文'])
        blocked = QSignalBlocker(self.button)
        # The button reflects the currently displayed material.
        checked = bool(wanted and (self.active or not window.isVisible()))
        self.button.setChecked(checked)
        self.button.setEnabled(eligible and supported)
        del blocked
        unavailable = not supported or (key is not None and not active)
        text = labels[2] if not eligible else labels[3] if unavailable else labels[int(checked)]
        self.button.setToolTip(text)
        self.button.setAccessibleName(text)
        if hasattr(window, 'palette_tokens'):
            from desktop_visuals import icon
            color = window.palette_tokens['glow' if checked else 'muted']
            self.button.setIcon(icon('acrylic', color))
