"""Read-only release diary navigation, rendering and asynchronous page boundaries."""
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QCoreApplication, QEvent, QUrl, Signal
from PySide6.QtGui import QFont, QTextDocument, QTextFormat
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QVBoxLayout
import release_diary_ui as diary_ui
from release_story import StoryCatalog, StoryPage, StoryRelease
import update_checker as updates


def entry(index, body=None):
    tag = 'v1.' + str(index)
    return StoryRelease(tag, 'XphOS ' + tag,
        body if body is not None else '# 第 '+str(index)+' 卷\n\n这是第 '+str(index)+' 页的日记。',
        f'2026-11-{index + 1:02}T12:00:00Z',
        'https://github.com/316824/XphOS/releases/tag/' + tag,
        timestamp=1000 + index)


class DiaryDialog(QDialog):
    update_requested = Signal()

    def __init__(self):
        super().__init__()
        self.release = updates.parse_release(dict(tag_name='v1.20', name='Latest', body='Initial diary',
            html_url='https://github.com/316824/XphOS/releases/tag/v1.20', draft=False, prerelease=False))
        layout = QVBoxLayout(self)
        self.notes = updates.ReleaseNotesBrowser(self)
        self.download_button = QPushButton('立即更新', self)
        layout.addWidget(self.notes)
        layout.addWidget(self.download_button)


class DiaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.network = patch('requests.sessions.Session.request',
            side_effect=AssertionError('Diary UI tests must stay offline'))
        self.network.start()
        self.browser = patch('update_checker.webbrowser.open', return_value=False)
        self.open_browser = self.browser.start()
        self.dialog = DiaryDialog()
        # None explicitly prevents catalog I/O; tests inject the public data.
        self.diary = diary_ui.ReleaseDiary(self.dialog, current_tag=None)

    def tearDown(self):
        self.diary.close()
        self.dialog.close()
        self.dialog.deleteLater()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.browser.stop()
        self.network.stop()

    def catalog(self, count=15, *, known=True, offline=False):
        releases = tuple(entry(index + 1) for index in range(count))
        return StoryCatalog(releases if known else (), releases, 'v1.0', known, offline)

    def document_images(self):
        images = []
        block = self.dialog.notes.document().begin()
        while block.isValid():
            cursor = block.begin()
            while not cursor.atEnd():
                fragment = cursor.fragment()
                if fragment.isValid() and fragment.charFormat().isImageFormat():
                    images.append(fragment.charFormat().toImageFormat().name())
                cursor += 1
            block = block.next()
        return images

    def test_fifteen_release_navigation_is_immediate_and_jump_latest_updates_once(self):
        self.diary.set_catalog(self.catalog())
        self.assertEqual(self.diary.index, 0)
        self.assertIn('15 个版本', self.diary.intro.text())
        self.assertIn('第 1/15 版', self.diary.position.text())
        self.assertEqual(self.diary.jump.count(), 15)
        self.assertFalse(self.diary.jump.isHidden())
        self.assertFalse(self.diary.previous.isEnabled())
        invoked = []
        self.dialog.update_requested.connect(lambda: invoked.append(True))
        started = time.monotonic()
        self.diary.next.click()
        self.assertLess(time.monotonic() - started, .1)
        self.assertEqual(self.diary.index, 1)
        self.assertIn('第 2 页', self.dialog.notes.toPlainText())
        self.diary.latest.click()
        self.assertEqual(self.diary.index, 14)
        self.assertEqual(invoked, [])
        self.assertEqual(self.diary.latest.text(), '看完了！开始更新吧～')
        self.assertFalse(self.diary.next.isEnabled())
        self.diary.latest.click()
        self.assertEqual(invoked, [True])
        self.dialog.download_button.setEnabled(False)
        self.diary.latest.click()
        self.assertEqual(invoked, [True])

    def test_dropdown_goes_to_requested_episode_and_small_backlog_hides_it(self):
        self.diary.set_catalog(self.catalog())
        self.diary.jump.setCurrentIndex(8)
        self.assertEqual(self.diary.index, 8)
        self.assertIn('第 9 页', self.dialog.notes.toPlainText())
        self.diary.set_catalog(self.catalog(3))
        self.assertTrue(self.diary.jump.isHidden())

    def test_unknown_anchor_shows_available_diaries_without_fabricated_version_count(self):
        self.diary.set_catalog(self.catalog(3, known=False))
        text = self.diary.intro.text()
        self.assertIn('当前版本没有对应的发布档案', text)
        self.assertNotIn('落下了', text)
        self.assertEqual(len(self.diary.entries), 3)

    def test_background_catalog_refresh_keeps_selected_episode(self):
        catalog = self.catalog(3)
        self.diary.set_catalog(catalog); self.diary.go(1)
        newer = tuple(catalog.available) + (entry(4),)
        self.diary.set_catalog(StoryCatalog(newer, newer, 'v1.0', True))
        self.assertEqual(self.diary.entries[self.diary.index].tag, 'v1.2')
        self.assertEqual(self.diary.index, 1)

    def test_prefetch_and_late_response_cannot_replace_another_visible_episode(self):
        self.diary.set_catalog(self.catalog(3)); self.diary.go(1)
        before = self.dialog.notes.toPlainText()
        self.diary._received_page('v1.1', StoryPage('v1.1', 'OUTDATED PREVIOUS PAGE'))
        self.diary._received_page('v1.3', StoryPage('v1.3', 'PREFETCHED NEXT PAGE'))
        self.assertEqual(self.dialog.notes.toPlainText(), before)
        self.diary._received_page('v1.2', StoryPage('v1.2', 'VISIBLE CURRENT PAGE', True, 'cache'))
        self.assertIn('VISIBLE CURRENT PAGE', self.dialog.notes.toPlainText())
        self.assertIn('离线模式', self.diary.offline.text())

    def test_closed_diary_ignores_late_network_results(self):
        self.diary.set_catalog(self.catalog(2))
        before = self.dialog.notes.toPlainText()
        self.diary.close()
        self.diary._received_page('v1.1', StoryPage('v1.1', 'AFTER CLOSE'))
        self.diary.set_catalog(self.catalog(3))
        self.assertEqual(self.dialog.notes.toPlainText(), before)

    def test_offline_state_does_not_leak_from_previous_to_fresh_page(self):
        self.diary.set_catalog(self.catalog(3))
        self.diary._received_page('v1.1', StoryPage('v1.1', 'CACHED', True, 'cache'))
        self.assertIn('离线模式', self.diary.offline.text())
        self.diary.go(1)
        self.assertNotIn('离线模式', self.diary.offline.text())

    def test_remote_inline_reference_shortcut_and_html_images_have_no_image_objects(self):
        malicious = ('# 日记\n\n![inline](https://evil.test/a.png)\n\n'
            '![reference][remote]\n\n![shortcut]\n\n'
            '[remote]: https://evil.test/b.png\n[shortcut]: https://evil.test/c.png\n\n'
            '<img src="https://evil.test/d.png" onerror="alert(1)">\n\n'
            '<script>run()</script>\n<iframe src="https://evil.test/"></iframe>')
        self.diary._render(malicious)
        self.assertEqual(self.document_images(), [])
        self.assertIn('图片已省略', self.dialog.notes.toPlainText())
        self.assertFalse(self.dialog.notes.openExternalLinks())
        self.assertFalse(self.dialog.notes.openLinks())
        for url in ('https://evil.test/image.png', 'file:///C:/private.png', 'data:image/png;base64,AAAA'):
            resource = self.dialog.notes.loadResource(QTextDocument.ResourceType.ImageResource, QUrl(url))
            self.assertEqual(len(resource), 0)
        self.open_browser.assert_not_called()

    def test_diary_body_links_never_trigger_update_or_external_actions(self):
        from tempfile import TemporaryDirectory
        from PySide6.QtWidgets import QWidget
        with TemporaryDirectory(prefix='xphos_diary_actions_'):
            parent = QWidget()
            dialog = updates.UpdateDialog(parent, self.dialog.release)
            actions = []
            dialog.update_requested.connect(lambda: actions.append('update'))
            for value in ('javascript:alert(1)', 'file:///C:/secret.txt', 'xphos://install',
                    'https://evil.test/install.exe', 'https://github.com/316824/XphOS/releases/tag/v1.20'):
                dialog.notes.anchorClicked.emit(QUrl(value))
            self.assertEqual(actions, [])
            self.open_browser.assert_not_called()
            dialog.force_close(); dialog.deleteLater(); parent.deleteLater()

    def test_diary_font_chain_has_yuyuan_then_yahei_and_sans_fallback(self):
        with patch.object(diary_ui.QFontDatabase, 'families', return_value=['YouYuan', 'Microsoft YaHei']):
            font = diary_ui.diary_font()
            self.assertEqual(font.families()[:2], ['YouYuan', 'Microsoft YaHei'])
            self.assertEqual(font.pointSizeF(), 10.5)
        with patch.object(diary_ui.QFontDatabase, 'families', return_value=['Microsoft YaHei']):
            self.assertEqual(diary_ui.diary_font().families()[0], 'Microsoft YaHei')
        with patch.object(diary_ui.QFontDatabase, 'families', return_value=[]):
            self.assertEqual(diary_ui.diary_font().styleHint(), QFont.StyleHint.SansSerif)

    def test_rendered_document_uses_diary_font_and_preserves_code_monospacing(self):
        with patch.object(diary_ui.QFontDatabase, 'families', return_value=['YouYuan', 'Microsoft YaHei']):
            self.diary._render('正文小日记\n\n```python\nprint("hello")\n```')
        document = self.dialog.notes.document()
        self.assertEqual(document.defaultFont().families()[0], 'YouYuan')
        block = document.begin(); code_formats = []
        while block.isValid():
            if 'print(' in block.text():
                cursor = block.begin()
                while not cursor.atEnd():
                    fragment = cursor.fragment()
                    if fragment.isValid():
                        code_formats.append(fragment.charFormat())
                    cursor += 1
            block = block.next()
        self.assertTrue(code_formats)
        self.assertTrue(any(fmt.fontFixedPitch() or 'monospace' in ' '.join(fmt.fontFamilies() or []).lower()
            for fmt in code_formats))


if __name__ == '__main__':
    unittest.main()
