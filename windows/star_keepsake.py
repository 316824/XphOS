"""Local state and editable dialogue pools for the star keepsake."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import date, datetime
import json
from pathlib import Path
import random
import re
import sys
import time


CAT_IDS = ('butter', 'calico', 'mint')
CAT_NAMES = {'butter': '奶黄油', 'calico': '粉橘三花', 'mint': '青绿'}
ANIMATIONS = frozenset({
    'pop_in', 'star_burst', 'hop_spin', 'sway', 'sparkle_flash', 'nod',
    'stretch', 'heart_pop', 'rainbow_annoy',
})
MAX_COUNT = 9999
WRITE_BATCH = 10
COOLDOWN = 1.
TEN_WINDOW = 10.
MAX_RESOURCE_BYTES = 512 * 1024
PREFIX = 'easterEgg/starKeepsake/'
FIRST_DATE = PREFIX + 'first_date'
LAST_CAT = PREFIX + 'last_cat'
COUNT = PREFIX + 'count'
TEN_USED = PREFIX + 'ten_used'
LAST_VERSION = PREFIX + 'last_version'
NIGHT_DATE = PREFIX + 'night_date'


@dataclass(frozen=True)
class Cue:
    kind: str
    text: str
    animation: str
    follow_up: str = ''


def sanitize_count(value):
    """Trust integer data only, while clipping persisted values to the cap."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return min(MAX_COUNT, max(0, value))
    if isinstance(value, str) and re.fullmatch(r'[+-]?[0-9]+', value.strip()):
        value = value.strip()
        if value.startswith('-'):
            return 0
        digits = value.lstrip('+').lstrip('0') or '0'
        if len(digits) > len(str(MAX_COUNT)):
            return MAX_COUNT
        return min(MAX_COUNT, int(digits))
    return 0


def _date_string(value):
    if isinstance(value, str):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return ''


def _used_cats(value):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return set()
    return {cat for cat in CAT_IDS if cat in value}


def _cue(kind, item):
    if not isinstance(item, dict):
        raise ValueError('Invalid dialogue')
    text, animation = item.get('text'), item.get('animation')
    if (not isinstance(text, str) or not text.strip() or len(text) > 1000
            or not isinstance(animation, str) or animation not in ANIMATIONS):
        raise ValueError('Invalid dialogue text or animation')
    follow_up = item.get('follow_up', '')
    if not isinstance(follow_up, str) or len(follow_up) > 1000:
        raise ValueError('Invalid dialogue follow-up')
    if kind == 'ten' and (not follow_up.strip() or animation != 'rainbow_annoy'):
        raise ValueError('The ten-tap cue requires a rainbow animation and a second line')
    return Cue(kind, text, animation, follow_up)


def _read_lines(path):
    with Path(path).open('rb') as stream:
        payload = stream.read(MAX_RESOURCE_BYTES + 1)
    if len(payload) > MAX_RESOURCE_BYTES:
        raise ValueError('Dialogue resource is too large')
    data = json.loads(payload.decode('utf-8-sig'))
    if not isinstance(data, dict) or data.get('version') != 1:
        raise ValueError('Unknown dialogue schema')
    cats = data['cats']
    result = {}
    for cat in CAT_IDS:
        group = cats[cat]
        normal = tuple(_cue('normal', item) for item in group['normal'])
        if len({cue.text for cue in normal}) < 2:
            raise ValueError('Ordinary dialogue requires at least two distinct lines')
        hidden = {kind: _cue(kind, group['hidden'][kind]) for kind in ('night', 'update', 'milestone')}
        result[cat] = normal, hidden, _cue('ten', group['ten'])
    return result


def _default_resource():
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
    return base / 'assets' / 'star_lines.json'


def load_lines(path=None):
    """Prefer an editable sidecar next to XphOS, with a validated bundled fallback."""
    if path is None:
        base = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent
        path = base / 'star_lines.json'
    try:
        return _read_lines(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return _read_lines(_default_resource())


class StarKeepsake:
    """Pure model; artwork, animations and queued speech belong to the UI."""

    def __init__(self, settings, version, *, lines_path=None, rng=None, clock=None, now=None):
        self.settings = settings
        self.lines = load_lines(lines_path)
        self.rng = rng if rng is not None else random.Random()
        self.clock = clock if clock is not None else time.monotonic
        self.now = now if now is not None else datetime.now
        self.first_date = _date_string(settings.value(FIRST_DATE, ''))
        self.cat_id = None
        stored_count = settings.value(COUNT, 0)
        self.count = sanitize_count(stored_count)
        self._ten_used = _used_cats(settings.value(TEN_USED, []))
        self._recent = deque(maxlen=10)
        self._last_dialogue_at = float('-inf')
        self._last_normal = None
        self._last_night = _date_string(settings.value(NIGHT_DATE, ''))
        self._pending_taps = 0
        self._dirty = type(stored_count) is not int or stored_count != self.count
        old_version = settings.value(LAST_VERSION, '')
        version = str(version)
        self._updated_first = isinstance(old_version, str) and bool(old_version) and old_version != version
        if self.first_date:
            self._choose_cat()
        if old_version != version:
            settings.setValue(LAST_VERSION, version)
        if self.first_date or old_version != version:
            settings.sync()

    def _choose_cat(self):
        previous = self.settings.value(LAST_CAT, '')
        self.cat_id = self.rng.choice([cat for cat in CAT_IDS if cat != previous])
        self.settings.setValue(LAST_CAT, self.cat_id)

    def transform(self):
        """Set the date once and remember this run's choice before playing it."""
        if self.cat_id is None:
            self._choose_cat()
            self.first_date = self.now().date().isoformat()
            self.settings.setValue(FIRST_DATE, self.first_date)
            self.settings.sync()
        return self.cat_id

    @property
    def count_display(self):
        return '9999+' if self.count == MAX_COUNT else str(self.count)

    def tap(self):
        """Count every tap. Ordinary speech is rate-limited independently."""
        if self.cat_id is None:
            return ()
        moment = self.clock()
        local = self.now()
        normal, hidden, ten = self.lines[self.cat_id]
        self._recent.append(moment)
        cues = []
        if self.count < MAX_COUNT:
            self.count += 1
            self._dirty = True
            if self.count == 100:
                cues.append(hidden['milestone'])
        if self._updated_first:
            self._updated_first = False
            cues.append(hidden['update'])
        if 0 <= local.hour < 5 and self._last_night != local.date().isoformat():
            self._last_night = local.date().isoformat()
            self._dirty = True
            cues.append(hidden['night'])
        if (self.cat_id not in self._ten_used and len(self._recent) == 10
                and self._recent[-1] - self._recent[0] <= TEN_WINDOW):
            self._ten_used.add(self.cat_id)
            self._dirty = True
            cues.append(ten)
        if not cues and moment - self._last_dialogue_at >= COOLDOWN:
            choices = [cue for cue in normal if cue.text != self._last_normal]
            cue = self.rng.choice(choices or normal)
            cues.append(cue)
            self._last_normal = cue.text
        if cues:
            self._last_dialogue_at = moment
        if self._dirty:
            self._pending_taps += 1
            if self._pending_taps >= WRITE_BATCH:
                self.flush()
        return tuple(cues)

    def flush(self):
        if self._dirty:
            self.settings.setValue(COUNT, self.count)
            self.settings.setValue(TEN_USED, sorted(self._ten_used))
            if self._last_night:self.settings.setValue(NIGHT_DATE,self._last_night)
            self.settings.sync()
            self._dirty = False
        self._pending_taps = 0
