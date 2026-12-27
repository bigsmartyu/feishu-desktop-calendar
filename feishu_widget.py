# -*- coding: utf-8 -*-
"""
飞书日程桌面浮窗

- 读取飞书主日历（用户身份 OAuth），定时自动同步
- 今日视图 / 月历视图
- 新建日程 -> 直接写入飞书
- 标记完成 -> 标题加「✅ 」前缀同步到飞书（无权限时仅本地记录）
- 托盘菜单：置顶、开机自启、重新登录、退出
"""
import sys
import json
import time
import secrets
import threading
import traceback
import webbrowser
from datetime import datetime, date, timedelta, time as dtime
from pathlib import Path
from urllib.parse import urlencode, urlparse, parse_qs
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests
from PySide6.QtCore import Qt, QObject, Signal, Slot, QTimer, QDate, QTime, QPoint, QRect, QRectF
from PySide6.QtGui import (QPixmap, QPainter, QColor, QIcon, QFont, QAction, QPainterPath,
                           QTextCharFormat, QPen, QGuiApplication)
from PySide6.QtWidgets import (QApplication, QWidget, QLabel, QPushButton, QVBoxLayout, QHBoxLayout,
                               QScrollArea, QFrame, QCalendarWidget, QCheckBox, QDialog, QLineEdit,
                               QDateEdit, QTimeEdit, QPlainTextEdit, QFormLayout, QDialogButtonBox,
                               QMessageBox, QSystemTrayIcon, QMenu, QSizeGrip, QStackedWidget,
                               QToolButton, QButtonGroup)
from PySide6.QtNetwork import QLocalServer, QLocalSocket

# ---------------------------------------------------------------- Windows：贴到桌面最底层
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class WINDOWPOS(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("hwndInsertAfter", wintypes.HWND),
                    ("x", ctypes.c_int), ("y", ctypes.c_int), ("cx", ctypes.c_int),
                    ("cy", ctypes.c_int), ("flags", ctypes.c_uint)]

    _user32 = ctypes.windll.user32
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    _user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    _user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    _user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongPtrW.restype = ctypes.c_void_p
    _user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    _user32.FindWindowW.restype = wintypes.HWND
    _user32.IsWindow.argtypes = [wintypes.HWND]
    GWLP_HWNDPARENT = -8
    HWND_BOTTOM = 1
    WM_WINDOWPOSCHANGING = 0x0046
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0004, 0x0010

# ---------------------------------------------------------------- 路径与常量
APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
CONFIG_PATH = APP_DIR / "config.json"
TOKEN_PATH = DATA_DIR / "token.json"
STATE_PATH = DATA_DIR / "state.json"
LOG_PATH = DATA_DIR / "widget.log"
DEMO = "--demo" in sys.argv


APP_NAME = "飞书日程"
RUN_KEY_NAME = "FeishuDesktopCalendar"
INSTANCE_KEY = "feishu_desktop_calendar_v1" + ("_demo" if DEMO else "")
DONE_PREFIX = "✅ "
WEEK = "一二三四五六日"
# 用户身份，允许操作日程及刷新登录状态。
SCOPES = "calendar:calendar offline_access"
# 飞书全天日程的 end_time.date 两边语义不一致，别用一个开关管两头：
#   读取：end 不含当天 —— 1 天日程存成 8日 -> 9日
#   写入：end 含当天   —— 传 8日 -> 8日，飞书存成 8日 -> 9日
# 下面这个只用于「读取」时判断。若哪天飞书改成读取也含当天，把它置 False 即可。
ALLDAY_END_EXCLUSIVE = True

DEFAULT_CONFIG = {
    "app_id": "",
    "app_secret": "",
    "redirect_port": 18765,
    "refresh_seconds": 60,
    "sync_done_to_feishu": False,
    "opacity": 0.92,
}

if not DEMO:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def log(msg):
    if DEMO:
        return
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except Exception:
        pass


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if not CONFIG_PATH.exists():
        save_json(CONFIG_PATH, DEFAULT_CONFIG)
    cfg.update(load_json(CONFIG_PATH, {}))
    return cfg


# ---------------------------------------------------------------- 开机自启（当前用户，注册表 Run）
def _autostart_cmd():
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    if pyw.exists():
        exe = pyw
    return f'"{exe}" "{Path(__file__).resolve()}"'


def autostart_enabled():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            val, _ = winreg.QueryValueEx(k, RUN_KEY_NAME)
            return bool(val)
    except Exception:
        return False


def set_autostart(on):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                        0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_KEY_NAME, 0, winreg.REG_SZ, _autostart_cmd())
        else:
            try:
                winreg.DeleteValue(k, RUN_KEY_NAME)
            except FileNotFoundError:
                pass


# ---------------------------------------------------------------- 飞书接口
class DemoCalendar:
    """本地演示只用内存中的示例，不读取飞书凭据。"""
    configured = logged_in = True

    def __init__(self):
        self.items = {}
        self.lock = threading.RLock()
        day = datetime.combine(date.today(), dtime.min)
        for offset, title, hour, minutes, place in (
            (0, "✅ 整理本周笔记", 9, 30, ""),
            (0, "产品讨论会", 15, 45, "会议室 A"),
            (0, "录制演示视频", 16, 60, ""),
            (0, "去公园散步", 19, 30, "湖边"),
            (-3, "✅ 校对文档", 10, 30, ""),
            (-7, "✅ 周会", 9, 30, ""),
            (1, "看展", 10, 90, ""),
            (4, "读书会", 20, 45, ""),
            (8, "分享会", 14, 60, ""),
        ):
            start = day + timedelta(days=offset, hours=hour)
            self.create(title, "", start, start + timedelta(minutes=minutes), False, place)

    def instances(self, start, end):
        with self.lock:
            return [dict(e) for e in self.items.values() if e["start"] < end and e["end"] > start]

    def create(self, summary, description, start, end, all_day, location=""):
        eid = secrets.token_hex(8)
        with self.lock:
            self.items[eid] = dict(id=eid, summary=summary, description=description,
                                   start=start, end=end + timedelta(days=1) if all_day else end,
                                   all_day=all_day, location=location, app_link="")
        return eid

    def delete(self, event_id):
        with self.lock:
            self.items.pop(event_id, None)

    def set_summary(self, event_id, summary):
        with self.lock:
            self.items[event_id]["summary"] = summary


class NeedLogin(Exception):
    pass


class FeishuError(Exception):
    pass


def _parse_time(t):
    if t.get("date"):
        return datetime.strptime(t["date"], "%Y-%m-%d"), True
    return datetime.fromtimestamp(int(t["timestamp"])), False


def normalize(item):
    if item.get("status") == "cancelled":
        return None
    try:
        start, all_day = _parse_time(item.get("start_time") or {})
        end, _ = _parse_time(item.get("end_time") or item.get("start_time") or {})
    except Exception:
        return None
    summary = item.get("summary") or "（无主题）"
    return {
        "id": item.get("event_id", ""),
        "summary": summary,
        "description": item.get("description") or "",
        "start": start,
        "end": end,
        "all_day": all_day,
        "location": ((item.get("location") or {}).get("name")) or "",
        "app_link": item.get("app_link") or "",
    }


def event_days(ev):
    """返回日程覆盖的 (第一天, 最后一天)。"""
    s, e = ev["start"], ev["end"]
    first = s.date()
    if ev["all_day"]:
        last = (e - timedelta(days=1)).date() if (ALLDAY_END_EXCLUSIVE and e > s) else e.date()
    else:
        last = max(s, e - timedelta(seconds=1)).date()
    return first, max(first, last)


def events_on(events, d):
    out = [ev for ev in events if event_days(ev)[0] <= d <= event_days(ev)[1]]
    out.sort(key=lambda ev: (not ev["all_day"], ev["start"]))
    return out


class Feishu:
    BASE = "https://open.feishu.cn/open-apis"

    def __init__(self, cfg):
        self.cfg = cfg
        self.tok = load_json(TOKEN_PATH, {})
        self.lock = threading.RLock()

    # ---- 状态
    @property
    def configured(self):
        return bool(str(self.cfg.get("app_id", "")).startswith("cli_") and self.cfg.get("app_secret"))

    @property
    def logged_in(self):
        return bool(self.tok.get("refresh_token") or self.tok.get("access_token"))

    def redirect_uri(self):
        return f"http://127.0.0.1:{int(self.cfg.get('redirect_port', 18765))}/callback"

    def auth_url(self, state):
        q = urlencode({
            "client_id": self.cfg["app_id"],
            "redirect_uri": self.redirect_uri(),
            "scope": SCOPES,
            "state": state,
            "response_type": "code",
        })
        return "https://accounts.feishu.cn/open-apis/authen/v1/authorize?" + q

    # ---- 令牌
    def _token_req(self, body):
        body = dict(body, client_id=self.cfg["app_id"], client_secret=self.cfg["app_secret"])
        r = requests.post(self.BASE + "/authen/v2/oauth/token", json=body, timeout=15)
        try:
            j = r.json()
        except ValueError:
            raise FeishuError(f"令牌接口 HTTP {r.status_code}")
        if j.get("code") != 0 or not j.get("access_token"):
            raise FeishuError(f"{j.get('code')} {j.get('error_description') or j.get('msg') or j.get('error')}")
        now = time.time()
        self.tok["access_token"] = j["access_token"]
        self.tok["expires_at"] = now + int(j.get("expires_in") or 7200)
        if j.get("refresh_token"):
            self.tok["refresh_token"] = j["refresh_token"]
            self.tok["refresh_expires_at"] = now + int(j.get("refresh_token_expires_in") or 0)
        save_json(TOKEN_PATH, self.tok)

    def exchange_code(self, code):
        with self.lock:
            self.tok = {}
            self._token_req({"grant_type": "authorization_code", "code": code,
                             "redirect_uri": self.redirect_uri()})

    def logout(self):
        with self.lock:
            self.tok = {}
            save_json(TOKEN_PATH, self.tok)

    def token(self):
        with self.lock:
            if self.tok.get("access_token") and time.time() < self.tok.get("expires_at", 0) - 300:
                return self.tok["access_token"]
            rt = self.tok.get("refresh_token")
            if not rt:
                raise NeedLogin("尚未登录飞书")
            try:
                self._token_req({"grant_type": "refresh_token", "refresh_token": rt})
            except FeishuError as e:
                log("refresh failed")
                raise NeedLogin(f"登录已失效，请重新登录（{e}）")
            return self.tok["access_token"]

    def api(self, method, path, _retry=True, **kw):
        headers = {"Authorization": "Bearer " + self.token(),
                   "Content-Type": "application/json; charset=utf-8"}
        r = requests.request(method, self.BASE + path, headers=headers, timeout=20, **kw)
        try:
            j = r.json()
        except ValueError:
            raise FeishuError(f"HTTP {r.status_code}")
        code = j.get("code")
        if code in (99991661, 99991663, 99991668, 99991677) and _retry:
            with self.lock:
                self.tok["expires_at"] = 0
            return self.api(method, path, _retry=False, **kw)
        if code != 0:
            raise FeishuError(f"飞书错误 {code}：{j.get('msg')}")
        return j.get("data") or {}

    # ---- 日历
    def calendar_id(self):
        cid = self.tok.get("calendar_id")
        if cid:
            return cid
        d = self.api("POST", "/calendar/v4/calendars/primary")
        cals = d.get("calendars") or []
        if not cals:
            raise FeishuError("没有找到你的主日历")
        cid = cals[0]["calendar"]["calendar_id"]
        with self.lock:
            self.tok["calendar_id"] = cid
            save_json(TOKEN_PATH, self.tok)
        return cid

    def instances(self, start, end):
        """按时间段拉取日程（自动展开重复日程），区间不超过 40 天。"""
        d = self.api("GET", f"/calendar/v4/calendars/{self.calendar_id()}/events/instance_view",
                     params={"start_time": str(int(start.timestamp())),
                             "end_time": str(int(end.timestamp()))})
        return [ev for ev in (normalize(i) for i in d.get("items") or []) if ev]

    def create(self, summary, description, start, end, all_day):
        if all_day:
            # 写入时 end_time.date 含当天：单日日程要传 start == end，不能 +1 天，
            # 否则飞书会存成两天，浮窗里就会跨一天显示。
            st, et = {"date": start.strftime("%Y-%m-%d")}, {"date": end.strftime("%Y-%m-%d")}
        else:
            st, et = {"timestamp": str(int(start.timestamp()))}, {"timestamp": str(int(end.timestamp()))}
        body = {"summary": summary, "description": description, "need_notification": False,
                "start_time": st, "end_time": et}
        return self.api("POST", f"/calendar/v4/calendars/{self.calendar_id()}/events", json=body)

    def set_summary(self, event_id, summary):
        return self.api("PATCH", f"/calendar/v4/calendars/{self.calendar_id()}/events/{event_id}",
                        json={"summary": summary})

    def delete(self, event_id):
        return self.api("DELETE", f"/calendar/v4/calendars/{self.calendar_id()}/events/{event_id}",
                        params={"need_notification": "false"})

    # ---- 授权流程（在后台线程运行）
    def login_flow(self):
        state = secrets.token_urlsafe(16)
        result = {}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(h):
                u = urlparse(h.path)
                if u.path != "/callback":
                    h.send_response(404)
                    h.end_headers()
                    return
                q = parse_qs(u.query)
                ok = q.get("state", [""])[0] == state and bool(q.get("code"))
                msg = ("授权成功，可以关闭此页面，回到桌面浮窗。" if ok
                       else "授权失败或已取消，请回到浮窗重新登录。")
                html = (f"<html><head><meta charset='utf-8'><title>飞书日程</title></head>"
                        f"<body style='font-family:Microsoft YaHei;background:#12161E;color:#E6EAF2;"
                        f"display:flex;align-items:center;justify-content:center;height:90vh'>"
                        f"<h2>{msg}</h2></body></html>")
                h.send_response(200)
                h.send_header("Content-Type", "text/html; charset=utf-8")
                h.end_headers()
                h.wfile.write(html.encode("utf-8"))
                result["code"] = q["code"][0] if ok else None
                result["error"] = q.get("error", [""])[0]
                result["done"] = True

            def log_message(h, *a):
                pass

        port = int(self.cfg.get("redirect_port", 18765))
        try:
            srv = HTTPServer(("127.0.0.1", port), Handler)
        except OSError as e:
            raise FeishuError(f"本地端口 {port} 被占用，请在 config.json 换一个 redirect_port（{e}）")
        srv.timeout = 1
        webbrowser.open(self.auth_url(state))
        deadline = time.time() + 300
        try:
            while not result.get("done") and time.time() < deadline:
                srv.handle_request()
        finally:
            srv.server_close()
        if not result.get("done"):
            raise FeishuError("等待授权超时（5 分钟）")
        if not result.get("code"):
            raise FeishuError(f"授权未完成：{result.get('error') or '已取消'}")
        self.exchange_code(result["code"])
        self.calendar_id()
        return True


# ---------------------------------------------------------------- 后台任务 -> 主线程回调
class Bridge(QObject):
    finished = Signal(object, object, object)

    def __init__(self):
        super().__init__()
        self.finished.connect(self._deliver)

    @Slot(object, object, object)
    def _deliver(self, cb, res, err):
        try:
            cb(res, err)
        except Exception:
            log(traceback.format_exc())


BRIDGE = None
INSTANCE_SERVER = None


def run_async(fn, cb, *args):
    def work():
        try:
            res, err = fn(*args), None
        except Exception as e:  # noqa
            res, err = None, e
            if not isinstance(e, NeedLogin):
                log(f"Calendar task failed: {type(e).__name__}")
        BRIDGE.finished.emit(cb, res, err)
    threading.Thread(target=work, daemon=True).start()


# ---------------------------------------------------------------- 样式
STYLE = """
* { font-family: "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC"; }
QWidget { color: #E6EAF2; font-size: 13px; }
QLabel#dateLabel { font-size: 17px; font-weight: 600; }
QLabel#subLabel, QLabel#timeLabel { color: #8B95A7; font-size: 12px; }
QLabel#statusLabel { color: #8B95A7; font-size: 11px; }
QLabel#statusLabel[err="true"] { color: #FF8A80; }
QLabel#emptyLabel { color: #6B7686; font-size: 13px; padding: 24px 0; }
QLabel#dayTitle { font-size: 13px; font-weight: 600; color: #C9D1DD; padding: 2px 2px; }
QToolButton#hbtn { background: transparent; border: none; color: #C9D1DD; font-size: 16px;
                   min-width: 26px; min-height: 26px; border-radius: 6px; }
QToolButton#hbtn:hover { background: rgba(255,255,255,0.12); }
QToolButton#hbtn::menu-indicator { image: none; }
QPushButton#seg { background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.10);
                  padding: 4px 14px; color: #AEB7C6; }
QPushButton#seg:checked { background: #3370FF; color: white; border-color: #3370FF; }
QPushButton#segL { border-top-left-radius: 8px; border-bottom-left-radius: 8px; }
QPushButton#primary { background: #3370FF; border: none; color: white; padding: 8px 18px;
                      border-radius: 8px; font-size: 14px; }
QPushButton#primary:hover { background: #4C82FF; }
QPushButton#ghost { background: rgba(255,255,255,0.08); border: none; color: #C9D1DD;
                    padding: 6px 14px; border-radius: 8px; }
QScrollArea { background: transparent; border: none; }
QWidget#listHost { background: transparent; }
QScrollBar:vertical { width: 6px; background: transparent; margin: 2px; }
QScrollBar::handle:vertical { background: rgba(255,255,255,0.20); border-radius: 3px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QFrame#eventRow { background: rgba(255,255,255,0.05); border-radius: 9px; }
QFrame#eventRow:hover { background: rgba(255,255,255,0.10); }
QToolButton#chk { border: 1.5px solid #6B7686; border-radius: 9px; background: transparent;
                  color: white; font-size: 11px; font-weight: bold; padding: 0; }
QToolButton#chk:hover { border-color: #3370FF; }
QToolButton#chk:checked { background: #34C759; border-color: #34C759; }
QMenu { background: #1E232D; border: 1px solid #333B48; padding: 4px; color: #E6EAF2; }
QMenu::item { padding: 6px 22px 6px 18px; border-radius: 4px; }
QMenu::item:selected { background: #3370FF; }
QMenu::separator { height: 1px; background: #333B48; margin: 4px 6px; }
QCalendarWidget QWidget#qt_calendar_navigationbar { background-color: #1A1F29;
        border-top-left-radius: 10px; border-top-right-radius: 10px; }
QCalendarWidget QToolButton { color: #E6EAF2; background: transparent; font-size: 14px;
                              font-weight: 600; padding: 4px 8px; border-radius: 6px; }
QCalendarWidget QToolButton:hover { background: rgba(255,255,255,0.12); }
QCalendarWidget QToolButton::menu-indicator { image: none; }
QCalendarWidget QSpinBox { background: #252B36; color: #E6EAF2; border: none; }
QCalendarWidget QAbstractItemView { background-color: #1A1F29; alternate-background-color: #1A1F29;
                                    color: #E6EAF2; outline: 0; border: none;
                                    border-bottom-left-radius: 10px; border-bottom-right-radius: 10px;
                                    selection-background-color: #3370FF; selection-color: white; }
QCalendarWidget QAbstractItemView:disabled { color: #4F5866; }
QDialog { background: #1B2029; }
QDialog QLabel { color: #C9D1DD; }
QLineEdit, QDateEdit, QTimeEdit, QPlainTextEdit { background: #252B36; border: 1px solid #384152;
        border-radius: 6px; padding: 5px 7px; color: #E6EAF2; selection-background-color: #3370FF; }
QLineEdit:focus, QDateEdit:focus, QTimeEdit:focus, QPlainTextEdit:focus { border-color: #3370FF; }
QCheckBox { color: #C9D1DD; }
QDialogButtonBox QPushButton { background: #2B3240; border: none; color: #E6EAF2; padding: 6px 16px;
                               border-radius: 6px; min-width: 64px; }
QDialogButtonBox QPushButton:default { background: #3370FF; color: white; }
QToolTip { background: #1E232D; color: #E6EAF2; border: 1px solid #333B48; padding: 6px; }
"""


def fmt_day(d):
    return f"{d.month}月{d.day}日 周{WEEK[d.weekday()]}"


def time_text(ev):
    if ev["all_day"]:
        first, last = event_days(ev)
        return "全天" if first == last else f"全天 {first:%m/%d} – {last:%m/%d}"
    s, e = ev["start"], ev["end"]
    if s.date() == e.date() or (e.time() == dtime(0) and e.date() == s.date() + timedelta(days=1)):
        return f"{s:%H:%M} – {e:%H:%M}"
    return f"{s:%m/%d %H:%M} – {e:%m/%d %H:%M}"


def clean_title(t):
    return t[len(DONE_PREFIX):] if t.startswith(DONE_PREFIX) else (t[1:].lstrip() if t.startswith("✅") else t)


# ---------------------------------------------------------------- 组件
class EventRow(QFrame):
    def __init__(self, ev, done, on_toggle, on_delete):
        super().__init__()
        self.setObjectName("eventRow")
        now = datetime.now()
        ongoing = (not ev["all_day"]) and ev["start"] <= now < ev["end"]
        past = (not ev["all_day"]) and ev["end"] <= now

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 7, 10, 7)
        lay.setSpacing(9)

        bar = QFrame()
        bar.setFixedWidth(3)
        color = "#34C759" if done else ("#3370FF" if ongoing else ("#4F5866" if past else "#FFB020"))
        bar.setStyleSheet(f"background:{color}; border-radius:1px;")
        lay.addWidget(bar)

        chk = QToolButton()
        chk.setObjectName("chk")
        chk.setCheckable(True)
        chk.setChecked(done)
        chk.setText("✓" if done else "")
        chk.setFixedSize(18, 18)
        chk.setCursor(Qt.PointingHandCursor)
        chk.setToolTip("取消完成" if done else "标记完成")
        chk.clicked.connect(lambda: on_toggle(ev))
        lay.addWidget(chk, 0, Qt.AlignTop)

        col = QVBoxLayout()
        col.setSpacing(2)
        title = QLabel(clean_title(ev["summary"]))
        title.setTextFormat(Qt.PlainText)
        title.setWordWrap(True)
        f = title.font()
        f.setPointSizeF(10.5)
        if done:
            f.setStrikeOut(True)
        title.setFont(f)
        if done or past:
            title.setStyleSheet("color:#7D8796;")
        col.addWidget(title)
        extra = time_text(ev) + ("  · 进行中" if ongoing and not done else "")
        if ev["location"]:
            extra += f"  · {ev['location']}"
        t = QLabel(extra)
        t.setTextFormat(Qt.PlainText)
        t.setWordWrap(True)
        t.setObjectName("timeLabel")
        col.addWidget(t)
        lay.addLayout(col, 1)

        tip = clean_title(ev["summary"]) + "\n" + time_text(ev)
        if ev["description"]:
            tip += "\n\n" + ev["description"][:400]
        from html import escape
        self.setToolTip("<qt>" + escape(tip).replace("\n", "<br>") + "</qt>")

        self.setContextMenuPolicy(Qt.CustomContextMenu)

        def menu(pos):
            m = QMenu(self)
            m.addAction("取消完成" if done else "标记完成", lambda: on_toggle(ev))
            if (ev.get("app_link") or "").startswith("https://"):
                m.addAction("在飞书中打开", lambda: webbrowser.open(ev["app_link"]))
            m.addSeparator()
            m.addAction("删除日程", lambda: on_delete(ev))
            m.exec(self.mapToGlobal(pos))
        self.customContextMenuRequested.connect(menu)


class EventList(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        self.viewport().setAutoFillBackground(False)
        host = QWidget()
        host.setObjectName("listHost")
        host.setAutoFillBackground(False)
        self.vbox = QVBoxLayout(host)
        self.vbox.setContentsMargins(0, 0, 4, 0)
        self.vbox.setSpacing(6)
        self.vbox.addStretch(1)
        self.setWidget(host)

    def set_rows(self, widgets):
        while self.vbox.count() > 1:
            it = self.vbox.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for i, w in enumerate(widgets):
            self.vbox.insertWidget(i, w)


class Calendar(QCalendarWidget):
    def __init__(self):
        super().__init__()
        self.marks = {}  # date -> (总数, 全部完成)
        self.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        self.setHorizontalHeaderFormat(QCalendarWidget.SingleLetterDayNames)
        self.setGridVisible(False)
        self.setFirstDayOfWeek(Qt.Monday)
        self.setNavigationBarVisible(True)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor("#E6EAF2"))
        for d in (Qt.Saturday, Qt.Sunday):
            self.setWeekdayTextFormat(d, fmt)
        hfmt = QTextCharFormat()
        hfmt.setForeground(QColor("#8B95A7"))
        hfmt.setBackground(QColor("#1A1F29"))
        self.setHeaderTextFormat(hfmt)
        from PySide6.QtGui import QPalette
        pal = self.palette()
        for role in (QPalette.Base, QPalette.AlternateBase, QPalette.Window, QPalette.Button):
            pal.setColor(role, QColor("#1A1F29"))
        for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
            pal.setColor(role, QColor("#E6EAF2"))
        self.setPalette(pal)
        for name, txt in (("qt_calendar_prevmonth", "‹"), ("qt_calendar_nextmonth", "›")):
            b = self.findChild(QToolButton, name)
            if b:
                b.setIcon(QIcon())
                b.setText(txt)
                b.setStyleSheet("font-size:20px; padding:0 10px;")
        view = self.findChild(QWidget, "qt_calendar_calendarview")
        if view:
            view.setAutoFillBackground(False)
            if hasattr(view, "viewport"):
                view.viewport().setAutoFillBackground(False)

    def paintCell(self, p, rect, qd):
        d = qd.toPython()
        in_month = qd.month() == self.monthShown()
        selected = qd == self.selectedDate()
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(rect).adjusted(3, 2, -3, -2)
        if selected:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#3370FF"))
            p.drawRoundedRect(r, 8, 8)
        elif qd == QDate.currentDate():
            p.setPen(QPen(QColor("#3370FF"), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, 8, 8)
        color = QColor("#FFFFFF") if selected else (QColor("#E6EAF2") if in_month else QColor("#4F5866"))
        p.setPen(color)
        f = p.font()
        f.setPointSizeF(10)
        f.setBold(qd == QDate.currentDate())
        p.setFont(f)
        p.drawText(rect.adjusted(0, -4, 0, -4), Qt.AlignCenter, str(qd.day()))
        m = self.marks.get(d)
        if m and in_month:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#FFFFFF") if selected else QColor("#34C759" if m[1] else "#FFB020"))
            p.drawEllipse(QPoint(rect.center().x(), rect.bottom() - 6), 2.5, 2.5)
        p.restore()


class AddDialog(QDialog):
    def __init__(self, parent, d):
        super().__init__(parent)
        self.setWindowTitle("新建示例日程" if DEMO else "新建日程（同步到飞书）")
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.setMinimumWidth(340)
        form = QFormLayout(self)
        form.setSpacing(10)
        self.title = QLineEdit()
        self.title.setPlaceholderText("要做什么？")
        self.date = QDateEdit(QDate(d.year, d.month, d.day))
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("yyyy-MM-dd ddd")
        self.allday = QCheckBox("全天")
        now = datetime.now()
        if d == now.date():
            m = (now.minute // 30 + 1) * 30
            st = (datetime.combine(d, dtime(now.hour)) + timedelta(minutes=m)).time()
        else:
            st = dtime(9, 0)
        self.start = QTimeEdit(QTime(st.hour, st.minute))
        self.end = QTimeEdit(QTime(st.hour, st.minute).addSecs(3600))
        from PySide6.QtWidgets import QAbstractSpinBox
        for w in (self.start, self.end):
            w.setDisplayFormat("HH:mm")
            w.setButtonSymbols(QAbstractSpinBox.NoButtons)
            w.setAlignment(Qt.AlignCenter)
        self.start.timeChanged.connect(self._sync_end)
        self.allday.toggled.connect(lambda on: (self.start.setEnabled(not on), self.end.setEnabled(not on)))
        self.desc = QPlainTextEdit()
        self.desc.setPlaceholderText("备注（可选）")
        self.desc.setFixedHeight(70)
        row = QHBoxLayout()
        row.addWidget(self.start)
        row.addWidget(QLabel("至"))
        row.addWidget(self.end)
        form.addRow("标题", self.title)
        form.addRow("日期", self.date)
        form.addRow("", self.allday)
        form.addRow("时间", row)
        form.addRow("备注", self.desc)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("添加示例" if DEMO else "添加到飞书")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        self._last_start = self.start.time()

    def _sync_end(self, t):
        diff = self._last_start.secsTo(self.end.time())
        self.end.setTime(t.addSecs(diff if diff > 0 else 3600))
        self._last_start = t

    def _ok(self):
        if not self.title.text().strip():
            self.title.setFocus()
            self.title.setPlaceholderText("请先填写标题")
            return
        self.accept()

    def values(self):
        d = self.date.date().toPython()
        if self.allday.isChecked():
            s = e = datetime.combine(d, dtime(0))
        else:
            s = datetime.combine(d, self.start.time().toPython())
            e = datetime.combine(d, self.end.time().toPython())
            if e <= s:
                e += timedelta(days=1)
        return dict(summary=self.title.text().strip(), description=self.desc.toPlainText().strip(),
                    start=s, end=e, all_day=self.allday.isChecked())


class DragHeader(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self._off = None

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._off = e.globalPosition().toPoint() - self.win.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._off is not None and e.buttons() & Qt.LeftButton:
            self.win.move(e.globalPosition().toPoint() - self._off)

    def mouseReleaseEvent(self, e):
        self._off = None
        self.win.save_geometry()

    def mouseDoubleClickEvent(self, e):
        self.win.toggle_collapse()


# ---------------------------------------------------------------- 主窗口
class Widget(QWidget):
    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.fs = DemoCalendar() if DEMO else Feishu(cfg)
        self.state = {} if DEMO else load_json(STATE_PATH, {})
        self.state.setdefault("done", {})
        self.today_events = []
        self.month_events = []
        self.month_key = None
        self.seq = 0
        self.busy_login = False
        self.collapsed = False
        self.last_sync = None

        self.setWindowTitle(APP_NAME)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._apply_flags()
        self.setStyleSheet(STYLE)
        self.setMinimumSize(300, 150)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 14, 8)
        root.setSpacing(8)

        # 顶栏：logo + 按钮
        header = DragHeader(self)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(2)
        logo = QLabel("日程演示" if DEMO else "飞书日程")
        logo.setStyleSheet("font-size:18px;font-weight:700;color:#E6EAF2;padding:4px 0;")
        logo.setToolTip("拖动以移动，双击可折叠")
        hl.addWidget(logo)
        hl.addStretch(1)
        self.btn_refresh = self._hbtn("⟳", "立即同步", self.refresh)
        self.btn_add = self._hbtn("＋", "新建日程", self.add_event)
        self.btn_collapse = self._hbtn("–", "收起 / 展开（也可双击顶栏）", self.toggle_collapse)
        self.btn_menu = self._hbtn("⋯", "更多", None)
        for b in (self.btn_refresh, self.btn_add, self.btn_collapse, self.btn_menu):
            hl.addWidget(b)
        root.addWidget(header)

        # 日期行 + 视图切换
        self.body = QWidget()
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(8)
        drow = QHBoxLayout()
        dcol = QVBoxLayout()
        dcol.setSpacing(0)
        self.date_label = QLabel()
        self.date_label.setObjectName("dateLabel")
        self.sub_label = QLabel()
        self.sub_label.setObjectName("subLabel")
        dcol.addWidget(self.date_label)
        dcol.addWidget(self.sub_label)
        drow.addLayout(dcol, 1)
        self.seg_today = QPushButton("今日")
        self.seg_cal = QPushButton("日历")
        grp = QButtonGroup(self)
        for i, b in enumerate((self.seg_today, self.seg_cal)):
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            grp.addButton(b, i)
        self.seg_today.setStyleSheet("border-top-left-radius:8px;border-bottom-left-radius:8px;"
                                     "border-top-right-radius:0;border-bottom-right-radius:0;")
        self.seg_cal.setStyleSheet("border-top-right-radius:8px;border-bottom-right-radius:8px;"
                                   "border-top-left-radius:0;border-bottom-left-radius:0;border-left:none;")
        grp.idClicked.connect(self.set_view)
        seg = QHBoxLayout()
        seg.setSpacing(0)
        seg.addWidget(self.seg_today)
        seg.addWidget(self.seg_cal)
        drow.addLayout(seg)
        bl.addLayout(drow)

        self.stack = QStackedWidget()
        # 页 0：今日
        self.today_list = EventList()
        self.stack.addWidget(self.today_list)
        # 页 1：日历
        calpage = QWidget()
        cl = QVBoxLayout(calpage)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(6)
        self.cal = Calendar()
        self.cal.setMinimumHeight(230)
        self.cal.selectionChanged.connect(self.render_selected_day)
        self.cal.currentPageChanged.connect(lambda y, m: self.refresh())
        cl.addWidget(self.cal)
        self.day_title = QLabel()
        self.day_title.setObjectName("dayTitle")
        cl.addWidget(self.day_title)
        self.day_list = EventList()
        cl.addWidget(self.day_list, 1)
        self.stack.addWidget(calpage)
        # 页 2：登录 / 配置提示
        gate = QWidget()
        gl = QVBoxLayout(gate)
        gl.addStretch(1)
        self.gate_label = QLabel()
        self.gate_label.setWordWrap(True)
        self.gate_label.setAlignment(Qt.AlignCenter)
        self.gate_label.setStyleSheet("color:#AEB7C6; font-size:13px; line-height:150%;")
        gl.addWidget(self.gate_label)
        self.gate_btn = QPushButton()
        self.gate_btn.setObjectName("primary")
        self.gate_btn.setCursor(Qt.PointingHandCursor)
        self.gate_btn.clicked.connect(self._gate_action)
        gl.addWidget(self.gate_btn, 0, Qt.AlignHCenter)
        self.gate_btn2 = QPushButton("打开配置文件夹")
        self.gate_btn2.setObjectName("ghost")
        self.gate_btn2.clicked.connect(self.open_folder)
        gl.addWidget(self.gate_btn2, 0, Qt.AlignHCenter)
        gl.addStretch(2)
        self.stack.addWidget(gate)
        bl.addWidget(self.stack, 1)
        root.addWidget(self.body, 1)

        # 底栏
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        self.status = QLabel("")
        self.status.setObjectName("statusLabel")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        foot.addWidget(self.status, 1)
        grip = QSizeGrip(self)
        grip.setFixedSize(14, 14)
        grip.setStyleSheet("background: transparent;")
        foot.addWidget(grip, 0, Qt.AlignBottom | Qt.AlignRight)
        root.addLayout(foot)

        # 菜单 / 托盘
        self.menu = self._build_menu()
        self.btn_menu.setMenu(self.menu)
        self.btn_menu.setPopupMode(QToolButton.InstantPopup)
        self.tray = QSystemTrayIcon(make_tray_icon(), self)
        self.tray.setToolTip(APP_NAME)
        self.tray.setContextMenu(self._build_menu())
        self.tray.activated.connect(lambda r: self.toggle_visible() if r == QSystemTrayIcon.Trigger else None)
        if QApplication.platformName() != "offscreen":
            self.tray.show()

        # 几何
        g = self.state.get("geometry")
        scr = QGuiApplication.primaryScreen().availableGeometry()
        if g and any(s.availableGeometry().intersects(QRect(*g)) for s in QGuiApplication.screens()):
            self.setGeometry(QRect(*g))
        else:
            self.resize(340, 540)
            self.move(scr.right() - 340 - 24, scr.top() + 80)

        self.set_view(self.state.get("view", 0), save=False)
        self.update_header()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(max(20, int(cfg.get("refresh_seconds", 60))) * 1000)
        self.tick = QTimer(self)  # 每分钟刷新“进行中”状态和跨天
        self.tick.timeout.connect(self._minute_tick)
        self.tick.start(60 * 1000)
        self.desk_watch = QTimer(self)
        self.desk_watch.timeout.connect(self._watch_desktop)
        self.desk_watch.start(10 * 1000)
        self._today = date.today()
        QTimer.singleShot(300, self.refresh)

    # ---- 小工具
    def _hbtn(self, text, tip, fn):
        b = QToolButton()
        b.setObjectName("hbtn")
        b.setText(text)
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        if fn:
            b.clicked.connect(fn)
        return b

    def _on_top(self):
        # 默认贴在桌面底层，不遮挡其他应用；菜单里可改成置顶
        return bool(self.state.get("on_top", False))

    def _apply_flags(self):
        flags = Qt.FramelessWindowHint | Qt.Tool
        if self._on_top():
            flags |= Qt.WindowStaysOnTopHint
        else:
            flags |= Qt.WindowStaysOnBottomHint
        self.setWindowFlags(flags)

    def _push_bottom(self):
        if sys.platform != "win32" or not self.isVisible() or QApplication.platformName() == "offscreen":
            return
        hwnd = int(self.winId())
        # 底层模式：把桌面（Progman）设为本窗口的所有者，这样 Win+D「显示桌面」时浮窗仍留在桌面上
        owner = 0 if self._on_top() else (_user32.FindWindowW("Progman", None) or 0)
        if (_user32.GetWindowLongPtrW(hwnd, GWLP_HWNDPARENT) or 0) != owner:
            _user32.SetWindowLongPtrW(hwnd, GWLP_HWNDPARENT, owner or None)
        self._desktop_owner = owner
        if not self._on_top():
            _user32.SetWindowPos(hwnd, HWND_BOTTOM, 0, 0, 0, 0,
                                 SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def _watch_desktop(self):
        # 资源管理器重启后桌面窗口会换新，浮窗会跟着消失：此时自动重启本程序
        owner = getattr(self, "_desktop_owner", 0)
        if sys.platform == "win32" and owner and not _user32.IsWindow(owner):
            log("desktop window changed (explorer restarted), restarting widget")
            from PySide6.QtCore import QProcess
            if INSTANCE_SERVER is not None:
                INSTANCE_SERVER.close()
            QProcess.startDetached(sys.executable, [str(Path(__file__).resolve()), *sys.argv[1:]], str(APP_DIR))
            QApplication.quit()

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self._push_bottom)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == e.Type.ActivationChange:
            QTimer.singleShot(0, self._push_bottom)

    def nativeEvent(self, event_type, message):
        # 任何时候 Windows 要调整本窗口层级（被点击、被激活），都强制放回最底层
        if sys.platform == "win32" and not self._on_top() and bytes(event_type) == b"windows_generic_MSG":
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_WINDOWPOSCHANGING and msg.lParam:
                    wp = WINDOWPOS.from_address(msg.lParam)
                    wp.hwndInsertAfter = HWND_BOTTOM
                    wp.flags &= ~SWP_NOZORDER
            except Exception:
                pass
        return super().nativeEvent(event_type, message)

    def _build_menu(self):
        m = QMenu()
        m.addAction("显示 / 隐藏浮窗", self.toggle_visible)
        m.addAction("立即同步", self.refresh)
        m.addAction("新建日程", self.add_event)
        m.addSeparator()
        a_top = QAction("窗口置顶", m, checkable=True)
        a_top.setChecked(self._on_top())
        a_top.toggled.connect(self.set_on_top)
        m.addAction(a_top)
        if DEMO:
            m.aboutToShow.connect(lambda: a_top.setChecked(self._on_top()))
            m.addAction("退出演示", QApplication.quit)
            return m
        a_auto = QAction("开机自启", m, checkable=True)
        a_auto.setChecked(autostart_enabled())
        a_auto.toggled.connect(self.set_autostart)
        m.addAction(a_auto)
        m.aboutToShow.connect(lambda: (a_top.setChecked(self._on_top()),
                                       a_auto.setChecked(autostart_enabled())))
        m.addSeparator()
        m.addAction("重新登录飞书", self.relogin)
        m.addAction("打开配置文件夹", self.open_folder)
        m.addSeparator()
        m.addAction("退出", QApplication.quit)
        return m

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        op = float(self.cfg.get("opacity", 0.92))
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 14, 14)
        p.fillPath(path, QColor(18, 22, 30, int(255 * max(0.3, min(1.0, op)))))
        p.setPen(QPen(QColor(255, 255, 255, 28), 1))
        p.drawPath(path)

    def save_geometry(self):
        if self.collapsed:
            return
        g = self.geometry()
        self.state["geometry"] = [g.x(), g.y(), g.width(), g.height()]
        self.save_state()

    def save_state(self):
        if DEMO:
            return
        try:
            save_json(STATE_PATH, self.state)
        except Exception as e:
            log(f"save state failed: {e}")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if not hasattr(self, "_geo_timer"):
            self._geo_timer = QTimer(self, singleShot=True, interval=600)
            self._geo_timer.timeout.connect(self.save_geometry)
        self._geo_timer.start()

    def set_status(self, text, err=False):
        self.status.setText(text)
        self.status.setProperty("err", "true" if err else "false")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    # ---- 视图
    def set_view(self, idx, save=True):
        self.view = idx
        (self.seg_today if idx == 0 else self.seg_cal).setChecked(True)
        if self._gate_needed():
            self.show_gate()
        else:
            self.stack.setCurrentIndex(idx)
        if save:
            self.state["view"] = idx
            self.save_state()

    def _gate_needed(self):
        return not self.fs.configured or not self.fs.logged_in

    def show_gate(self):
        self.stack.setCurrentIndex(2)
        if not self.fs.configured:
            self.gate_label.setText("第一次使用：请在 config.json 里填写飞书应用的\napp_id 和 app_secret，保存后点下面按钮。\n\n（步骤见同目录 README.md）")
            self.gate_btn.setText("我已填写，重新加载")
            self.gate_btn2.show()
        else:
            self.gate_label.setText("登录飞书后即可同步你的日程。\n点击后会打开浏览器，在飞书授权页点「授权」。")
            self.gate_btn.setText("正在等待浏览器授权…" if self.busy_login else "登录飞书")
            self.gate_btn.setEnabled(not self.busy_login)
            self.gate_btn2.hide()

    def _gate_action(self):
        if not self.fs.configured:
            self.cfg.clear()
            self.cfg.update(load_config())
            if self.fs.configured:
                self.set_status("配置已加载")
                self.show_gate()
            else:
                self.set_status("config.json 里的 app_id 应以 cli_ 开头，且 app_secret 不能为空", True)
            return
        self.login()

    def login(self):
        if self.busy_login:
            return
        self.busy_login = True
        self.show_gate()
        self.set_status("已打开浏览器，请在飞书授权页确认…")
        run_async(self.fs.login_flow, self._login_done)

    def _login_done(self, res, err):
        self.busy_login = False
        if err:
            self.set_status(f"登录失败：{err}", True)
            self.show_gate()
            return
        self.set_status("登录成功，正在同步…")
        self.stack.setCurrentIndex(self.view)
        self.refresh()

    def relogin(self):
        if self._gate_needed():
            self.show_gate()
            return
        self.seq += 1
        self.fs.logout()
        self.today_events, self.month_events = [], []
        self.show()
        self.show_gate()
        self.login()

    # ---- 同步
    def refresh(self):
        if self._gate_needed():
            self.show_gate()
            return
        self.seq += 1
        seq = self.seq
        qd = self.cal.selectedDate() if self.view == 1 else QDate.currentDate()
        y, m = self.cal.yearShown(), self.cal.monthShown()
        self.btn_refresh.setText("…")

        def fetch():
            t0 = datetime.combine(date.today(), dtime(0))
            # instance_view 会把「昨天结束」的全天日程也返回（它贴着查询窗口左边界），
            # 必须按日期再过滤一次，否则昨天的事会漏到今天。
            today = events_on(self.fs.instances(t0, t0 + timedelta(days=1)), t0.date())
            m0 = datetime(y, m, 1)
            m1 = datetime(y + (m == 12), m % 12 + 1, 1)
            month = self.fs.instances(m0 - timedelta(days=1), m1 + timedelta(days=1))
            return today, month, (y, m)

        run_async(fetch, lambda res, err: self._fetched(seq, res, err))

    def _fetched(self, seq, res, err):
        if seq != self.seq:
            return
        self.btn_refresh.setText("⟳")
        if isinstance(err, NeedLogin):
            self.set_status(str(err), True)
            self.fs.logout()
            self.show_gate()
            return
        if err:
            msg = "网络不可用，稍后自动重试" if isinstance(err, requests.RequestException) else str(err)
            self.set_status(f"同步失败：{msg}", True)
            return
        self.today_events, self.month_events, self.month_key = res
        self.last_sync = datetime.now()
        self._prune_done()
        if self.stack.currentIndex() == 2:
            self.stack.setCurrentIndex(self.view)
        self.render_all()
        self.set_status("演示模式 · 退出后清空，不连接飞书" if DEMO else f"已与飞书同步 · {self.last_sync:%H:%M:%S}")

    def _prune_done(self):
        # 只保留近 60 天的本地完成记录
        cutoff = (datetime.now() - timedelta(days=60)).timestamp()
        for name in ("done", "undone"):
            done = self.state.get(name, {})
            for k in [k for k, v in done.items() if isinstance(v, (int, float)) and v < cutoff]:
                done.pop(k, None)

    def is_done(self, ev):
        return ev["id"] in self.state["done"] or (
            ev["summary"].startswith("✅") and ev["id"] not in self.state.get("undone", {}))

    # ---- 渲染
    def render_all(self):
        self.update_header()
        self.today_list.set_rows(self._rows(self.today_events, "今天没有日程，享受专注时间 ☕"))
        marks = {}
        y, m = self.month_key or (0, 0)
        for ev in self.month_events:
            first, last = event_days(ev)
            d = first
            while d <= last:
                if d.month == m:
                    cnt, alldone = marks.get(d, (0, True))
                    marks[d] = (cnt + 1, alldone and self.is_done(ev))
                d += timedelta(days=1)
        self.cal.marks = marks
        self.cal.updateCells()
        self.render_selected_day()

    def render_selected_day(self):
        d = self.cal.selectedDate().toPython()
        evs = events_on(self.month_events, d) if self.month_key == (d.year, d.month) else []
        if d == date.today():
            evs = self.today_events
        n_done = sum(self.is_done(e) for e in evs)
        self.day_title.setText(f"{fmt_day(d)}　{len(evs)} 个日程" + (f"，已完成 {n_done}" if n_done else ""))
        self.day_list.set_rows(self._rows(evs, "这天没有日程"))

    def _rows(self, evs, empty_text):
        if not evs:
            lb = QLabel(empty_text)
            lb.setObjectName("emptyLabel")
            lb.setAlignment(Qt.AlignCenter)
            return [lb]
        return [EventRow(ev, self.is_done(ev), self.toggle_done, self.delete_event) for ev in evs]

    def update_header(self):
        today = date.today()
        self.date_label.setText(fmt_day(today))
        total = len(self.today_events)
        done = sum(self.is_done(e) for e in self.today_events)
        if total:
            self.sub_label.setText(f"今日 {total} 个日程 · 已完成 {done}")
        else:
            self.sub_label.setText("今日暂无日程")
        self.tray.setToolTip(f"{APP_NAME}\n{fmt_day(today)}  已完成 {done}/{total}") if hasattr(self, "tray") else None

    def _minute_tick(self):
        if date.today() != self._today:
            self._today = date.today()
            self.cal.setSelectedDate(QDate.currentDate())
            self.refresh()
        else:
            self.render_all()

    # ---- 操作
    def toggle_done(self, ev):
        was = self.is_done(ev)
        if was:
            self.state["done"].pop(ev["id"], None)
        else:
            self.state["done"][ev["id"]] = time.time()
        local_undo = self.state.setdefault("undone", {})
        if was and not self.cfg.get("sync_done_to_feishu", False) and ev["summary"].startswith("✅"):
            local_undo[ev["id"]] = time.time()
        else:
            local_undo.pop(ev["id"], None)
        self.save_state()
        # 本地立即生效
        new_summary = clean_title(ev["summary"]) if was else DONE_PREFIX + clean_title(ev["summary"])
        old_summary = ev["summary"]
        ev["summary"] = new_summary if self.cfg.get("sync_done_to_feishu", False) else old_summary
        self.render_all()
        if not self.cfg.get("sync_done_to_feishu", False):
            self.set_status(("演示模式 · " if DEMO else "已在本地记录") + ("取消完成" if was else "完成"))
            return
        self.set_status("正在同步到飞书…")

        def done_cb(res, err):
            if err:
                ev["summary"] = old_summary
                if not was:
                    self.set_status("已在本地记录完成（同步到飞书失败：可能不是你创建的日程）", True)
                else:
                    self.set_status(f"取消完成同步失败：{err}", True)
                self.render_all()
            else:
                self.set_status("已同步到飞书 ✓")
                self.refresh()
        run_async(self.fs.set_summary, done_cb, ev["id"], new_summary)

    def add_event(self):
        if self._gate_needed():
            self.show()
            self.show_gate()
            return
        d = self.cal.selectedDate().toPython() if self.view == 1 else date.today()
        dlg = AddDialog(self, d)
        if dlg.exec() != QDialog.Accepted:
            return
        v = dlg.values()
        self.set_status("正在添加示例…" if DEMO else "正在添加到飞书…")

        def cb(res, err):
            if err:
                self.set_status(f"添加失败：{err}", True)
            else:
                self.set_status(f"已添加：{v['summary']}")
                self.refresh()
        run_async(self.fs.create, cb, v["summary"], v["description"], v["start"], v["end"], v["all_day"])

    def delete_event(self, ev):
        box = QMessageBox(QMessageBox.Question, "删除日程",
                          f"确定从{'演示列表' if DEMO else '飞书'}删除「{clean_title(ev['summary'])}」吗？",
                          QMessageBox.Yes | QMessageBox.No, self)
        box.setTextFormat(Qt.PlainText)
        box.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        if box.exec() != QMessageBox.Yes:
            return

        def cb(res, err):
            if err:
                self.set_status(f"删除失败：{err}", True)
            else:
                self.state["done"].pop(ev["id"], None)
                self.save_state()
                self.set_status("已删除")
                self.refresh()
        run_async(self.fs.delete, cb, ev["id"])

    def toggle_collapse(self):
        if not self.collapsed:
            self._expanded_h = self.height()
            self.body.hide()
            self.collapsed = True
            self.btn_collapse.setText("▾")
            self.setMinimumHeight(0)
            self.adjustSize()
            self.resize(self.width(), self.sizeHint().height())
        else:
            self.body.show()
            self.collapsed = False
            self.btn_collapse.setText("–")
            self.setMinimumHeight(150)
            self.resize(self.width(), getattr(self, "_expanded_h", 540))
        self.state["collapsed"] = self.collapsed
        self.save_state()

    def toggle_visible(self):
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()

    def set_on_top(self, on):
        if self._on_top() == bool(on):
            return
        self.state["on_top"] = bool(on)
        self.save_state()
        vis = self.isVisible()
        self._apply_flags()
        if vis:
            self.show()
        self._push_bottom()

    def set_autostart(self, on):
        try:
            if autostart_enabled() != bool(on):
                set_autostart(on)
            self.set_status("已开启开机自启" if on else "已关闭开机自启")
        except Exception as e:
            self.set_status(f"设置开机自启失败：{e}", True)

    def open_folder(self):
        import os
        os.startfile(str(APP_DIR))


def make_tray_icon():
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#3370FF"))
    p.drawRoundedRect(0, 0, 64, 64, 14, 14)
    p.setPen(QPen(QColor("white"), 5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(12, 14, 40, 39, 6, 6)
    p.drawLine(13, 26, 51, 26)
    for x in (22, 42):
        p.drawLine(x, 10, x, 18)
    p.drawLine(24, 39, 30, 45)
    p.drawLine(30, 45, 40, 34)
    p.end()
    return QIcon(pm)


def main():
    global BRIDGE
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(APP_NAME)

    # 单实例：已在运行则唤出旧窗口
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_KEY)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(300)
        return 0
    QLocalServer.removeServer(INSTANCE_KEY)
    global INSTANCE_SERVER
    server = INSTANCE_SERVER = QLocalServer()
    server.listen(INSTANCE_KEY)

    BRIDGE = Bridge()
    cfg = dict(DEFAULT_CONFIG) if DEMO else load_config()
    w = Widget(cfg)
    app.setWindowIcon(make_tray_icon())

    def on_conn():
        c = server.nextPendingConnection()
        if c:
            c.readyRead.connect(lambda: (c.readAll(), w.show(), w.raise_(), w.activateWindow()))
    server.newConnection.connect(on_conn)

    # 开机启动只在用户从菜单主动勾选时启用。
    w.show()
    if w.state.get("collapsed"):
        QTimer.singleShot(50, w.toggle_collapse)
    return app.exec()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        log(traceback.format_exc())
        raise
