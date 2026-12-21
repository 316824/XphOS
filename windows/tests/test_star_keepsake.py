"""Exact dialogue resources and persistence/cooldown/trigger regressions."""
from collections import Counter
from datetime import datetime, timedelta
import json
from pathlib import Path
import random
import re
import sys
import tempfile
import unittest

WINDOWS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WINDOWS))
from PySide6.QtCore import QSettings
from star_keepsake import (ANIMATIONS, CAT_IDS, COUNT, FIRST_DATE, LAST_CAT, LAST_VERSION,
                           TEN_USED, StarKeepsake, load_lines, sanitize_count)


class MemorySettings:
    def __init__(self, initial=None):
        self.values = dict(initial or {})
        self.writes = Counter()
        self.sync_count = 0

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):
        self.values[key] = value
        self.writes[key] += 1

    def sync(self):
        self.sync_count += 1


class Simulation:
    def __init__(self, when=datetime(2026, 12, 21, 12, 0)):
        self.start = when
        self.elapsed = 0.

    def clock(self):
        return self.elapsed

    def now(self):
        return self.start + timedelta(seconds=self.elapsed)

    def at(self, seconds):
        self.elapsed = seconds


class SelectCat:
    def __init__(self, cat):
        self.cat = cat

    def choice(self, choices):
        return self.cat if self.cat in choices else choices[0]


def make_model(settings=None, simulation=None, cat='butter', version='v1.6.0', **kwargs):
    if settings is None:
        settings = MemorySettings()
    if simulation is None:
        simulation = Simulation()
    return StarKeepsake(settings, version, rng=SelectCat(cat),
                        clock=simulation.clock, now=simulation.now, **kwargs)


class StarKeepsakeTests(unittest.TestCase):
    def test_every_default_line_and_animation_matches_document(self):
        document = (WINDOWS.parent / 'docs' / 'XphOS需求文档_大更新合订版_v1.1.md').read_text(encoding='utf-8')
        lines = load_lines()
        mapping = {'跳圈': 'hop_spin', '摇摆': 'sway', '点头': 'nod', '伸懒腰': 'stretch',
                   '爱心飘出': 'heart_pop', '闪光': 'sparkle_flash'}
        for cat, heading in zip(CAT_IDS, ('奶黄油', '粉橘三花', '青绿')):
            match = re.search(r'\*\*' + heading + r'｜[^\n]+常台词动画按序：([^）]+)）\n([^\n]+)', document)
            self.assertIsNotNone(match, heading)
            normal, hidden, ten = lines[cat]
            self.assertEqual(len(normal), 15)
            self.assertEqual([cue.text for cue in normal], re.findall('「([^」]*)」', match[2]))
            self.assertEqual([cue.animation for cue in normal], [mapping[name] for name in match[1].split('/')])
            self.assertEqual(len({cue.text for cue in normal}), 15)
            label = {'butter': '奶黄', 'calico': '三花', 'mint': '青绿'}[cat]
            for kind, title in (('night', '深夜档'), ('update', '更新后首点'), ('milestone', '百戳里程碑')):
                row = next(row for row in document.splitlines() if row.startswith('- **'+title+'**'))
                content = re.search(label + r'「([^」]+)」（([^）]+)）', row)
                self.assertEqual(hidden[kind].text, content[1])
                self.assertEqual(hidden[kind].animation, mapping[content[2]])
            match = re.search(label + r'：「([^」]+)」→「([^」]+)」', document)
            self.assertEqual((ten.text, ten.follow_up), (match[1], match[2]))
            self.assertEqual(ten.animation, 'rainbow_annoy')
            self.assertTrue(all(cue.animation in ANIMATIONS for cue in normal + tuple(hidden.values()) + (ten,)))

    def test_external_pool_can_add_or_remove_and_invalid_data_falls_back(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'star_lines.json'
            data = json.loads((WINDOWS / 'assets' / 'star_lines.json').read_text(encoding='utf-8'))
            data['cats']['butter']['normal'] = [
                {'text': '自定义一', 'animation': 'nod'},
                {'text': '自定义二', 'animation': 'sway'},
            ]
            path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            model = make_model(lines_path=path)
            model.transform()
            self.assertEqual(model.tap()[0].text, '自定义一')
            data['cats']['butter']['normal'][0]['animation'] = 'ear_wiggle'
            path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
            self.assertEqual(len(load_lines(path)['butter'][0]), 15)
            path.write_bytes(b'{' + b' ' * (1024 * 1024))
            self.assertEqual(len(load_lines(path)['butter'][0]), 15)

    def test_real_qsettings_first_date_and_cat_rotation_persist_across_launch(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'test.ini')
            sim = Simulation(datetime(2026, 12, 20, 23, 59, 59))
            settings = QSettings(path, QSettings.Format.IniFormat)
            model = make_model(settings, sim)
            self.assertIsNone(model.cat_id)
            self.assertEqual(model.tap(), ())
            self.assertEqual(model.transform(), 'butter')
            self.assertEqual(model.first_date, '2026-12-20')
            self.assertEqual(model.transform(), 'butter')
            model.tap()
            model.flush()
            previous = model.cat_id
            appearances = {previous}
            sim.at(86400)
            chooser = random.Random(17)
            for _ in range(100):
                settings = QSettings(path, QSettings.Format.IniFormat)
                model = StarKeepsake(settings, 'v1.6.0', rng=chooser, clock=sim.clock, now=sim.now)
                self.assertIsNone(model.cat_id)
                self.assertEqual(previous, settings.value(LAST_CAT))
                self.assertEqual(model.tap(), ())
                model.transform()
                self.assertNotEqual(previous, model.cat_id)
                self.assertEqual('2026-12-20', model.first_date)
                self.assertEqual(1, model.count)
                self.assertEqual(model.cat_id, settings.value(LAST_CAT))
                appearances.add(model.cat_id)
                previous = model.cat_id
            self.assertEqual(set(CAT_IDS), appearances)

    def test_unopened_relaunch_does_not_rotate_or_overwrite_first_date(self):
        settings = MemorySettings()
        sim = Simulation(datetime(2026, 12, 20, 23, 59, 59))
        model = make_model(settings, sim, cat='butter')
        self.assertEqual(model.transform(), 'butter')
        self.assertEqual(model.transform(), 'butter')
        for _ in range(4):
            model.tap()
        model.flush()
        sim.at(86400)
        for _ in range(3):
            unopened = make_model(settings, sim, cat='calico')
            self.assertIsNone(unopened.cat_id)
            self.assertEqual(unopened.tap(), ())
            self.assertEqual(unopened.count, 4)
            self.assertEqual(settings.value(LAST_CAT), 'butter')
        opened = make_model(settings, sim, cat='butter')
        self.assertNotEqual(opened.transform(), 'butter')
        self.assertEqual(opened.transform(), opened.cat_id)
        self.assertEqual(settings.writes[FIRST_DATE], 1)
        self.assertEqual(settings.writes[LAST_CAT], 2)
        self.assertEqual(opened.first_date, '2026-12-20')
        self.assertEqual(opened.count, 4)

    def test_hidden_first_tap_after_upgrade_and_local_night_preserve_both_cues(self):
        settings = MemorySettings({FIRST_DATE: '2026-10-01', LAST_VERSION: 'v1.5.1'})
        sim = Simulation(datetime(2026, 12, 21, 4, 59, 57))
        model = make_model(settings, sim, version='v1.6.0')
        self.assertEqual(model.tap(), ())
        model.transform()
        self.assertEqual({cue.kind for cue in model.tap()}, {'update', 'night'})
        sim.at(.5)
        self.assertEqual(model.tap(), ())
        sim.at(1.)
        self.assertEqual([cue.kind for cue in model.tap()], ['normal'])
        sim.at(3.)
        self.assertEqual([cue.kind for cue in model.tap()], ['normal'])
        # First tap of the following night in the same run.
        sim.at(19 * 3600 + 4)
        self.assertEqual([cue.kind for cue in model.tap()], ['night'])
        model.flush()
        next_run = make_model(settings, sim, version='v1.6.0')
        next_run.transform()
        self.assertNotIn('update', [cue.kind for cue in next_run.tap()])
        first_install = make_model(simulation=Simulation())
        first_install.transform()
        self.assertNotIn('update', [cue.kind for cue in first_install.tap()])

    def test_ten_taps_exact_window_only_once_for_each_cat_across_restart(self):
        settings = MemorySettings()
        sim = Simulation()
        for cat in CAT_IDS:
            model = make_model(settings, sim, cat)
            model.transform()
            self.assertEqual(model.cat_id, cat)
            events = []
            for n in range(10):
                sim.at(n * 1.2)
                events.extend(model.tap())
            self.assertFalse(any(cue.kind == 'ten' for cue in events))
            for n in range(10):
                sim.at(30 + n * (10 / 9))
                events.extend(model.tap())
            self.assertEqual(sum(cue.kind == 'ten' for cue in events), 1)
            self.assertTrue(next(cue for cue in events if cue.kind == 'ten').follow_up)
            for n in range(20):
                sim.at(50 + n * .02)
                events.extend(model.tap())
            self.assertEqual(sum(cue.kind == 'ten' for cue in events), 1)
            model.flush()
        self.assertEqual(set(settings.value(TEN_USED)), set(CAT_IDS))
        model = make_model(settings, sim, 'butter')
        model.transform()
        self.assertEqual(model.cat_id, 'butter')
        self.assertFalse(any(cue.kind == 'ten' for n in range(10)
                             for cue in (sim.at(80 + n * .1) or model.tap())))

    def test_milestone_can_share_the_ten_tap_event_and_normal_has_no_repetition(self):
        settings = MemorySettings({COUNT: 90})
        sim = Simulation()
        model = make_model(settings, sim)
        model.transform()
        for n in range(9):
            sim.at(n * .02)
            model.tap()
        sim.at(.2)
        self.assertEqual({cue.kind for cue in model.tap()}, {'milestone','ten'})
        ordinary = []
        for n in range(40):
            sim.at(3. + n * 1.1)
            ordinary.extend(cue.text for cue in model.tap() if cue.kind == 'normal')
        self.assertEqual(len(ordinary), 40)
        self.assertTrue(all(a != b for a, b in zip(ordinary, ordinary[1:])))

    def test_one_thousand_taps_in_twenty_seconds_are_bounded_and_batched(self):
        settings = MemorySettings()
        sim = Simulation()
        model = make_model(settings, sim)
        model.transform()
        before = settings.sync_count
        events = Counter()
        for n in range(1000):
            sim.at(n * .02)
            events.update(cue.kind for cue in model.tap())
        self.assertEqual(model.count, 1000)
        self.assertEqual(settings.value(COUNT), 1000)
        self.assertEqual(settings.writes[COUNT], 100)
        self.assertEqual(settings.sync_count - before, 100)
        self.assertLessEqual(events['normal'], 20)
        self.assertEqual(events['ten'], 1)
        self.assertEqual(events['milestone'], 1)
        model.flush()
        self.assertEqual(settings.writes[COUNT], 100)
        sim.at(21.)
        model.tap()
        self.assertEqual(settings.value(COUNT), 1000)
        model.flush()
        self.assertEqual(settings.value(COUNT), 1001)

    def test_dirty_counts_clip_and_cap_stays_constant(self):
        for value, expected in ((-1, 0), (10000, 9999), ('99999999999999999999',9999),
                                ('12',12), ('-123',0), ('corrupt',0), (1.5,0),
                                (True,0), (None,0), ({'n':10},0)):
            with self.subTest(value=value):
                self.assertEqual(sanitize_count(value), expected)
                settings = MemorySettings({COUNT: value})
                model = make_model(settings)
                self.assertEqual(model.count, expected)
                model.flush()
                self.assertEqual(settings.value(COUNT), expected)
        settings = MemorySettings({COUNT: 9998})
        sim = Simulation()
        model = make_model(settings, sim)
        model.transform()
        for n in range(1000):
            sim.at(n * .02)
            model.tap()
        self.assertEqual(model.count_display, '9999+')
        self.assertEqual(model.count, 9999)
        model.flush()
        self.assertEqual(settings.value(COUNT), 9999)
        self.assertEqual(settings.writes[COUNT], 1)


if __name__ == '__main__':
    unittest.main()
