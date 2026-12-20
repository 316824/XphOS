"""Timed, bounded painting for the nine keepsake animations."""
from pathlib import Path
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QAbstractAnimation, QRect
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget
from star_animations import ANIMATION_DURATIONS, CAT_IDS, KeepsakeMotion, pose_at


class StarAnimationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widget = QWidget()
        self.widget.resize(52, 52)
        self.motion = KeepsakeMotion(self.widget)

    def tearDown(self):
        self.motion.settle()
        self.widget.deleteLater()
        self.qt.processEvents()

    def render(self, *, cat_id='butter', angle=21., side=52):
        image = QImage(side+12, side+12, QImage.Format.Format_ARGB32)
        image.fill(0)
        area = QRect(6, 6, side, side)
        with QPainter(image) as painter:
            self.motion.paint(painter, area, cat_id=cat_id, star_angle=angle)
        return image, area

    def test_each_documented_animation_uses_exact_duration_and_returns_to_rest(self):
        expected = {
            'pop_in': 300, 'star_burst': 500, 'hop_spin': 250, 'sway': 200,
            'sparkle_flash': 200, 'nod': 180, 'stretch': 300,
            'heart_pop': 400, 'rainbow_annoy': 600,
        }
        self.assertEqual(ANIMATION_DURATIONS, expected)
        done = []
        self.motion.finished.connect(done.append)
        with patch('star_animations.animations_enabled', return_value=True):
            for name, duration in expected.items():
                with self.subTest(animation=name):
                    cat_id = None if name == 'star_burst' else 'butter'
                    before, _ = self.render(cat_id=cat_id)
                    self.motion.play(name)
                    self.assertEqual(self.motion.animation.duration(), duration)
                    self.assertEqual(self.motion.animation.state(), QAbstractAnimation.State.Running)
                    self.motion.animation.setCurrentTime(round(duration*.25))
                    active, _ = self.render(cat_id=cat_id)
                    self.assertNotEqual(active, before)
                    self.motion.animation.setCurrentTime(duration)
                    self.assertEqual(done[-1], name)
                    after, _ = self.render(cat_id=cat_id)
                    self.assertEqual(after, before)
        self.assertEqual(done, list(expected))

    def test_disabled_motion_completes_both_transformation_steps_synchronously(self):
        done = []

        def next_step(name):
            done.append(name)
            if name == 'star_burst':
                self.motion.play('pop_in')

        self.motion.finished.connect(next_step)
        with patch('star_animations.animations_enabled', return_value=False):
            self.motion.play('star_burst')
            self.assertEqual(done, ['star_burst', 'pop_in'])
            self.assertIsNone(self.motion.name)
            self.assertEqual(self.motion.animation.state(), QAbstractAnimation.State.Stopped)
            self.motion.set_hovered(True)
            self.assertEqual(self.motion.hoverAmount, 1.)
            self.assertEqual(self.motion.hover_animation.state(), QAbstractAnimation.State.Stopped)
            self.motion.set_hovered(False)
            self.assertEqual(self.motion.hoverAmount, 0.)

    def test_settling_running_transformation_can_start_second_immediate_step(self):
        done = []

        def next_step(name):
            done.append(name)
            if name == 'star_burst':
                self.motion.play('pop_in')

        self.motion.finished.connect(next_step)
        with patch('star_animations.animations_enabled', return_value=True):
            self.motion.play('star_burst')
        with patch('star_animations.animations_enabled', return_value=False):
            self.motion.settle()
        self.assertEqual(done, ['star_burst', 'pop_in'])
        self.assertIsNone(self.motion.name)

    def test_hover_only_changes_cat_and_stays_inside_reserved_layout(self):
        self.assertTrue(all(not self.motion.pixmaps[cat_id].isNull() for cat_id in CAT_IDS))
        star, _ = self.render(cat_id=None)
        rest, _ = self.render(cat_id='mint')
        with patch('star_animations.animations_enabled', return_value=False):
            self.motion.set_hovered(True)
        self.assertEqual(self.motion.hoverAmount, 1.)
        hovered, _ = self.render(cat_id='mint')
        self.assertNotEqual(hovered, rest)
        still_star, _ = self.render(cat_id=None)
        self.assertEqual(still_star, star)
        # No painted particle/rotated icon bleeds into adjacent controls,
        # including the old 42px geometry and the new reserved one.
        self.motion.name = 'hop_spin'
        self.motion._set_phase(.33)
        for side in (42, 52):
            image, area = self.render(cat_id='calico', side=side)
            for y in range(image.height()):
                for x in range(image.width()):
                    if not area.contains(x,y):
                        self.assertEqual(image.pixelColor(x,y).alpha(), 0)
        self.motion.settle()

    def test_pop_in_has_elastic_overshoot_and_spin_is_full_circle(self):
        self.assertGreater(max(pose_at('pop_in', n/100.).scale_x for n in range(101)), 1.0)
        self.assertEqual(pose_at('hop_spin', 1.).rotation, 360.)
        self.assertLess(pose_at('hop_spin', .5).y, 0.)


if __name__ == '__main__':
    unittest.main()
