"""Small native Qt press, pointer and selection responses; no rendered snapshots."""
from PySide6.QtCore import QEasingCurve, Property, QPropertyAnimation, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QAbstractButton, QWidget


def feedback_kind(control):
    explicit=control.property('glassFeedbackKind')
    if explicit in {'primary','tool','danger','switch','field','quiet'}:
        return explicit
    name=control.objectName().lower()
    if any(word in name for word in ('stop','delete','remove','danger')):
        return 'danger'
    if name in {'primarybutton','stampaction','pickerprimary'}:
        return 'primary'
    if isinstance(control,QAbstractButton):
        if control.isCheckable():return 'switch'
        if name=='toolbutton' or control.width()<=max(52,control.height()+8):return 'tool'
        return 'quiet'
    return 'field'


class FeedbackOverlay(QWidget):
    def __init__(self,control):
        super().__init__(control)
        self.kind=feedback_kind(control)
        self._level=0.0;self._press=0.0;self._pressed=False
        self.pointer=QRectF(control.rect()).center()
        self.setObjectName('glassFeedbackOverlay')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.animation=QPropertyAnimation(self,b'level',self)
        self.animation.setDuration(125)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.press_animation=QPropertyAnimation(self,b'pressLevel',self)
        self.animation.finished.connect(self._finish)
        self.hide()

    def _finish(self):
        if self._level<=0 and not self._pressed:self.hide()

    def get_level(self):return self._level
    def set_level(self,value):self._level=max(0.,min(1.,float(value)));self.update()
    level=Property(float,get_level,set_level)
    def get_press(self):return self._press
    def set_press(self,value):self._press=max(-.12,min(1.,float(value)));self.update()
    pressLevel=Property(float,get_press,set_press)

    def point_at(self,point):
        self.pointer=point
        if self.isVisible():self.update()

    def transition(self,level,pressed=False):
        self.setGeometry(self.parentWidget().rect())
        self.show();self.raise_()
        self.animation.stop();self.animation.setStartValue(self._level);self.animation.setEndValue(level);self.animation.start()
        if bool(pressed)!=self._pressed:
            self.press_animation.stop()
            self.press_animation.setDuration(110 if pressed else 150)
            curve=QEasingCurve.Type.OutBack if not pressed and self.kind=='primary' else QEasingCurve.Type.OutCubic
            self.press_animation.setEasingCurve(curve)
            # A fast click can arrive between two paint ticks. Preserve its
            # highlight on release even if the down transition never painted.
            start = self._press if pressed else max(self._press, .42)
            self.press_animation.setStartValue(start)
            self.press_animation.setEndValue(1.0 if pressed else 0.0)
            self.press_animation.start()
        self._pressed=bool(pressed)

    def settle(self):
        self.animation.stop();self.press_animation.stop()
        self._level=0.;self._press=0.;self._pressed=False;self.hide()

    def paintEvent(self,event):
        if self._level<=0:return
        painter=QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inset=1+self._press*(1.7 if self.kind=='primary' else .5)
        rect=QRectF(self.rect()).adjusted(inset,inset,-inset,-inset)
        radius=min(12.,rect.height()/2)
        if self.kind=='danger':
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(225,151,164,round(78*self._level)),1.0))
        elif self.kind in {'tool','field'}:
            gradient=QRadialGradient(self.pointer,max(24.,min(rect.width(),rect.height())*1.2))
            gradient.setColorAt(0,QColor(194,222,255,round(31*self._level)))
            gradient.setColorAt(1,QColor(148,190,245,0))
            painter.setBrush(gradient)
            painter.setPen(QPen(QColor(197,224,255,round(70*self._level)),.9))
        elif self.kind == 'primary':
            gradient = QRadialGradient(self.pointer, max(40., rect.width() * .7))
            strength = self._level * (1 + .8 * self._press)
            gradient.setColorAt(0, QColor(255, 255, 255, round(55 * strength)))
            gradient.setColorAt(.5, QColor(216, 235, 255, round(25 * strength)))
            gradient.setColorAt(1, QColor(124, 176, 255, 0))
            painter.setBrush(gradient)
            painter.setPen(QPen(QColor(235, 244, 255, round(124 * strength)), 1.2))
        else:
            gradient=QLinearGradient(rect.topLeft(),rect.bottomLeft())
            gradient.setColorAt(0,QColor(240,249,255,round(26*self._level)))
            gradient.setColorAt(.55,QColor(162,207,255,round(5*self._level)))
            gradient.setColorAt(1,QColor(114,164,235,round((20+15*max(0,self._press))*self._level)))
            painter.setBrush(gradient)
            painter.setPen(QPen(QColor(207,231,255,round(105*self._level)),1.0))
        painter.drawRoundedRect(rect,radius,radius)
        painter.end()


class SelectionLens(QWidget):
    """A mouse-transparent rim travels between exclusive buttons or native tabs."""
    def __init__(self,parent,enabled):
        super().__init__(parent)
        self.enabled=enabled
        self._rect=QRectF();self._target=QRectF()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.animation=QPropertyAnimation(self,b'lensRect',self)
        self.animation.setDuration(210)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.finished.connect(self.hide)
        self.hide()

    def get_rect(self):return self._rect
    def set_rect(self,value):self._rect=QRectF(value);self.update()
    lensRect=Property(QRectF,get_rect,set_rect)

    def travel(self,target):
        self.setGeometry(self.parentWidget().rect())
        self._target=QRectF(target).adjusted(1,1,-1,-1)
        self.animation.stop()
        if self._rect.isEmpty() or not self.enabled():
            self._rect=QRectF(self._target);self.hide();return
        self.show();self.raise_()
        self.animation.setStartValue(self._rect);self.animation.setEndValue(self._target);self.animation.start()

    def settle(self):
        self.animation.stop();self._rect=QRectF(self._target);self.hide()

    def paintEvent(self,event):
        if self._rect.isEmpty():return
        painter=QPainter(self);painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(196,221,255,145),1.0))
        painter.setBrush(QColor(181,213,255,15))
        painter.drawRoundedRect(self._rect,9,9);painter.end()
