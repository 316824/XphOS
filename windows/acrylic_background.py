"""Native Windows 11 desktop acrylic, owned entirely by DWM composition."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import weakref

from PySide6.QtCore import QObject, QEvent, QTimer
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid


DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMWCP_ROUND = 2
DWMSBT_NONE = 1
DWMSBT_TRANSIENTWINDOW = 3
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x80000
WCA_ACCENT_POLICY = 19
ACCENT_DISABLED = 0
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
WM_SETTINGCHANGE = 0x001A
WM_DWMCOMPOSITIONCHANGED = 0x031E


class _Margins(ctypes.Structure):
    _fields_ = [('left', ctypes.c_int), ('right', ctypes.c_int),
                ('top', ctypes.c_int), ('bottom', ctypes.c_int)]


class _HighContrast(ctypes.Structure):
    _fields_ = [('size', wintypes.UINT), ('flags', wintypes.DWORD),
                ('scheme', wintypes.LPWSTR)]


class _AccentPolicy(ctypes.Structure):
    _fields_ = [('state', ctypes.c_int), ('flags', ctypes.c_int),
                ('gradient_color', wintypes.DWORD), ('animation_id', ctypes.c_int)]


class _CompositionAttribute(ctypes.Structure):
    _fields_ = [('attribute', ctypes.c_int), ('data', ctypes.c_void_p),
                ('size', ctypes.c_size_t)]


class WindowsAcrylic:
    """Compose an acrylic material behind an ordinary, non-layered HWND."""

    def __init__(self):
        self.dwm = None
        self.set_composition_attribute = None
        self._accent = False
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
            setter = getattr(self.user32, 'SetWindowCompositionAttribute', None)
            if setter is not None:
                setter.argtypes = [wintypes.HWND, ctypes.POINTER(_CompositionAttribute)]
                setter.restype = wintypes.BOOL
                self.set_composition_attribute = setter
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

    def _set_accent(self, hwnd, state, tint=0):
        if self.set_composition_attribute is None:
            return False
        policy = _AccentPolicy(state, 0, tint, 0)
        attribute = _CompositionAttribute(WCA_ACCENT_POLICY, ctypes.addressof(policy),
                                          ctypes.sizeof(policy))
        return bool(self.set_composition_attribute(hwnd, ctypes.byref(attribute)))

    def apply(self, hwnd, dark):
        if (self.dwm is None or not hwnd
                or self.user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_LAYERED):
            return False
        self._attribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, int(dark))
        self._attribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND)
        # Accent acrylic samples the actual desktop below this window. The
        # system-backdrop attribute alone can produce a solid fallback even
        # when transparency is enabled. ABGR tints keep text legible.
        tint = 0xA0241B14 if dark else 0xCCFFF7EE
        self._attribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_NONE)
        self.dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(_Margins()))
        if self._set_accent(hwnd, ACCENT_ENABLE_ACRYLICBLURBEHIND, tint):
            self._accent = True
            return True
        if self._accent:
            self._set_accent(hwnd, ACCENT_DISABLED)
        self._accent = False
        margins = _Margins(-1, -1, -1, -1)
        if (self.dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins)) == 0
                and self._attribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_TRANSIENTWINDOW)):
            return True
        self.remove(hwnd)
        return False

    def remove(self, hwnd):
        if self.dwm is None or not hwnd:
            return
        if self._accent:
            self._set_accent(hwnd, ACCENT_DISABLED)
            self._accent = False
        self._attribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_NONE)
        self._attribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 0)
        self._attribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, 0)
        self.dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(_Margins()))


class AcrylicBackground(QObject):
    """Follow the Windows transparency preference on the default theme."""

    def __init__(self, window, *, native=None):
        super().__init__(window)
        self._window_ref = weakref.ref(window)
        self.native = native if native is not None else WindowsAcrylic()
        self.active = False
        self._applied = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._window_changed)
        window.installEventFilter(self)

    @property
    def window(self):
        return self._window_ref()

    def eligible(self):
        window = self.window
        if window is None or not isValid(window):
            return False
        store = window.background_store
        return (window.reward_skin == 'default'
                and (store is None or (not store.has_custom() and store.mode() == 'default')))

    def eventFilter(self, obj, event):
        if (event.type() in (QEvent.Type.Show, QEvent.Type.WinIdChange, QEvent.Type.WindowActivate,
                             QEvent.Type.ApplicationPaletteChange, QEvent.Type.ThemeChange)
                and isValid(self.timer)):
            self.timer.start(0)
        return False

    def _window_changed(self):
        self.refresh(force=True)

    def native_message(self, event_type, message):
        if event_type == b'windows_generic_MSG' and message and isValid(self.timer):
            event = wintypes.MSG.from_address(int(message))
            if event.message in (WM_SETTINGCHANGE, WM_DWMCOMPOSITIONCHANGED):
                self.timer.start(0)

    def refresh(self, *, force=False):
        window = self.window
        if window is None or not isValid(window):
            return
        wanted = self.eligible() and self.native.available()
        hwnd = int(window.winId()) if window.windowHandle() is not None else None
        key = (hwnd, bool(window._dark)) if wanted and hwnd and window.isVisible() else None
        active = self.active
        if key is None or force or self._applied != key:
            if self._applied is not None and key is None and hwnd == self._applied[0]:
                self.native.remove(hwnd)
            if key is not None and not window.mask().isEmpty():
                window.clearMask()
            active = bool(key and self.native.apply(*key))
            self._applied = key if active else None
            # Reinstate the normal mask when the first attempt failed.
            if key is not None and not active and not self.active:
                from window_chrome import _apply_round_mask
                _apply_round_mask(window)
        if active != self.active:
            self.active = active
            window.setProperty('acrylicBackground', active)
            from window_chrome import _apply_round_mask
            _apply_round_mask(window)
            window.style().unpolish(window)
            window.style().polish(window)
            window.update()
