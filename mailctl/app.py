# -*- coding: utf-8 -*-
"""主入口：MailSchedule 桌面程序。

单窗口设计：主页是日程日报 HTML（与现有 daily-report 页面同一份模板），
右上角注入「⚙ 设置」按钮 → 同一个窗口切到内置设置页面（settings_page.py）；
设置页的测试/授权通过 pywebview.api 回调到 Python 后端。

    MailSchedule.exe              打开日程日报窗口（未配置时先显示设置页）
    MailSchedule.exe --watch      后台监听（IMAP IDLE + AI 流水线，无窗口）
    MailSchedule.exe --report ... 命令行重建日报（同 report.main 参数）
"""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config as appcfg


# ---------------------------------------------------------------- 子进程 / 启停
def _dbg(msg):
    if not os.environ.get("MAILSCHEDULE_DEBUG"):
        return
    try:
        with open(os.path.join(appcfg.data_dir(), "debug.log"), "a", encoding="utf-8") as f:
            f.write("%.3f %s\n" % (time.time(), msg))
    except Exception:
        pass


def _child_cmd(*args):
    if appcfg.is_frozen():
        return [sys.executable, *args]
    return [sys.executable, "-m", "mailctl", *args]


def _spawn_detached(args, cwd=None):
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(_child_cmd(*args), cwd=cwd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=flags, close_fds=True)


def _watcher_running():
    import socket
    try:
        with socket.create_connection(("127.0.0.1", 47650), timeout=1):
            return True
    except Exception:
        return False


def start_watcher():
    """启动后台监听（已运行则不重复启动）。返回 (ok, msg)。"""
    if _watcher_running():
        return True, "后台监听已经在运行。"
    _spawn_detached(["--watch"])
    return True, "后台监听已启动：新邮件到达后会自动 AI 处理、写库、推日历并重建日报。"


def set_autostart(enabled):
    """写/删 Windows 启动目录里的 vbs，登录后自动启动 --watch。"""
    if os.name != "nt":
        return False
    startup = os.path.join(os.environ.get("APPDATA", ""),
                           r"Microsoft\Windows\Start Menu\Programs\Startup")
    vbs = os.path.join(startup, "MailSchedule-watch.vbs")
    try:
        if enabled:
            os.makedirs(startup, exist_ok=True)
            if appcfg.is_frozen():
                line = 'ws.Run """%s"" --watch", 0, False' % sys.executable
            else:
                pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
                py = pyw if os.path.exists(pyw) else sys.executable
                line = 'ws.Run """%s"" -m mailctl --watch", 0, False' % py
            text = 'Set ws = CreateObject("WScript.Shell")\r\n' + line + '\r\n'
            with open(vbs, "w", encoding="mbcs", errors="replace") as f:
                f.write(text)
        elif os.path.exists(vbs):
            os.remove(vbs)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- 页面注入
INJECT = r"""
(function () {
  if (window.__mailScheduleApp) return;
  window.__mailScheduleApp = true;
  var LANG_KEY = 'mailScheduleLang';
  var lang = 'zh';
  try { lang = localStorage.getItem(LANG_KEY) || 'zh'; } catch (e) {}

  var DICT = {
    '⚙ 设置': '⚙ Settings',
    '日程日报': 'Daily Report',
    '每日日程日报 · 累积汇总': 'Daily Schedule Report · Cumulative',
    '活动': 'Events', '秋招·求职': 'Jobs · Grad', '秋招 / 岗位': 'Jobs · Grad',
    '项目·比赛': 'Programs · Contests', '讲座·培训': 'Talks · Training',
    '学业·课程': 'Courses', '证照·考试': 'Certs · Exams',
    '福利·资源': 'Perks', '其他': 'Other',
    '全部状态': 'All status', '待关注': 'Active', '已结束': 'Ended', '最新': 'Latest',
    '最近一期提醒': 'Latest reminders', '本月 AI 费用': 'Monthly AI cost',
    '活动时间': 'When', '地点': 'Location', '开始报名': 'Registration opens',
    '报名截止': 'Deadline', '完成截止': 'Deadline', '订阅期': 'Period', '形式': 'Format',
    '测评': 'Assessment', '入口': 'Link', '备注': 'Note', '状态': 'Status',
    '已报名': 'Applied', '可报名': 'Open', '限时完成': 'Due', '已预约': 'Booked',
    '已确认': 'Confirmed', '了解': 'Info', '待领取': 'To claim',
    '当日日历': 'Calendar details', '已写入日历': 'Added to calendar',
    '按规则没进日历': 'Skipped by rules', '生成 .ics': 'Generated .ics',
    '没有符合筛选条件的记录。': 'No matching items.',
    '还没有任何日程日报。点右上角「⚙ 设置」完成配置。': 'No report yet. Click "⚙ Settings" at the top right to configure.',
    '主题：跟随系统': 'Theme: System', '主题：浅色': 'Theme: Light', '主题：深色': 'Theme: Dark',
    '查看': 'View', '阅读原文': 'Original', '展开': 'Expand', '收起': 'Collapse'
  };
  var RE = [
    [/^显示 (\d+) \/ (\d+)$/, 'Showing $1 / $2'],
    [/^滚动查看全部记录：/, 'Scroll to see all records: '],
    [/。可按分类与状态筛选，支持关键词搜索；新的一天会追加到最上方。/,
     '. Filter by category & status, search by keyword; new days are added on top.'],
    [/^还没有任何记录。$/, 'No records yet.'],
    [/^本月 (\d+) 次调用 · \$([\d.]+)$/, 'Calls this month: $1 · \$$2']
  ];
  var ATTR_DICT = {
    '搜索活动 / 公司 / 地点…': 'Search events / companies / places…',
    '切换明暗模式': 'Toggle theme',
    '回到最新的一天': 'Back to latest day'
  };
  var SKIP_TAGS = {SCRIPT:1, STYLE:1, NOSCRIPT:1, TEXTAREA:1};

  function tr(text) {
    var t = text.trim();
    if (!t) return null;
    if (DICT[t]) {
      var out = text.replace(t, DICT[t]);
      return out;
    }
    for (var i = 0; i < RE.length; i++) {
      if (RE[i][0].test(t)) {
        var n = t.replace(RE[i][0], RE[i][1]);
        return text.replace(t, n);
      }
    }
    return null;
  }

  function translateTree(root) {
    if (lang !== 'en') return;
    try {
      var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
      var n, nodes = [];
      while ((n = walker.nextNode())) nodes.push(n);
      nodes.forEach(function (node) {
        var p = node.parentNode;
        if (!p || SKIP_TAGS[p.nodeName]) return;
        if (p.closest && p.closest('#msBar')) return;
        var rep = tr(node.nodeValue);
        if (rep !== null) node.nodeValue = rep;
      });
      var els = root.querySelectorAll ? root.querySelectorAll('[placeholder],[title],[aria-label]') : [];
      els.forEach(function (el) {
        ['placeholder', 'title', 'aria-label'].forEach(function (a) {
          var v = el.getAttribute(a);
          if (v && ATTR_DICT[v]) el.setAttribute(a, ATTR_DICT[v]);
        });
      });
    } catch (e) {}
  }

  function isSettingsPage() { return /settings\.html$/i.test(location.pathname); }

  function tellPage() {
    if (isSettingsPage()) return;           // 设置页自己会告诉后端
    try { if (window.pywebview && window.pywebview.api) window.pywebview.api.set_page('report'); } catch (e) {}
  }
  window.addEventListener('pywebviewready', tellPage);
  setTimeout(tellPage, 700);

  if (isSettingsPage()) return;   // 只在日程日报页加按钮（文件名可能是 report.html / 日程日报.html 等）

  function addBar() {
    if (!document.body || document.getElementById('msBar')) return;
    var bar = document.createElement('div');
    bar.id = 'msBar';
    bar.style.cssText = 'position:fixed;top:10px;right:14px;z-index:99999;display:flex;gap:8px;align-items:center;';
    function pill(text, href, title) {
      var a = document.createElement(href ? 'a' : 'button');
      a.textContent = text;
      if (href) a.href = href;
      a.title = title || text;
      a.style.cssText = 'padding:6px 14px;border-radius:999px;border:1px solid var(--line,#E2E8F0);' +
        'background:var(--card,#ffffff);color:var(--ink,#0F172A);text-decoration:none;' +
        'font:600 13px "Microsoft YaHei UI",sans-serif;cursor:pointer;box-shadow:0 1px 3px rgba(15,23,42,.12);line-height:1.4;';
      a.onmouseover = function () { a.style.borderColor = 'var(--accent,#4F46E5)'; };
      a.onmouseout = function () { a.style.borderColor = 'var(--line,#E2E8F0)'; };
      return a;
    }
    var langBtn = pill(lang === 'en' ? '中' : 'EN', null, '语言 / Language');
    langBtn.id = 'msLangBtn';
    langBtn.onclick = function () {
      var next = (lang === 'en') ? 'zh' : 'en';
      try { localStorage.setItem(LANG_KEY, next); } catch (e) {}
      try { if (window.pywebview && window.pywebview.api && window.pywebview.api.set_language) window.pywebview.api.set_language(next); } catch (e) {}
      if (next === 'zh') { location.reload(); return; }
      lang = next;
      langBtn.textContent = '中';
      translateTree(document.body);
    };
    var gear = pill(lang === 'en' ? '⚙ Settings' : '⚙ 设置', 'settings.html', '');
    gear.id = 'msSettingsBtn';
    bar.appendChild(langBtn);
    bar.appendChild(gear);
    document.body.appendChild(bar);
  }

  function init() {
    addBar();
    translateTree(document.body);
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else { init(); }
})();
"""


# ---------------------------------------------------------------- 后端 API
class Api:
    def __init__(self):
        # 注意：属性必须以下划线开头——pywebview 会把公开属性当嵌套 API 递归暴露，
        # 之前公开的 self.window 指向 Window.native 引发死循环（巨卡+内存暴涨）。
        self._window = None
        self._page = "report"
        self._google_state = None
        self._google_busy = False

    # ---- 页面状态（页面用 <a href> 互相跳转，这里只记录当前页给刷新循环用）
    def set_page(self, name):
        _dbg("set_page %s" % name)
        self._page = name if name in ("report", "settings") else "report"
        return "ok"

    def set_language(self, lang):
        cfg = appcfg.load_config()
        cfg.setdefault("ui", {})["lang"] = "en" if str(lang).lower().startswith("en") else "zh"
        appcfg.save_config(cfg)
        return "ok"

    # ---- 设置读写 / 检测
    def _apply_form(self, data):
        data = data or {}
        cfg = appcfg.load_config()
        ai = cfg.setdefault("ai", {})
        if "base_url" in data:
            ai["base_url"] = (data.get("base_url") or "").strip().rstrip("/")
        if "model" in data:
            ai["model"] = (data.get("model") or "").strip()
        if "api_key" in data:
            ai["api_key"] = (data.get("api_key") or "").strip()
        gm = cfg.setdefault("gmail", {})
        if "address" in data:
            gm["address"] = (data.get("address") or "").strip()
        if "app_password" in data:
            gm["app_password"] = (data.get("app_password") or "").replace(" ", "").strip()
        gm["no_filter"] = True
        if "autostart" in data:
            cfg["autostart"] = bool(data.get("autostart"))
        appcfg.save_config(cfg)
        return cfg

    def save_settings(self, data):
        self._apply_form(data)
        return {"ok": True}

    def test_ai(self, data):
        self._apply_form(data)
        from .settings_ui import _check_ai
        try:
            ok, msg = _check_ai()
        except Exception as exc:
            ok, msg = False, str(exc)
        return {"ok": bool(ok), "msg": msg}

    def test_gmail(self, data):
        self._apply_form(data)
        from .settings_ui import _check_gmail
        try:
            ok, msg = _check_gmail()
        except Exception as exc:
            ok, msg = False, str(exc)
        return {"ok": bool(ok), "msg": msg}

    def pick_client_secret(self):
        try:
            import webview
            try:
                res = self._window.create_file_dialog(
                    webview.OPEN_DIALOG, allow_multiple=False,
                    file_types=("JSON (*.json)", "All files (*.*)"))
            except Exception:
                res = self._window.create_file_dialog(
                    getattr(webview, "FileDialog", webview).OPEN, allow_multiple=False)
        except Exception as exc:
            return {"ok": False, "msg": "打开文件框失败：%s" % exc}
        if not res:
            return {"ok": False, "msg": "没有选择文件"}
        src = res[0] if isinstance(res, (list, tuple)) else str(res)
        try:
            import shutil
            os.makedirs(appcfg.credentials_dir(), exist_ok=True)
            shutil.copyfile(src, appcfg.client_secret_path())
        except Exception as exc:
            return {"ok": False, "msg": "保存失败：%s" % exc}
        return {"ok": True, "msg": "已保存 client_secret.json，下一步点「去 Google 授权」。"}

    def google_start_auth(self):
        if self._google_busy:
            return {"started": True}
        self._google_busy = True
        self._google_state = {"done": False, "ok": False, "msg": "正在等待浏览器授权…"}

        def worker():
            from . import calsync
            from .settings_ui import _check_google
            try:
                r = calsync.auth_flow(no_browser=False)
            except Exception as exc:
                r = {"ok": False, "error": str(exc)}
            if not r.get("ok"):
                err = r.get("error") or r.get("raw") or "授权失败"
                self._google_state = {"done": True, "ok": False, "msg": str(err)[:400]}
            else:
                try:
                    ok, msg = _check_google(do_setup=True)
                except Exception as exc:
                    ok, msg = False, str(exc)
                self._google_state = {"done": True, "ok": bool(ok), "msg": msg}
            self._google_busy = False

        threading.Thread(target=worker, daemon=True).start()
        return {"started": True}

    def google_poll(self):
        return self._google_state or {"done": False}

    def google_check(self):
        from .settings_ui import _check_google
        try:
            ok, msg = _check_google(do_setup=False)
        except Exception as exc:
            ok, msg = False, str(exc)
        return {"ok": bool(ok), "msg": msg}

    def start_watcher(self):
        cfg = appcfg.load_config()
        appcfg.save_config(cfg)
        try:
            ok, msg = start_watcher()
        except Exception as exc:
            ok, msg = False, str(exc)
        return {"ok": bool(ok), "msg": msg}

    def set_autostart(self, flag):
        ok = set_autostart(bool(flag))
        cfg = appcfg.load_config()
        cfg["autostart"] = bool(flag)
        appcfg.save_config(cfg)
        return {"ok": bool(ok)}

    def open_url(self, url):
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
        return "ok"

    def get_state(self):
        _dbg("get_state called")
        cfg = appcfg.load_config()
        st = appcfg.config_status(cfg)
        fee = ""
        try:
            import sqlite3
            conn = sqlite3.connect(appcfg.db_path(), timeout=3)
            try:
                row = conn.execute(
                    "SELECT COUNT(*), COALESCE(SUM(cost_usd),0) FROM ai_usage WHERE ts LIKE ?",
                    (time.strftime("%Y-%m") + "%",)).fetchone()
                if row and row[0]:
                    fee = "本月 AI 调用 %d 次 · ≈¥%.2f" % (row[0], row[1] * 7.2)
            finally:
                conn.close()
        except Exception:
            pass
        return {
            "ai": {"base_url": cfg["ai"].get("base_url", ""),
                   "model": cfg["ai"].get("model", ""),
                   "api_key": cfg["ai"].get("api_key", "")},
            "gmail": {"address": cfg["gmail"].get("address", ""),
                      "app_password": cfg["gmail"].get("app_password", "")},
            "autostart": bool(cfg.get("autostart")),
            "status": {"ai": st["ai"], "gmail": st["gmail"], "google": st["google"],
                       "all": st["all"]},
            "watcher_running": _watcher_running(),
            "lang": (cfg.get("ui") or {}).get("lang") or "zh",
            "ai_fee": fee,
            "data_dir": appcfg.data_dir(),
        }


# ---------------------------------------------------------------- 刷新循环
def _db_signature():
    import sqlite3
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % appcfg.db_path().replace("\\", "/"),
                               uri=True, timeout=5)
        try:
            row = conn.execute(
                "SELECT (SELECT COUNT(*) FROM items), COALESCE((SELECT MAX(rid) FROM items),0),"
                " (SELECT COUNT(*) FROM days), COALESCE((SELECT MAX(generated_at) FROM days),''),"
                " (SELECT COUNT(*) FROM calendar_events),"
                " COALESCE((SELECT MAX(added) FROM calendar_events),''),"
                " (SELECT COUNT(*) FROM translations)").fetchone()
            return tuple(row)
        finally:
            conn.close()
    except Exception:
        return None


def _watch_loop(window, stop, html_file, api):
    last = None
    try:
        last = os.path.getmtime(html_file)
    except Exception:
        pass
    last_sig = _db_signature()
    last_rebuild = 0.0
    while not stop.is_set():
        time.sleep(4)
        try:
            m = os.path.getmtime(html_file)
        except Exception:
            m = None
        if m is not None:
            if last is None:
                last = m
            elif abs(m - last) > 0.001:
                last = m
                _dbg("watch: html mtime changed, page=%s" % api._page)
                if api._page == "report":
                    try:
                        window.evaluate_js("location.reload()")
                    except Exception:
                        pass
        sig = _db_signature()
        if sig is None:
            continue
        if last_sig is None:
            last_sig = sig
            continue
        if sig != last_sig:
            if time.time() - last_rebuild < 10:
                last_sig = sig
                continue
            last_rebuild = time.time()
            try:
                from . import report
                report.main(["--rebuild", "--no-open"])
            except Exception:
                pass
            last_sig = _db_signature()
            try:
                last = os.path.getmtime(html_file)
            except Exception:
                pass
            _dbg("watch: db sig changed -> rebuild, page=%s" % api._page)
            if api._page == "report":
                try:
                    window.evaluate_js("location.reload()")
                except Exception:
                    pass


def _apply_win11_dwm(title):
    try:
        import ctypes
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            return
        corner = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
    except Exception:
        pass


def _ensure_settings_html():
    try:
        from .settings_page import PAGE
        sp = os.path.join(appcfg.ensure_data_dir(), "settings.html")
        # 「返回」链接要指向实际日报文件名（默认 report.html，也可能沿用 日程日报.html）
        page = PAGE.replace('href="report.html"', 'href="%s"' % appcfg.report_name())
        with open(sp, "w", encoding="utf-8") as f:
            f.write(page)
        return sp
    except Exception:
        return ""


def _ensure_report_html():
    hp = appcfg.html_path()
    if os.path.exists(hp):
        return hp
    try:
        from . import report
        report.main(["--rebuild", "--no-open"])
    except Exception:
        pass
    if not os.path.exists(hp):
        # 兜底占位页，避免 WebView 显示 ERR_FILE_NOT_FOUND
        with open(hp, "w", encoding="utf-8") as f:
            f.write('<!doctype html><meta charset="utf-8"><title>日程日报</title>'
                    '<body style="font:15px/1.8 \'Microsoft YaHei UI\',sans-serif;padding:40px;'
                    'background:#f3f6f7;color:#1b2428">还没有日程日报。点右上角「⚙ 设置」完成配置。</body>')
    return hp


def run_gui():
    _dbg("run_gui start pid=%s" % os.getpid())
    appcfg.ensure_data_dir()
    cfg = appcfg.load_config()
    html_file = _ensure_report_html()
    settings_file = _ensure_settings_html()
    st = appcfg.config_status(cfg)
    if st["all"] and not _watcher_running():
        _spawn_detached(["--watch"])

    import webview

    api = Api()
    title = ((cfg.get("report") or {}).get("title") or "日程日报")
    # 永远先展示日程日报；右上角齿轮（<a href="settings.html">）进设置页
    start_file = html_file
    api._page = "report"
    url = Path(start_file).resolve().as_uri()
    window = webview.create_window(title, url=url, width=1260, height=900,
                                   min_size=(960, 620), js_api=api, confirm_close=False,
                                   text_select=True)

    def on_loaded():
        _dbg("on_loaded pid=%s page=%s" % (os.getpid(), api._page))
        _apply_win11_dwm(title)
        try:
            window.evaluate_js(INJECT)
        except Exception:
            pass

    api._window = window
    window.events.loaded += on_loaded

    stop = threading.Event()
    threading.Thread(target=_watch_loop, args=(window, stop, html_file, api), daemon=True).start()
    webview.start(debug=False)
    stop.set()


# ---------------------------------------------------------------- 入口
def main(argv=None):
    # 窗口模式下 stdout/stderr 可能是 None，避免 print 崩溃
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    args = list(argv if argv is not None else sys.argv[1:])
    if "--watch" in args:
        from . import watcher
        return watcher.main()
    if "--report" in args:
        from . import report
        rest = [a for a in args if a != "--report"]
        return report.main(rest)
    if "--version" in args:
        return 0
    run_gui()
    return 0


if __name__ == "__main__":
    sys.exit(main())
