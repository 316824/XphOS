"""Production list-only checking and safe preview-version diary integration."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QWidget
from release_story import ReleaseStoryService, INDEX_API
import update_checker as updates


def release(tag, day, prerelease=False):
    return dict(tag_name=tag, name=tag, body='# 版本日记\n\n更新说明',
        html_url=updates.RELEASE_ROOT+tag, draft=False, prerelease=prerelease,
        published_at=f'2026-11-{day:02}T12:00:00Z', assets=[])


class Response:
    status_code = 200
    headers = {'Content-Type': 'application/json'}
    def __init__(self, values):
        self.body=json.dumps(values).encode('utf-8')
    def iter_content(self, **kwargs):
        yield self.body
    def close(self):
        pass


class UpdateDiaryIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='xphos-diary-integration-')
        self.calls=[]
        self.values=[release('v1.5', 1), release('v1.5.1', 2), release('v1.6.0-rc.1', 3, True)]
        def get(url, **kwargs):
            self.calls.append(url)
            return Response(self.values)
        self.service=ReleaseStoryService(self.temp.name, http_get=get)
        self.network=patch('requests.sessions.Session.request',side_effect=AssertionError('Must stay offline'))
        self.network.start()

    def tearDown(self):
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        self.network.stop()
        self.temp.cleanup()

    def worker(self, preview=False):
        worker=updates.ReleaseCheckWorker()
        worker.story_service=self.service
        worker.current_tag='v1.5'
        worker.include_prerelease=preview
        return worker

    def test_twenty_checks_use_one_list_request_and_never_latest(self):
        received=[]
        for _ in range(20):
            worker=self.worker()
            worker.result.connect(received.append)
            worker.run()
        self.assertEqual(self.calls,[INDEX_API])
        self.assertEqual(len(received),20)
        self.assertTrue(all(item.tag=='v1.5.1' for item in received))
        self.assertEqual(worker.catalog.behind_count,1)

    def test_prerelease_requires_explicit_opt_in_for_installer_and_diary(self):
        worker=self.worker(True)
        received=[]
        worker.result.connect(received.append)
        worker.run()
        self.assertEqual(received[0].tag,'v1.6.0-rc.1')
        self.assertIsNone(updates.parse_release(self.values[-1]))
        self.assertEqual(worker.catalog.behind_count,2)

    def test_preview_can_read_published_diary_without_mandatory_downgrade(self):
        window=QWidget()
        controller=updates.UpdateController(window,current_version='v1.6.0-preview.1',
            story_enabled=True,story_service=self.service)
        controller._story_catalog=self.service.refresh_catalog('v1.6.0-preview.1')
        controller._manual=True
        controller._received(updates.parse_release(self.values[1]))
        dialog=controller._dialog
        self.assertIsNotNone(dialog)
        self.assertFalse(dialog.mandatory)
        self.assertFalse(dialog.download_button.isEnabled())
        self.assertTrue(dialog.diary.latest.isEnabled())
        with patch('glass_ui.animate_content', side_effect=lambda widget, change: change()) as transition:
            dialog.diary.latest.click()
            self.assertEqual(dialog.diary.index, 1)
            self.assertEqual(transition.call_count, 1)
        self.assertFalse(dialog.diary.latest.isEnabled())
        dialog.diary.previous.click()
        self.assertTrue(dialog.diary.latest.isEnabled())
        with patch.object(updates.sys,'frozen',True,create=True),patch('ota_update.OtaDownloadWorker') as ota:
            controller._start_update()
            ota.assert_not_called()
        controller.close()
        window.deleteLater()

    def test_cached_dialog_opens_before_background_refresh_starts(self):
        self.service.refresh_catalog('v1.5')
        window=QWidget()
        controller=updates.UpdateController(window,current_version='v1.5',
            story_enabled=True,story_service=self.service)
        with patch.object(updates.ReleaseCheckWorker,'start') as start:
            controller.manual_check()
            self.assertIsNotNone(controller._dialog)
            self.assertIn('版本日记',controller._dialog.notes.toPlainText())
            start.assert_called_once()
        self.assertEqual(self.calls,[INDEX_API])
        controller.close();window.deleteLater()


if __name__=='__main__':
    unittest.main()
