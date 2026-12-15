"""Keep QFileDialog's inline rename editor readable inside a compact row."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QCoreApplication,QEvent,QSettings,Qt,QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication,QFileDialog,QLineEdit,QTreeView,QListView,
                               QStyle,QStyleOptionFrame,QDialogButtonBox,QToolButton)
import glass_ui as glass
from feature_dialogs import ScheduleDialog
from app_state import AppState
from desktop_runtime import DesktopRuntime
from download_journal import DownloadJournal
import download_pawchive_images as desktop


class NoTasks:
    def install(self,*_):raise AssertionError('No scheduled tasks in folder tests')
    def remove(self,*_):raise AssertionError('No scheduled tasks in folder tests')


class FolderDialogEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.qt=QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix='pawchive_folder_editor_')
        self.root=Path(self.temporary.name)
        self.state=AppState(self.root/'state')
        self.runtime=DesktopRuntime(self.qt,self.state,DownloadJournal(self.state.data_dir),NoTasks(),tray_enabled=False)
        self.no_feed=patch.object(desktop.App,'start_subscription_check',return_value=None)
        self.no_feed.start()
        self.no_network=patch('requests.sessions.Session.request',side_effect=AssertionError('No network in folder tests'))
        self.network=self.no_network.start()
        self.window=desktop.App(QSettings(str(self.root/'settings.ini'),QSettings.Format.IniFormat),services=self.runtime)
        self.runtime.attach(self.window);self.runtime.timer.stop();self.dialogs=[]

    def tearDown(self):
        for dialog in self.dialogs:dialog.reject();dialog.deleteLater()
        self.runtime.prepare_exit();self.window.close();self.window.deleteLater();self.runtime.close()
        self.qt.processEvents();QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        self.no_feed.stop();self.network.assert_not_called();self.no_network.stop();self.temporary.cleanup()

    def wait_for(self,condition,timeout=3):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            self.qt.processEvents()
            if condition():return True
            time.sleep(.005)
        return False

    def _edit_folder(self,mode,dark):
        self.window.apply_theme(dark)
        directory=self.root/f'folders_{mode.name}_{dark}';directory.mkdir()
        folder=directory/'原来的文件夹';folder.mkdir()
        dialog=QFileDialog(self.window);self.dialogs.append(dialog)
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog,True)
        dialog.setFileMode(QFileDialog.FileMode.Directory)
        dialog.setViewMode(mode);dialog.setDirectory(str(directory));dialog.show()
        view=dialog.findChild(QTreeView,'treeView') if mode==QFileDialog.ViewMode.Detail else dialog.findChild(QListView,'listView')
        self.assertIsNotNone(view)
        model=view.model()
        self.assertTrue(self.wait_for(lambda:model.index(str(folder)).isValid()))
        index=model.index(str(folder));view.setCurrentIndex(index);view.scrollTo(index)
        self.assertTrue(self.wait_for(lambda:view.visualRect(index).height()>0))
        view.edit(index)
        self.assertTrue(self.wait_for(lambda:bool(view.findChildren(QLineEdit))))
        editor=next(child for child in view.findChildren(QLineEdit) if child.isVisible())
        editor.setText('中文 Folder 重命名')
        option=QStyleOptionFrame();editor.initStyleOption(option)
        content=editor.style().subElementRect(QStyle.SubElement.SE_LineEditContents,option,editor)
        self.assertGreaterEqual(content.height(),editor.fontMetrics().height(),
            f'Inline text is clipped: content {content}, editor {editor.geometry()}')
        self.assertGreater(content.width(),30)
        # The ordinary location input keeps the spacious application style.
        location=dialog.findChild(QLineEdit,'fileNameEdit')
        self.assertIsNotNone(location)
        self.assertGreater(location.sizeHint().height(),editor.sizeHint().height())
        QTest.keyClick(editor,Qt.Key.Key_Return)
        self.assertTrue(self.wait_for(lambda:(directory/'中文 Folder 重命名').is_dir()))
        self.assertFalse(folder.exists())
        dialog.reject()

    def test_folder_rename_editor_fits_text_in_detail_and_list_dark_and_light(self):
        for mode in (QFileDialog.ViewMode.Detail,QFileDialog.ViewMode.List):
            for dark in (True,False):
                with self.subTest(mode=mode.name,dark=dark):self._edit_folder(mode,dark)

    def _click_folder_picker(self, open_picker, folder):
        # Exercise the real nested Qt loop. A mocked getExistingDirectory
        # misses a second close/reject that can erase an accepted result.
        results, errors = [], []
        def choose():
            dialog = self.qt.activeModalWidget()
            try:
                self.assertIsInstance(dialog, QFileDialog)
                dialog.finished.connect(results.append)
                self.assertFalse(hasattr(dialog, '_glass_motion'))
                box = dialog.findChild(QDialogButtonBox)
                if folder is None:
                    box.button(QDialogButtonBox.StandardButton.Cancel).click()
                    return
                view = (dialog.findChild(QListView, 'listView')
                        if dialog.viewMode() == QFileDialog.ViewMode.List
                        else dialog.findChild(QTreeView, 'treeView'))
                self.assertTrue(view.isVisible())
                model = view.model()
                self.assertTrue(self.wait_for(lambda: model.index(str(folder)).isValid()))
                index = model.index(str(folder))
                view.scrollTo(index)
                self.assertTrue(self.wait_for(lambda: view.visualRect(index).height() > 0))
                QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton,
                                 pos=view.visualRect(index).center())
                button = box.button(QDialogButtonBox.StandardButton.Open)
                for control in [dialog.findChild(QLineEdit, 'fileNameEdit'), button,
                                *dialog.findChildren(QToolButton)]:
                    if control.isVisible():
                        QTest.mouseMove(control, control.rect().center())
                self.assertFalse(dialog.findChildren(glass._FeedbackOverlay))
                self.assertEqual(Path(dialog.selectedFiles()[0]), folder)
                self.assertTrue(button.isEnabled())
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            except Exception as error:
                errors.append(error)
                if dialog is not None:
                    dialog.reject()

        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: self.qt.activeModalWidget().reject())
        timer.start(5000)
        QTimer.singleShot(50, choose)
        try:
            open_picker()
        finally:
            timer.stop()
        if errors:
            raise errors[0]
        self.assertEqual(results, [int(folder is not None)])

    @patch.object(glass, 'system_reduced_motion', return_value=False)
    def test_motion_keeps_folder_for_download_and_schedule_and_respects_cancel(self, _policy):
        previous = getattr(self.qt, '_xphos_glass_manager', None)
        if previous:
            self.qt.removeEventFilter(previous)
            del self.qt._xphos_glass_manager
        manager = glass.install_glass(self.qt, force_motion=True)
        try:
            self.window.settings.setValue('last_download_path', str(self.root))
            self.window.show()
            chosen = self.root / '下载 目标'
            chosen.mkdir()
            self.window.default_path_check.setChecked(True)
            self._click_folder_picker(self.window.browse.click, chosen)
            self.assertEqual(Path(self.window.path.text()), chosen)
            self.assertEqual(Path(self.window.settings.value('default_save_path')), chosen)
            self._click_folder_picker(self.window.browse.click, None)
            self.assertEqual(Path(self.window.path.text()), chosen)
            self.window.artist_folder_check.setChecked(False)
            ready = []
            self.assertTrue(self.window._prepare_download_destination(
                'https://pawchive.pw/fanbox/user/1', ready.append))
            self.assertTrue(self.wait_for(lambda: bool(ready)))
            self.assertEqual(Path(ready[0]), chosen)
            schedule = ScheduleDialog(self.window, self.runtime)
            self.dialogs.append(schedule)
            schedule.show()
            second = self.root / '定时 目标'
            second.mkdir()
            self._click_folder_picker(schedule.browse, second)
            self.assertEqual(Path(schedule.folder.text()), second)
            self.assertEqual(Path(self.window.path.text()), chosen)
        finally:
            manager.set_enabled(False)
            self.qt.removeEventFilter(manager)
            manager._restore_message_boxes()
            manager.deleteLater()
            del self.qt._xphos_glass_manager
            if previous:
                self.qt._xphos_glass_manager = previous
                self.qt.installEventFilter(previous)


if __name__=='__main__':unittest.main()
