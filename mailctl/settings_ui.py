# -*- coding: utf-8 -*-
"""设置窗口：AI 接口 / Gmail / Google 日历 三段配置 + 连通性检测。"""

import os
import shutil
import threading
import time
from . import config as appcfg

def _check_ai():
    """用当前已保存的 AI 配置做一次最小请求。返回 (ok, message)。"""
    from . import ai_client
    cfg = ai_client.load_config()
    if not cfg.get("base_url") or not cfg.get("api_key"):
        return False, "还没填 Base URL / API Key"
    t0 = time.time()
    try:
        ai_client.chat("你是连通性测试助手", '请回复 {"ok": true}', max_tokens=16, timeout=40)
    except Exception as exc:
        return False, str(exc)[:300]
    ms = int((time.time() - t0) * 1000)
    return True, "连通 · 模型 %s · %d ms" % (cfg.get("model") or "", ms)


def _check_gmail():
    """用当前已保存的 Gmail 配置登录 IMAP（只读）。返回 (ok, message)。"""
    import imaplib
    g = appcfg.load_config().get("gmail") or {}
    addr = (g.get("address") or "").strip()
    pw = (g.get("app_password") or "").replace(" ", "")
    if not addr or not pw:
        return False, "还没填邮箱地址 / 应用专用密码"
    try:
        M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=30)
    except Exception as exc:
        return False, "连不上 imap.gmail.com：%s" % exc
    try:
        M.login(addr, pw)
    except imaplib.IMAP4.error:
        return False, "登录被拒：要填 16 位「应用专用密码」（不是 Google 账号密码），且已开两步验证与 IMAP"
    try:
        typ, _ = M.select("INBOX", readonly=True)
        if typ != "OK":
            return False, "打不开 INBOX"
        return True, "登录成功（只读 IMAP）"
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            M.shutdown()
        except Exception:
            pass


def _check_google(do_setup=False):
    """检查 Google 授权 / 日历绑定；返回 (ok, message)。"""
    from . import calsync
    if not os.path.exists(appcfg.client_secret_path()):
        return False, "还没有 client_secret.json（点「选择 client_secret.json…」）"
    if not os.path.exists(appcfg.token_path()):
        return False, "还没授权（点「去 Google 授权」）"
    if do_setup:
        gcal = appcfg.load_gcal_config()
        cals = gcal.get("calendars") or {}
        if not all(cals.get(k) for k in ("main", "pending", "bus")):
            r = calsync.setup_calendars()
            if not r.get("ok"):
                return False, "创建日历失败：%s" % (r.get("error") or r.get("raw") or r)
    try:
        res = calsync.verify_check()
    except Exception as exc:
        return False, str(exc)
    if res.get("ok"):
        resolved = res.get("resolved") or {}
        if resolved:
            return True, "已授权并连通：" + " / ".join("%s=%s" % (k, v) for k, v in resolved.items())
        return True, "已授权（三个日历已绑定）"
    return False, res.get("error") or res.get("raw") or "检测失败"
