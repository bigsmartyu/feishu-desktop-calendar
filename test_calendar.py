"""无需联网、凭据或真实日程。"""
import os
import sys
import time
import unittest
from datetime import datetime, date, timedelta
from pathlib import Path
from unittest.mock import patch, Mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
with patch.object(sys, "argv", [sys.argv[0], "--demo"]):
    import feishu_widget as fw

from PySide6.QtCore import QDate, QTime, QTimer, Qt
from PySide6.QtWidgets import QApplication, QToolButton, QMessageBox, QLabel


def wait_for(predicate, seconds=4):
    stop = time.monotonic() + seconds
    while time.monotonic() < stop:
        QApplication.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("界面没有按预期更新")


class CalendarTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        fw.BRIDGE = fw.Bridge()

    def test_calendar_boundaries(self):
        day = date(2026, 12, 31)
        e = fw.normalize({"summary": "跨年", "start_time": {"date": "2026-12-31"},
                          "end_time": {"date": "2027-01-01"}})
        self.assertEqual(fw.event_days(e), (day, day))
        self.assertFalse(fw.events_on([e], day + timedelta(days=1)))
        self.assertIsNone(fw.normalize({"status": "cancelled"}))
        self.assertIsNone(fw.normalize({"start_time": {}}))
        self.assertEqual(fw.clean_title("✅ 整理资料"), "整理资料")

    def test_add_and_midnight(self):
        d = fw.AddDialog(None, date(2026, 12, 31))
        d._ok()
        self.assertFalse(d.result())
        d.title.setText("测试")
        d.start.setTime(QTime(23, 30))
        d.end.setTime(QTime(0, 0))
        v = d.values()
        self.assertEqual(v["end"], datetime(2027, 1, 1))
        self.assertEqual(fw.event_days(v)[1], date(2026, 12, 31))
        d.end.setTime(QTime(0, 5))
        self.assertEqual(fw.event_days(d.values())[1], date(2027, 1, 1))
        d.allday.setChecked(True)
        self.assertEqual(d.values()["start"], d.values()["end"])
        self.assertFalse(d.end.isEnabled())

    @patch.object(fw, "load_json", return_value={})
    @patch.object(fw, "save_json")
    def test_request_shapes(self, save, load):
        f = fw.Feishu(dict(fw.DEFAULT_CONFIG))
        self.assertFalse(f.configured)
        with self.assertRaises(fw.NeedLogin):
            f.token()
        f.calendar_id = Mock(return_value="demo")
        f.api = Mock(return_value={"items": []})
        t = datetime(2026, 1, 2)
        f.create("全天", "", t, t, True)
        body = f.api.call_args.kwargs["json"]
        self.assertEqual(body["start_time"], body["end_time"])
        f.set_summary("event", "✅ 测试")
        self.assertEqual(f.api.call_args.args[0], "PATCH")
        f.delete("event")
        self.assertEqual(f.api.call_args.args[0], "DELETE")
        self.assertEqual(f.instances(t, t + timedelta(days=1)), [])

    @patch.object(fw, "load_json", return_value={})
    @patch.object(fw, "save_json")
    def test_retry_expired_token_once(self, save, load):
        f = fw.Feishu(dict(fw.DEFAULT_CONFIG))
        f.token = Mock(side_effect=["old", "new"])
        with patch.object(fw.requests, "request") as send:
            send.return_value.json.side_effect = [{"code": 99991661}, {"code": 0, "data": {"items": []}}]
            self.assertEqual(f.api("GET", "/example"), {"items": []})
            self.assertEqual(send.call_count, 2)

    @patch.object(fw, "save_json", side_effect=AssertionError("unexpected file write"))
    @patch.object(fw, "load_json", side_effect=AssertionError("unexpected credential read"))
    @patch.object(fw.requests.sessions.Session, "request", side_effect=AssertionError("unexpected HTTP"))
    def test_demo_ui(self, http, load, save):
        w = fw.Widget(dict(fw.DEFAULT_CONFIG))
        try:
            w.show()
            wait_for(lambda: len(w.today_events) == 4)
            self.assertIsInstance(w.fs, fw.DemoCalendar)
            self.assertTrue(w.is_done(w.today_events[0]))
            w.toggle_done(w.today_events[0])
            self.assertFalse(w.is_done(w.today_events[0]))
            w.seg_cal.click()
            self.assertEqual(w.stack.currentIndex(), 1)
            w.cal.setSelectedDate(QDate.currentDate().addDays(1))
            wait_for(lambda: "1 个日程" in w.day_title.text())
            w.seg_today.click()
            w.btn_collapse.click()
            self.assertTrue(w.collapsed)
            w.btn_collapse.click()
            self.assertFalse(w.collapsed)
            def fill():
                dlg = QApplication.activeModalWidget()
                dlg.title.setText("演示测试")
                dlg.allday.setChecked(True)
                dlg._ok()
            QTimer.singleShot(40, fill)
            w.btn_add.click()
            wait_for(lambda: len(w.today_events) == 5)
            ev = w.today_events[0]
            self.assertEqual(ev["summary"], "演示测试")
            w.today_list.vbox.itemAt(0).widget().findChild(QToolButton, "chk").click()
            self.assertTrue(w.is_done(ev))
            QTimer.singleShot(20, lambda: QApplication.activeModalWidget().done(QMessageBox.No))
            w.delete_event(ev)
            self.assertIn(ev["id"], w.fs.items)
            QTimer.singleShot(20, lambda: QApplication.activeModalWidget().done(QMessageBox.Yes))
            w.delete_event(ev)
            wait_for(lambda: len(w.today_events) == 4)
            self.assertNotIn(ev["id"], w.fs.items)
            http.assert_not_called()
            save.assert_not_called()
            load.assert_not_called()
        finally:
            w.tray.hide()
            w.close()


if __name__ == "__main__":
    unittest.main()
