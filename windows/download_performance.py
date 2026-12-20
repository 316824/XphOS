"""Persisted, bounded downloader performance preferences."""
from math import isfinite


ALBUM_WORKERS_KEY = 'download/max_album_workers'
POLITE_DELAY_KEY = 'pixiv/polite_delay'
DEFAULT_ALBUM_WORKERS = 5
DEFAULT_POLITE_DELAY = .35


def normalize_album_workers(value):
    try:
        return max(1, min(10, int(value)))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_ALBUM_WORKERS


def normalize_polite_delay(value):
    try:
        seconds = float(value)
        return max(.2, min(2., seconds)) if isfinite(seconds) else DEFAULT_POLITE_DELAY
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_POLITE_DELAY


def album_workers(settings):
    return normalize_album_workers(settings.value(ALBUM_WORKERS_KEY, DEFAULT_ALBUM_WORKERS))


def polite_delay(settings):
    return normalize_polite_delay(settings.value(POLITE_DELAY_KEY, DEFAULT_POLITE_DELAY))


_TEXT = {
    '简体中文': ('下载设置', '同时下载图集数', 'Pixiv 礼貌延迟',
                 '调整后即时生效。降低并发数时，进行中的图集继续完成；直接附件始终串行下载。',
                 '秒', '完成'),
    '繁體中文': ('下載設定', '同時下載圖集數', 'Pixiv 禮貌延遲',
                 '調整後立即生效。降低並行數時，進行中的圖集繼續完成；直接附件一律循序下載。',
                 '秒', '完成'),
    'English': ('Download settings', 'Concurrent collections', 'Pixiv request spacing',
                'Changes take effect immediately. A lower limit lets active collections finish. Direct attachments always download serially.',
                ' s', 'Done'),
    '日本語': ('ダウンロード設定', '同時ダウンロード数', 'Pixiv リクエスト間隔',
                '変更はすぐに反映されます。同時数を減らしても実行中の処理は完了まで継続し、直接添付は順次取得します。',
                ' 秒', '完了'),
}


def settings_caption(language):
    return _TEXT.get(language, _TEXT['简体中文'])[0]


def create_performance_dialog(window):
    from PySide6.QtWidgets import (QDoubleSpinBox, QFormLayout, QLabel, QPushButton,
                                  QSpinBox, QVBoxLayout)
    from glass_ui import GlassDialog

    title, concurrency, interval, note, suffix, done = _TEXT.get(window.lang, _TEXT['简体中文'])
    dialog = GlassDialog(window)
    dialog.setWindowTitle(title)
    dialog.resize(470, 245)
    layout = QVBoxLayout(dialog)
    description = QLabel(note)
    description.setWordWrap(True)
    layout.addWidget(description)
    form = QFormLayout()
    count = QSpinBox(dialog)
    count.setObjectName('maxAlbumWorkers')
    count.setRange(1, 10)
    count.setKeyboardTracking(False)
    count.setValue(album_workers(window.settings))
    delay = QDoubleSpinBox(dialog)
    delay.setObjectName('pixivPoliteDelay')
    delay.setDecimals(2)
    delay.setRange(.2, 2.)
    delay.setSingleStep(.05)
    delay.setSuffix(suffix)
    delay.setKeyboardTracking(False)
    delay.setValue(polite_delay(window.settings))
    form.addRow(concurrency, count)
    form.addRow(interval, delay)
    layout.addLayout(form)

    def change_workers(value):
        value = normalize_album_workers(value)
        window.settings.setValue(ALBUM_WORKERS_KEY, value)
        window.settings.sync()
        scheduler = window.queue_scheduler
        if scheduler is not None:
            scheduler.set_max_album_workers(value)

    def change_delay(value):
        value = normalize_polite_delay(value)
        window.settings.setValue(POLITE_DELAY_KEY, value)
        window.settings.sync()
        from pixiv_plugin import set_polite_delay
        set_polite_delay(value)

    count.valueChanged.connect(change_workers)
    delay.valueChanged.connect(change_delay)
    close = QPushButton(done)
    close.clicked.connect(dialog.accept)
    layout.addWidget(close)
    return dialog


def show_performance_settings(window):
    dialog = create_performance_dialog(window)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()
