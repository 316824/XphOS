import gc
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtWidgets import QApplication
from gui_gc import GuiGarbageCollector


class GuiGarbageCollectorTests(unittest.TestCase):
    def test_automatic_collection_is_restored_and_old_cycles_are_periodically_reclaimed(self):
        app = QApplication.instance() or QApplication([])
        original = gc.isenabled()
        gc.enable()
        guard = GuiGarbageCollector(app)
        try:
            self.assertFalse(gc.isenabled())
            self.assertTrue(guard.timer.isActive())
            with patch('gui_gc.gc.collect') as collect, patch('gui_gc.gc.get_count', return_value=(100000, 0, 0)):
                for _ in range(15):
                    guard.collect_if_needed()
                self.assertEqual(collect.call_count, 16)
                self.assertEqual(collect.call_args_list[0].args, (0,))
                self.assertEqual(collect.call_args_list[-1].args, ())
            guard.close()
            self.assertTrue(gc.isenabled())
            self.assertFalse(guard.timer.isActive())
        finally:
            guard.close()
            guard.deleteLater()
            if not original:
                gc.disable()


if __name__ == '__main__':
    unittest.main()
