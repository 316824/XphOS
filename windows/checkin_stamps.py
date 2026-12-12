"""A daily visual keepsake; the existing check-in ledger remains authoritative."""
from datetime import date
from pathlib import Path
import random
import sys

from PySide6.QtCore import Property, QDate, QEasingCurve, QPropertyAnimation, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPen
from PySide6.QtWidgets import QCalendarWidget, QLabel

STAMPS=('cathead_butter.ico','cathead_calico.ico','cathead_mint.ico')


def stamp_path(name):
    if name not in STAMPS:
        raise ValueError('Unknown check-in stamp')
    return Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parent))/'assets'/name


def month_stamps(store, month):
    date.fromisoformat(month+'-01')
    raw=store.get_setting('ui/checkin-stamps/'+month,{})
    if not isinstance(raw,dict):
        return {}
    result={}
    for day,name in list(raw.items())[:31]:
        try:
            valid=date.fromisoformat(day)
        except (ValueError,TypeError):
            continue
        if valid.isoformat().startswith(month+'-') and name in STAMPS:
            result[day]=name
    return result


def ensure_stamp(store, day, *, choose=None):
    day=date.fromisoformat(str(day)).isoformat()
    values=month_stamps(store,day[:7])
    if day in values:
        return values[day]
    name=(choose or random.SystemRandom().choice)(STAMPS)
    if name not in STAMPS:
        raise ValueError('Stamp chooser returned an unknown asset')
    values[day]=name
    store.set_setting('ui/checkin-stamps/'+day[:7],values)
    return name


def ensure_month_stamps(store, month, checked_days):
    values=month_stamps(store,month)
    changed=False
    for day in sorted(checked_days):
        if day.startswith(month+'-') and day not in values:
            values[day]=random.SystemRandom().choice(STAMPS)
            changed=True
    if changed:
        store.set_setting('ui/checkin-stamps/'+month,values)
    return values


class StampedCalendar(QCalendarWidget):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.stamps={}
        self._stamp_icons={name:QIcon(str(stamp_path(name))) for name in STAMPS}
        self._stamp_progress=1.0
        self._animating_day=None
        self.stamp_animation=QPropertyAnimation(self,b'stampProgress',self)
        self.stamp_animation.setDuration(320)
        self.stamp_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    def get_stamp_progress(self):return self._stamp_progress
    def set_stamp_progress(self,value):
        self._stamp_progress=float(value)
        if self._animating_day:self.updateCell(QDate.fromString(self._animating_day,'yyyy-MM-dd'))
    stampProgress=Property(float,get_stamp_progress,set_stamp_progress)

    def animate_stamp(self,day):
        self.stamp_animation.stop()
        self._animating_day=str(day)
        self._stamp_progress=1.0
        when=QDate.fromString(str(day),'yyyy-MM-dd')
        if when.isValid():
            self.setCurrentPage(when.year(),when.month())
            self.setSelectedDate(when)
        from glass_ui import animations_enabled
        if animations_enabled(self):
            self.stamp_animation.setStartValue(0.0)
            self.stamp_animation.setEndValue(1.0)
            self.stamp_animation.start()
        self.updateCells()

    def set_stamps(self,values):
        self.stamps={day:name for day,name in values.items() if name in STAMPS}
        self.updateCells()

    def _settle_motion(self):
        self.stamp_animation.stop()
        self._stamp_progress=1.0
        self.updateCells()

    def paintCell(self,painter,rect,day):
        name=self.stamps.get(day.toString('yyyy-MM-dd'))
        if name not in STAMPS:
            return super().paintCell(painter,rect,day)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark=self.palette().color(QPalette.ColorRole.Base).lightness()<128
        # Own the entire checked cell paint, including the selected date. The
        # transparent icon sits directly on the calendar surface: no native
        # selection, date format fill or decorative frame is painted beneath.
        progress=self._stamp_progress if self._animating_day==day.toString('yyyy-MM-dd') else 1.0
        if progress<1:
            # The date fades underneath the landing stamp, then is not drawn.
            painter.setOpacity(1-progress)
            painter.setPen(QColor('#c5cdd8' if dark else '#74808d'))
            painter.drawText(rect,Qt.AlignmentFlag.AlignCenter,str(day.day()))
        side=max(14,min(34,rect.height()-5,rect.width()-10))
        side=round(side*(1.55-.55*progress))
        pixmap=self._stamp_icons[name].pixmap(side,side)
        painter.setOpacity(progress)
        painter.drawPixmap(rect.center().x()-pixmap.width()//2,
            rect.center().y()-pixmap.height()//2-round(7*(1-progress)),pixmap)
        painter.restore()


class StampPreview(QLabel):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setFixedSize(56,56)
        self.name=None;self._zoom=1.0
        self.animation=QPropertyAnimation(self,b'zoom',self)
        self.animation.setDuration(220)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.setAccessibleName('今日盖章印记')

    def get_zoom(self):return self._zoom
    def set_zoom(self,value):self._zoom=float(value);self.update()
    zoom=Property(float,get_zoom,set_zoom)

    def set_stamp(self,name,animate=False):
        self.animation.stop();self.name=name if name in STAMPS else None
        self._zoom=1.0
        self.setAccessibleDescription(name or '尚未盖章')
        from glass_ui import animations_enabled
        if animate and animations_enabled(self):
            self.animation.setStartValue(1.18);self.animation.setEndValue(1.0);self.animation.start()
        self.update()

    def _settle_motion(self):
        self.animation.stop()
        self._zoom=1.0
        self.update()

    def paintEvent(self,event):
        painter=QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(140,155,175,50),.8))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QRectF(self.rect()).adjusted(2,2,-2,-2))
        if self.name:
            side=round(38*self._zoom)
            image=QIcon(str(stamp_path(self.name))).pixmap(side,side)
            painter.drawPixmap((self.width()-image.width())//2,(self.height()-image.height())//2,image)
        else:
            painter.setPen(QColor(140,155,175,140))
            painter.drawText(self.rect(),Qt.AlignmentFlag.AlignCenter,'·')
        painter.end()
