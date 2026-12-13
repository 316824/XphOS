"""Local letter-paper presentation of read-only release episodes."""
from pathlib import Path
import re
import sys

from PySide6.QtCore import QObject, QThreadPool, Qt, QTimer, QSize, QRect, Signal, Slot
from PySide6.QtGui import QFont, QFontDatabase, QPainter, QPixmap, QTextDocument
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QWidget

from release_story import ReleaseStoryController, StoryRelease, EMPTY_DIARY


def diary_font(point_size=10.5):
    available = set(QFontDatabase.families())
    families = [name for name in ('YouYuan', '幼圆', 'Microsoft YaHei', '微软雅黑') if name in available]
    font = QFont()
    font.setStyleHint(QFont.StyleHint.SansSerif)
    if families:
        font.setFamilies(families)
    font.setPointSizeF(point_size)
    return font


def safe_markdown(body):
    # Resource loading is independently denied by ReleaseNotesBrowser. These
    # placeholders make removed images visible without retaining their targets.
    body = str(body or EMPTY_DIARY)
    body = re.sub(r'!\[[^\]]*\]\([^\n]*?\)', '〔图片已省略〕', body)
    body = re.sub(r'!\[[^\]]*\]\[[^\]]*\]', '〔图片已省略〕', body)
    body = re.sub(r'!\[[^\]]*\](?![\[(])', '〔图片已省略〕', body)
    body = re.sub(r'<\s*img\b[^>]*>', '〔图片已省略〕', body, flags=re.I)
    return body


class CompanionPortrait(QWidget):
    """Bundled RGBA illustration, fitted whole without clipping ears or brush."""
    def __init__(self, parent=None, asset_directory=None):
        super().__init__(parent)
        self.setObjectName('diaryCompanion')
        self.setAccessibleName('陪你阅读版本日记的小猫娘')
        self.setMinimumWidth(132)
        self.setMaximumWidth(240)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        directory = asset_directory or (Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
            / 'assets' / 'companions')
        self._portraits = {name: QPixmap(str(Path(directory) / (name + '.png')))
            for name in ('butter', 'mint', 'calico')}
        self.name = None
        self._scaled = QPixmap()

    def sizeHint(self):
        return QSize(200, 300)

    def show_companion(self, name):
        if name is not None and (name not in self._portraits or self._portraits[name].isNull()):
            raise OSError('本地猫娘插画缺失，请保留对应记录并重新安装完整程序。')
        if self.name == name:
            return
        def change():
            self.name = name
            self._scaled = QPixmap()
            self.setAccessibleName('版本日记插画 · ' + {'butter': '奶黄', 'mint': '青绿', 'calico': '三花'}.get(name, '等待档案'))
            self.update()
        from glass_ui import animate_content
        animate_content(self, change)

    def paintEvent(self, event):
        pixmap = self._portraits.get(self.name)
        if pixmap is None or pixmap.isNull():
            return
        area = self.rect().adjusted(3, 3, -3, -3)
        size = pixmap.size().scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRect(area.left() + (area.width() - size.width()) // 2,
            area.bottom() - size.height() + 1, size.width(), size.height())
        scale = self.devicePixelRatioF()
        pixels = size * scale
        if self._scaled.size() != pixels:
            self._scaled = pixmap.scaled(pixels, Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
        painter = QPainter(self)
        painter.drawPixmap(target, self._scaled)


class ReleaseDiary(QObject):
    """Owns pagination, never owns or changes the update package selection."""
    portrait_ready = Signal(int, object, str)

    def __init__(self, dialog, current_tag=None, catalog=None, service=None, *, companion_store=None):
        super().__init__(dialog)
        self.dialog = dialog
        self.companion_store = companion_store
        self._art_error = ''
        self._portrait_request = 0
        self._rendered_page = None
        self.portrait_ready.connect(self._present_portrait, Qt.ConnectionType.QueuedConnection)
        font=diary_font()
        dialog.setObjectName('updateDiary')
        dialog.setStyleSheet(dialog.styleSheet()+' QDialog#updateDiary QLabel, QDialog#updateDiary QPushButton,'
            'QDialog#updateDiary QComboBox {font-family:"'+font.family()+'";}')
        handler=getattr(dialog,'_open_notes_link',None)
        if handler is not None:
            try:
                dialog.notes.anchorClicked.disconnect(handler)
            except (RuntimeError, TypeError):
                pass
        self.current_tag = current_tag
        self.entries = ()
        self.index = 0
        self.catalog = None
        self._closed = False
        self._page_offline = False
        self._controller = None
        self._first = True
        layout = dialog.layout()
        self.intro = QLabel('主人，新的故事已经放进日记里啦。', dialog)
        self.intro.setWordWrap(True)
        self.intro.setFont(diary_font(11.5))
        self.intro.setObjectName('diaryGreeting')
        layout.insertWidget(1, self.intro)
        self.paper = QFrame(dialog)
        self.paper.setObjectName('releaseLetterPaper')
        paper_layout = QHBoxLayout(self.paper)
        paper_layout.setContentsMargins(14, 14, 10, 14)
        layout.removeWidget(dialog.notes)
        paper_layout.addWidget(dialog.notes, 1)
        self.companion = CompanionPortrait(self.paper)
        paper_layout.addWidget(self.companion)
        layout.insertWidget(2, self.paper, 1)
        self.paper.setStyleSheet('QFrame#releaseLetterPaper {background:qlineargradient(x1:0,y1:0,x2:1,y2:1,'
            'stop:0 #fffaf1,stop:0.65 #fff3ed,stop:1 #efeafa);border:1px solid #e3cbd4;border-radius:18px;}'
            'QTextBrowser {background:transparent;color:#493e53;border:0;padding:8px;selection-background-color:#e8c9df;}')
        dialog.notes.setStyleSheet('QTextBrowser {background:transparent;color:#493e53;border:0;padding:8px;}')
        self.position = QLabel(dialog)
        self.position.setFont(diary_font())
        self.position.setTextFormat(Qt.TextFormat.PlainText)
        self.offline = QLabel(dialog)
        self.offline.setFont(diary_font(9.5))
        self.offline.setWordWrap(True)
        self.offline.setStyleSheet('color:#a77f5e;')
        controls = QHBoxLayout()
        self.previous = QPushButton('上一页', dialog)
        self.next = QPushButton('下一页', dialog)
        self.latest = QPushButton('跳到最新', dialog)
        self.jump = QComboBox(dialog)
        self.jump.setAccessibleName('直接选择版本日记')
        self.jump.setMinimumContentsLength(12)
        for widget in (self.previous, self.next, self.latest, self.jump):
            widget.setFont(diary_font())
        self.previous.clicked.connect(lambda: self.go(self.index - 1))
        self.next.clicked.connect(lambda: self.go(self.index + 1))
        self.latest.clicked.connect(self._latest)
        self.jump.currentIndexChanged.connect(self.go)
        controls.addWidget(self.previous)
        controls.addWidget(self.position, 1)
        controls.addWidget(self.next)
        controls.addWidget(self.latest)
        controls.addWidget(self.jump)
        layout.insertLayout(3, controls)
        layout.insertWidget(4, self.offline)
        self._render(dialog.release.body)
        single = StoryRelease(dialog.release.tag, dialog.release.name, dialog.release.body,
            '', dialog.release.url)
        self.entries = (single,)
        if catalog is None:
            self._update_controls()
        dialog.finished.connect(self.close)
        dialog.destroyed.connect(self.close)
        if current_tag is not None:
            self._controller = ReleaseStoryController(parent=dialog, service=service)
            self._controller.catalogReady.connect(self.set_catalog)
            self._controller.pageReady.connect(self._received_page)
            self._controller.failed.connect(self._failed)
            if catalog is None:
                # Let construction finish before even cached signals are delivered.
                QTimer.singleShot(0, lambda: self._request_catalog() if not self._closed else None)
        if catalog is not None:
            self.set_catalog(catalog)

    def _request_catalog(self):
        settings = getattr(self.dialog.parentWidget(), 'settings', None)
        preview = settings.value('updates/include_prerelease', False, type=bool) if settings else False
        self._controller.request_catalog(self.current_tag, preview, self.dialog.release)

    def set_catalog(self, catalog):
        if self._closed:
            return
        selected = self.entries[self.index].tag if self.entries else None
        self.catalog = catalog
        self.entries = catalog.releases or ((catalog.latest,) if catalog.latest else self.entries)
        if not self.entries:
            return
        if catalog.known_anchor:
            count = catalog.behind_count
            self.intro.setText(f'主人，你落下了 {count} 个版本的故事哦～要听听看吗？' if count else
                '主人，这一卷已经追完啦，来重温最新的故事吧～')
        else:
            self.intro.setText('主人，这里是可读取的版本日记；当前版本没有对应的发布档案。')
            self.entries = catalog.available or self.entries
        self.jump.blockSignals(True)
        self.jump.clear()
        for entry in self.entries:
            self.jump.addItem(entry.tag)
        self.jump.blockSignals(False)
        # Open the oldest missed episode once; a background refresh preserves the page.
        index = 0 if self._first else next((n for n, entry in enumerate(self.entries) if entry.tag == selected), 0)
        self._first = False
        self.go(index)

    def go(self, index):
        if self._closed or not 0 <= index < len(self.entries):
            return
        self.index = index
        self._page_offline = False
        entry = self.entries[index]
        self._update_controls()
        if entry.body.strip():
            self._render(entry.body)
        else:
            self._render('正在轻轻翻开这一卷日记……')
        if self._controller is not None:
            following = self.entries[index + 1] if index + 1 < len(self.entries) else None
            self._controller.request_page(entry, following)

    def _update_controls(self):
        if not self.entries:
            return
        entry = self.entries[self.index]
        date = entry.published_at[:10] or '日期未提供'
        self.position.setText(f'第 {self.index + 1}/{len(self.entries)} 版 · {entry.tag} · {date}')
        self.previous.setEnabled(self.index > 0)
        self.next.setEnabled(self.index + 1 < len(self.entries))
        self.jump.setVisible(len(self.entries) > 10)
        self.jump.blockSignals(True)
        self.jump.setCurrentIndex(self.index)
        self.jump.blockSignals(False)
        self.refresh_latest_action()
        self._update_companion(entry)
        self._set_offline()

    def refresh_latest_action(self):
        at_end = self.index == len(self.entries) - 1
        self.latest.setText('看完了！开始更新吧～' if at_end else '跳到最新')
        self.latest.setEnabled(not at_end or self.dialog.download_button.isEnabled())

    def _update_companion(self, entry):
        if self.companion_store is None:
            return
        self._portrait_request += 1
        request = self._portrait_request
        self._art_error = ''
        # ReleaseInfo does not carry a GitHub ID. Avoid assigning a new tag
        # before the catalogue can identify it as an existing renamed release.
        select = (self.companion_store.companion_for if self.catalog is not None
            else self.companion_store.lookup)
        def read_portrait():
            try:
                name, message = select(entry), ''
            except OSError as error:
                name, message = None, str(error)
            try:
                self.portrait_ready.emit(request, name, message)
            except RuntimeError:
                # The dialog was destroyed while its database was busy.
                return
        QThreadPool.globalInstance().start(read_portrait)

    @Slot(int, object, str)
    def _present_portrait(self, request, name, message):
        if self._closed or request != self._portrait_request:
            return
        try:
            self.companion.show_companion(name)
            self._art_error = message
        except OSError as error:
            self.companion.show_companion(None)
            self._art_error = str(error)
        self._set_offline()

    def _latest(self):
        if self.index < len(self.entries) - 1:
            self.go(len(self.entries) - 1)
        elif self.dialog.download_button.isEnabled():
            self.dialog.update_requested.emit()

    def _render(self, body):
        if self._closed:
            return
        tag = self.entries[self.index].tag if self.entries else self.dialog.release.tag
        if self._rendered_page == (tag, body):
            return
        self._rendered_page = (tag, body)
        def change():
            if self._closed:
                return
            browser = self.dialog.notes
            from types import SimpleNamespace
            from update_checker import _display_release_notes, parse_version
            version=parse_version(tag) or self.dialog.release.version
            display=_display_release_notes(SimpleNamespace(body=body,version=version),getattr(self.dialog,'lang','简体中文'))
            browser.document().setMarkdown(safe_markdown(display),
                QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML)
            from update_checker import _format_release_notes
            _format_release_notes(browser)
        # Core navigation stays immediate. Animation only paints the body change.
        if self._first:
            change()
        else:
            from glass_ui import animate_content
            animate_content(self.dialog.notes, change)

    def _received_page(self, tag, page):
        if not self._closed and self.entries and tag == self.entries[self.index].tag:
            self._page_offline = page.offline
            self._render(page.body)
            self._set_offline()

    def _set_offline(self):
        offline = self._page_offline or bool(self.catalog and self.catalog.offline)
        stale = bool(self.catalog and self.catalog.stale)
        status = ('离线模式 · 正在阅读上次保存的日记' if offline else
            '正在后台更新日记档案……' if stale else '本地信纸与插画 · 日记内容只读')
        self.offline.setText(status + ('\n插画记录：' + self._art_error if self._art_error else ''))

    def _failed(self, message):
        if not self._closed:
            self.offline.setText('离线模式 · '+str(message))

    def close(self, *_):
        self._closed = True
        if self._controller:
            self._controller.close()
