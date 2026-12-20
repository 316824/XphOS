"""Small, self-contained animations for the title bar's star keepsake.

The three original icons are loaded once.  The painter transforms the entire
pixmap and uses small vector particles around it; no part of an icon moves
independently.  Both animations run on the owning Qt object's event loop.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import sys

from PySide6.QtCore import (
    QObject, Property, QEasingCurve, QPointF, QPropertyAnimation, QRectF,
    Qt, Signal, Slot,
)
from PySide6.QtGui import (
    QColor, QConicalGradient, QIcon, QPainter, QPainterPath, QPen,
    QRadialGradient,
)

from glass_ui import animations_enabled


ANIMATION_DURATIONS = {
    'pop_in': 300,
    'star_burst': 500,
    'hop_spin': 250,
    'sway': 200,
    'sparkle_flash': 200,
    'nod': 180,
    'stretch': 300,
    'heart_pop': 400,
    'rainbow_annoy': 600,
}
CAT_IDS = ('butter', 'calico', 'mint')
CAT_COLORS = {
    'butter': '#f9d78a',
    'calico': '#f2a4b0',
    'mint': '#89d9da',
}
_RAINBOW = tuple(QColor.fromHsv(int(index * 359 / 7), 175, 255)
                 for index in range(7))
_OUT = QEasingCurve(QEasingCurve.Type.OutCubic)
_BACK = QEasingCurve(QEasingCurve.Type.OutBack)


def icon_path(cat_id):
    if cat_id not in CAT_IDS:
        raise ValueError('Unknown keepsake icon')
    root = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
    return root / 'assets' / f'cathead_{cat_id}.ico'


def _unit(value):
    return max(0.0, min(1.0, float(value)))


def _tint(pixmap, color):
    """Cache a silhouette wash for the permitted whole-icon color effects."""
    result = pixmap.copy()
    with QPainter(result) as painter:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(result.rect(), color)
    return result


@dataclass(frozen=True)
class Pose:
    x: float = 0.0
    y: float = 0.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    rotation: float = 0.0
    opacity: float = 1.0
    flash: float = 0.0
    rainbow: float = 0.0


def pose_at(name, progress):
    """Geometry is relative to the icon bounding square, not native pixels."""
    t = _unit(progress)
    eased = _OUT.valueForProgress(t)
    pulse = math.sin(math.pi * t)
    if name == 'pop_in':
        scale = .15 + .85 * _BACK.valueForProgress(t)
        return Pose(scale_x=scale, scale_y=scale, opacity=min(1., eased * 2.2))
    if name == 'star_burst':
        scale = 1. + .15 * pulse - .7 * eased
        return Pose(scale_x=scale, scale_y=scale, opacity=max(0., 1. - 2.6 * t))
    if name == 'hop_spin':
        return Pose(y=-.13 * pulse, rotation=360. * eased,
                    scale_x=1.-.12*pulse, scale_y=1.-.12*pulse)
    if name == 'sway':
        wave = math.sin(2. * math.pi * t) * pulse
        return Pose(x=.11 * wave, rotation=13. * wave)
    if name == 'sparkle_flash':
        return Pose(flash=.58 * pulse)
    if name == 'nod':
        return Pose(y=.11 * math.sin(2. * math.pi * t) * pulse)
    if name == 'stretch':
        # Preserve the smooth release while briefly overshooting on return.
        stretch = pulse if t < .75 else pulse - .24 * math.sin((t-.75)*4.*math.pi)
        return Pose(scale_x=1.+.23*stretch, scale_y=1.-.14*stretch)
    if name == 'heart_pop':
        return Pose(y=-.04 * pulse, scale_x=1.+.04*pulse, scale_y=1.+.04*pulse)
    if name == 'rainbow_annoy':
        return Pose(rotation=7. * math.sin(10.*math.pi*t) * pulse,
                    x=.035 * math.sin(10.*math.pi*t) * pulse,
                    rainbow=.66 * pulse)
    return Pose()


def _star_path(radius=16., inner=7.):
    path = QPainterPath()
    for index in range(10):
        angle = index * math.pi / 5 - math.pi / 2
        distance = radius if index % 2 == 0 else inner
        point = QPointF(math.cos(angle)*distance, math.sin(angle)*distance)
        if index:
            path.lineTo(point)
        else:
            path.moveTo(point)
    path.closeSubpath()
    return path


def _paint_original_star(painter, center, side, pose, angle):
    # Identical five-point construction, rainbow gradient and outline to the
    # earned star.  The gradient may change hue; the star never rotates.
    painter.save()
    painter.translate(center)
    scale = min(1., side/42.)
    painter.scale(scale*pose.scale_x, scale*pose.scale_y)
    painter.setOpacity(painter.opacity()*pose.opacity)
    gradient = QConicalGradient(QPointF(0, 0), angle)
    for index in range(7):
        gradient.setColorAt(index/6, QColor.fromHsv(int(index/6*359), 150, 255))
    painter.setPen(QPen(QColor('#e6dfff'), .8))
    painter.setBrush(gradient)
    painter.drawPath(_star_path())
    painter.restore()


def _tiny_star(painter, point, radius, color):
    painter.save()
    painter.translate(point)
    painter.setBrush(color)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawPath(_star_path(radius, radius*.37))
    painter.restore()


def _heart_path(size):
    path = QPainterPath()
    path.moveTo(0, size*.72)
    path.cubicTo(-size*1.6, -size*.30, -size*.68, -size*1.24, 0, -size*.43)
    path.cubicTo(size*.68, -size*1.24, size*1.6, -size*.30, 0, size*.72)
    path.closeSubpath()
    return path


class KeepsakeMotion(QObject):
    """Owned by the companion QWidget; paint with its existing QPainter."""
    finished = Signal(str)

    def __init__(self, widget):
        super().__init__(widget)
        self.name = None
        self._progress = 1.
        self._hover_amount = 0.
        self._hovered = False
        self.pixmaps = {}
        self.bright = {}
        self.rainbow = {}
        self.shadow = {}
        for cat_id in CAT_IDS:
            # 64px is the size of the delivered ICOs.  Retain native
            # proportions (the calico is not quite square).
            image = QIcon(str(icon_path(cat_id))).pixmap(64, 64)
            self.pixmaps[cat_id] = image
            self.bright[cat_id] = _tint(image, QColor('white'))
            self.shadow[cat_id] = _tint(image, QColor('#69778e'))
            self.rainbow[cat_id] = tuple(_tint(image, color) for color in _RAINBOW)
        self.animation = QPropertyAnimation(self, b'phase', self)
        # The clock is linear so multi-part oscillations retain their rhythm.
        # Individual poses use OutCubic and pop_in uses OutBack.
        self.animation.setEasingCurve(QEasingCurve.Type.Linear)
        self.animation.finished.connect(self._finish)
        self.hover_animation = QPropertyAnimation(self, b'hoverAmount', self)
        self.hover_animation.setDuration(125)
        self.hover_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _redraw(self):
        parent = self.parent()
        if parent is not None:
            parent.update()

    def _read_phase(self):
        return self._progress

    def _set_phase(self, value):
        self._progress = float(value)
        self._redraw()

    phase = Property(float, _read_phase, _set_phase)

    def _read_hover(self):
        return self._hover_amount

    def _set_hover(self, value):
        self._hover_amount = _unit(value)
        self._redraw()

    hoverAmount = Property(float, _read_hover, _set_hover)

    def play(self, name):
        if name not in ANIMATION_DURATIONS:
            raise ValueError(f'Unknown keepsake animation {name!r}')
        self.animation.stop()
        self.name = name
        self._set_phase(0.)
        if not animations_enabled(self.parent()):
            self._finish()
            return
        self.animation.setDuration(ANIMATION_DURATIONS[name])
        self.animation.setStartValue(0.)
        self.animation.setEndValue(1.)
        self.animation.start()

    @Slot()
    def _finish(self):
        name, self.name = self.name, None
        self._set_phase(1.)
        if name is not None:
            self.finished.emit(name)

    def set_hovered(self, hovered):
        hovered = bool(hovered)
        if self._hovered == hovered:
            return
        self._hovered = hovered
        self.hover_animation.stop()
        target = 1. if hovered else 0.
        if not animations_enabled(self.parent()):
            self._set_hover(target)
            return
        self.hover_animation.setStartValue(self._hover_amount)
        self.hover_animation.setEndValue(target)
        self.hover_animation.start()

    def settle(self):
        """Finish synchronously when the application disables motion."""
        self.hover_animation.stop()
        self._set_hover(float(self._hovered))
        self.animation.stop()
        self._finish()

    def _paint_particles(self, painter, area, center, cat_id):
        name, t = self.name, self._progress
        base_opacity = painter.opacity()
        side = min(area.width(), area.height())
        if name == 'star_burst':
            # Burst in a ring and then converge back into its center.
            envelope = math.sin(math.pi*_unit(t))
            painter.setOpacity(base_opacity*min(1., 2.8*envelope))
            for index in range(15):
                angle = index*math.tau/15 + .34*(index%3)
                radius = side*(.25+.14*(index%4)/3.)*envelope**.72
                point = center+QPointF(math.cos(angle)*radius, math.sin(angle)*radius)
                color = QColor.fromHsv((index*27+int(t*95)) % 360, 150, 255)
                _tiny_star(painter, point, (1.35+.7*(index%3))*side/52., color)
        elif name == 'sparkle_flash' and cat_id:
            alpha = math.sin(math.pi*_unit(t))
            painter.setOpacity(base_opacity*alpha)
            for index in range(6):
                angle = index*math.tau/6 - math.pi/3
                radius = side*(.29+.13*_OUT.valueForProgress(_unit(t)))
                point = center+QPointF(radius*math.cos(angle), radius*math.sin(angle))
                color = QColor(CAT_COLORS[cat_id]) if index%2 else QColor('#fff9e5')
                _tiny_star(painter, point, (2.+.5*(index%2))*side/52., color)
        elif name == 'heart_pop' and cat_id:
            for index in range(3):
                progress = _unit((t - index*.085)/(.82-index*.085))
                if t < index*.085 or progress >= 1.:
                    continue
                painter.save()
                painter.setOpacity(base_opacity*min(1., 4.*progress)*(1.-progress**2))
                # Hearts sit above the original head and rise only within
                # this widget's real reserved layout space.
                x = center.x()+side*((index-1)*.17 + .045*math.sin(progress*math.pi))
                y = center.y()-side*(.24+.19*_OUT.valueForProgress(progress))
                painter.translate(x, y)
                painter.setBrush(QColor(CAT_COLORS[cat_id]))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawPath(_heart_path(side*(.055+.012*(index%2))))
                painter.restore()
        painter.setOpacity(base_opacity)

    def paint(self, painter, rect, *, cat_id=None, star_angle=0., opacity=1.):
        """Render the star/keepsake within the supplied real widget rectangle."""
        area = QRectF(rect)
        side = min(area.width(), area.height())
        if side <= 0.:
            return
        center = area.center()
        pose = pose_at(self.name, self._progress)
        painter.save()
        painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setOpacity(painter.opacity()*_unit(opacity))
        if cat_id not in self.pixmaps:
            _paint_original_star(painter, center, side, pose, star_angle)
            self._paint_particles(painter, area, center, None)
            painter.restore()
            return
        self._paint_cat(painter, center, side, cat_id, pose)
        self._paint_particles(painter, area, center, cat_id)
        painter.restore()

    def _paint_cat(self, painter, center, side, cat_id, pose):
        image = self.pixmaps[cat_id]
        if image.isNull():
            return
        amount = self._hover_amount
        opacity = painter.opacity()*pose.opacity
        if amount:
            glow = QRadialGradient(center, side*.49)
            color = QColor(CAT_COLORS[cat_id])
            color.setAlphaF(.18*amount)
            glow.setColorAt(0, color)
            color.setAlphaF(0.)
            glow.setColorAt(1, color)
            painter.setBrush(glow)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(center, side*.49, side*.49)
        # Natural-size proportions, bounded even when rotation and hover
        # overlap.  The default hover-only zoom is exactly 1.15x.
        base = side*.62
        aspect = image.width()/max(1., image.height())
        width = base*min(1., aspect)*(1.+.15*amount)*pose.scale_x
        height = base*min(1., 1./aspect)*(1.+.15*amount)*pose.scale_y
        x, y = base*pose.x, base*pose.y
        radius = math.radians(pose.rotation)
        c, s = abs(math.cos(radius)), abs(math.sin(radius))
        rotated_width = c*width+s*height
        rotated_height = s*width+c*height
        fit = min(1., max(1.,side-2.*abs(x)-2.)/max(1.,rotated_width),
                  max(1.,side-2.*abs(y)-2.)/max(1.,rotated_height))
        width, height = width*fit, height*fit
        destination = QRectF(-width/2, -height/2, width, height)
        source = QRectF(image.rect())
        painter.save()
        painter.translate(center+QPointF(x,y))
        painter.rotate(pose.rotation)
        # Pale watercolor edges remain discernible on a light surface.
        # This is a separate shadow of the whole silhouette; the original
        # icon's pixels and proportions are retained in the next paint.
        dark = bool(getattr(self.parent().window(), '_dark', True))
        if not dark:
            painter.setOpacity(opacity*.20)
            painter.drawPixmap(destination.adjusted(-.6, -.6, .6, .9),
                               self.shadow[cat_id], source)
        painter.setOpacity(opacity)
        painter.drawPixmap(destination, image, source)
        sheen = min(.75, .14*amount+pose.flash)
        if sheen:
            painter.setOpacity(opacity*sheen)
            painter.drawPixmap(destination, self.bright[cat_id], source)
        if pose.rainbow:
            phase = _unit(self._progress)*len(_RAINBOW)*3
            index = int(phase)
            fraction = phase-index
            colors = self.rainbow[cat_id]
            painter.setOpacity(opacity*pose.rainbow*(1.-fraction))
            painter.drawPixmap(destination, colors[index%len(colors)], source)
            painter.setOpacity(opacity*pose.rainbow*fraction)
            painter.drawPixmap(destination, colors[(index+1)%len(colors)], source)
        painter.restore()
