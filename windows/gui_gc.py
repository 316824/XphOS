"""Keep cyclic Python GC on the Qt application thread.

Qt-owned objects must be released on their owning thread. Reference-counted
cleanup remains immediate, but CPython's automatic cycle collector can run
on a networking worker and break a cycle containing a GUI wrapper there.
"""
import gc
from PySide6.QtCore import QObject, QThread, QTimer, Slot


class GuiGarbageCollector(QObject):
    def __init__(self, application):
        super().__init__(application)
        self.was_enabled = gc.isenabled()
        self._closed = False
        self._rounds = 0
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.collect_if_needed)
        if self.was_enabled:
            gc.disable()
            self.timer.start()

    @Slot()
    def collect_if_needed(self):
        if self._closed or QThread.currentThread() != self.thread():
            return
        threshold = max(700, gc.get_threshold()[0])
        if gc.get_count()[0] >= threshold:
            gc.collect(0)
        self._rounds += 1
        if self._rounds >= 15:
            self._rounds = 0
            # Periodically release older cycles as well.
            gc.collect()

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.timer.stop()
        if self.was_enabled:
            gc.enable()


def install_gui_gc(application):
    guard = getattr(application, '_xphos_gui_gc', None)
    if guard is None or guard._closed:
        guard = GuiGarbageCollector(application)
        application._xphos_gui_gc = guard
    return guard
