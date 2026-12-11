import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QDate
from PySide6.QtGui import QImage,QPainter
from PySide6.QtWidgets import QApplication,QWidget
from app_state import AppState
from feature_dialogs import CheckInDialog
from checkin_stamps import STAMPS,ensure_stamp,month_stamps,stamp_path


class CheckInStampTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='xphos-stamp-test-')
        self.state=AppState(Path(self.temp.name)/'state')
        self.parent=QWidget();self.parent.lang='简体中文';self.parent.background_store=None
        self.parent.palette_tokens=dict(bg='#10141c',field='#111822',card='#171e29',panel='#141b25',
            text='#e9edf6',muted='#99a6bb',small='#748399',line='#2a3445',accent='#9cb3ff',
            hover='#222f43',button='#a7bcff',button_text='#14203c',glow='#b89af4')
        self.dialogs=[]

    def tearDown(self):
        for dialog in self.dialogs:dialog.close();dialog.deleteLater()
        self.parent.deleteLater();self.app.processEvents();self.state.close();self.temp.cleanup()

    def dialog(self):
        dialog=CheckInDialog(self.parent,self.state);self.dialogs.append(dialog);return dialog

    def test_random_choice_is_persisted_and_repeated_check_does_not_reroll(self):
        today=QDate.currentDate().toString('yyyy-MM-dd')
        choose=Mock(return_value=STAMPS[1])
        self.assertEqual(ensure_stamp(self.state,today,choose=choose),STAMPS[1])
        self.assertEqual(ensure_stamp(self.state,today,choose=choose),STAMPS[1])
        choose.assert_called_once_with(STAMPS)
        reopened=AppState(self.state.data_dir)
        try:self.assertEqual(month_stamps(reopened,today[:7])[today],STAMPS[1])
        finally:reopened.close()

    def test_dirty_metadata_never_becomes_an_arbitrary_asset_path(self):
        self.state.set_setting('ui/checkin-stamps/2026-12',{'2026-12-11':'../../private.ico',
            'bad-date':STAMPS[0],'2026-11-01':STAMPS[2],'2026-12-12':STAMPS[1]})
        self.assertEqual(month_stamps(self.state,'2026-12'),{'2026-12-12':STAMPS[1]})
        with self.assertRaises(ValueError):stamp_path('../../private.ico')

    def test_stamp_keeps_checkin_idempotence_and_survives_dialog_reopen(self):
        dialog=self.dialog();dialog.check_in();dialog.check_in()
        today=QDate.currentDate().toString('yyyy-MM-dd')
        chosen=dialog.stamp_preview.name
        self.assertIn(chosen,STAMPS)
        self.assertEqual(self.state.checkin_stats()['total'],1)
        self.assertFalse(dialog.button.isEnabled())
        reopened=self.dialog()
        self.assertEqual(reopened.stamp_preview.name,chosen)
        self.assertEqual(reopened.calendar.stamps[today],chosen)
        self.assertIn('盖章',reopened.button.text())
        reopened.show();self.app.processEvents()
        self.assertFalse(reopened.grab().isNull())

    def test_existing_ledger_gains_only_visual_metadata(self):
        self.state.check_in();before=self.state.checkin_stats()
        dialog=self.dialog();first=dict(dialog.calendar.stamps)
        self.assertTrue(first)
        dialog.paint_month(dialog.calendar.yearShown(),dialog.calendar.monthShown())
        self.assertEqual(dialog.calendar.stamps,first)
        self.assertEqual(self.state.checkin_stats(),before)

    def test_original_ico_bytes_and_icons_are_valid(self):
        expected={'cathead_calico.ico':5510,'cathead_mint.ico':5139,'cathead_butter.ico':4597}
        for name in STAMPS:
            path=stamp_path(name)
            self.assertEqual(path.stat().st_size,expected[name])
            self.assertEqual(path.read_bytes()[:4],b'\0\0\1\0')


if __name__=='__main__':unittest.main()
