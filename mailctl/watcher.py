#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mail_watch.py —— 后台常驻邮件监听（Gmail IMAP IDLE 实时推送）+ AI 流水线调度。

新邮件到 Gmail 后几秒内自动取回（不做发件域名过滤，全部入 emails 表，
summary_kind='pending'），随后 40 秒防抖合并线程调用
`桌面\\日程管理\\mail_ai_pipeline.py`：DeepSeek API 分析 → 写 emails/items/
translations/days → calsync 推 Google 日历 → build_report 重建日报。

由 pythonw 无窗口运行；单实例（本机端口锁）；断线自动重连。
启动：Startup 目录里的 mail-watch.vbs，或手动
    pythonw mail_watch.py
日志：同目录 mail_watch.log（AI 处理日志在 日程管理\\mail_ai.log）
"""

import datetime
import email as email_mod
import imaplib
import importlib.util
import os
import re
import socket
import sqlite3
import sys
import threading
import time

from . import config as appcfg

_wc = appcfg.load_config().get("watch") or {}
DB_PATH = appcfg.db_path()
LOG_PATH = appcfg.log_path("watch.log")
LOCK_PORT = 47650
IDLE_TTL = int(_wc.get("idle_ttl_minutes") or 15) * 60
CMD_TIMEOUT = 120
RECONNECT_MIN = 5
RECONNECT_MAX = 120
DEBOUNCE = int(_wc.get("debounce_seconds") or 40)

_work_evt = threading.Event()
_stop_evt = threading.Event()


if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")


def log(msg):
    try:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (stamp, msg))
        if os.path.getsize(LOG_PATH) > 512 * 1024:
            with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-1000:]
            with open(LOG_PATH, "w", encoding="utf-8") as f:
                f.writelines(lines)
    except Exception:
        pass


def load_fetch():
    from . import fetch_gmail as mod
    return mod


def acquire_lock():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
        s.listen(1)
        return s
    except OSError:
        try:
            s.close()
        except Exception:
            pass
        return None


def account_known(account):
    """读了 emails 表里所有 uid（含 watch 行）当「已在库」，返回 (known, floor)。"""
    if not os.path.exists(DB_PATH):
        return set(), None
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10)
    except Exception:
        return set(), None
    try:
        try:
            known = {int(u) for (u,) in conn.execute(
                "SELECT uid FROM emails WHERE account=?", (account,))}
        except Exception:
            known = set()
        floor = None
        try:
            row = conn.execute("SELECT value FROM meta WHERE key=?",
                               ("mail_uid_floor:" + account,)).fetchone()
            if row and str(row[0]).strip().isdigit():
                floor = int(str(row[0]).strip())
        except Exception:
            pass
        if floor is None and known:
            floor = min(known)
        return known, floor
    finally:
        conn.close()


def _row_from_header_item(item, mod):
    if not isinstance(item, tuple):
        return None
    mu = re.search(r"UID (\d+)", item[0].decode("utf-8", errors="replace"))
    if not mu:
        return None
    rec = mod.parse_header_block(item[1].decode("utf-8", errors="replace"))
    rec["uid"] = int(mu.group(1))
    rec["dt"] = mod.local_dt(rec["date_raw"])
    return rec


def fetch_headers_since(M, mod, last_uid):
    """一条命令：取 UID 大于 last_uid 的邮件头。没有新信时可能返回最后一条，靠过滤剔掉。"""
    typ, d = M.uid("FETCH", "%d:*" % (last_uid + 1), mod.HEADER_FIELDS)
    if typ != "OK":
        raise imaplib.IMAP4.error("UID FETCH 被拒: %s" % typ)
    rows = []
    for item in d:
        rec = _row_from_header_item(item, mod)
        if rec and rec["uid"] > last_uid:
            rows.append(rec)
    rows.sort(key=lambda r: r["uid"])
    return rows


def store_rows(M, mod, rows, domains, apply_filter, db_acct):
    """取正文 → 写 emails 表（summary_kind='pending'，等 AI 流水线处理）。返回写入数。"""
    if not rows:
        return 0
    raw_map = mod.fetch_messages(M, [r["uid"] for r in rows])
    items = []
    for r in rows:
        raw = raw_map.get(r["uid"])
        if raw is None:
            continue
        try:
            msg = email_mod.message_from_bytes(raw)
            body, atts = mod.extract(msg)
        except Exception:
            body, atts = "(无法解析正文)", []
        ts = r["dt"].strftime("%Y-%m-%d %H:%M") if r["dt"] else ""
        items.append({
            "uid": r["uid"], "dt": ts,
            "day": r["dt"].strftime("%Y-%m-%d") if r["dt"] else "",
            "frm": r["frm"], "to_addr": r["to"], "subj": r["subj"],
            "body": body, "atts": " | ".join(atts)})
    if not items:
        return 0
    n = mod.db_save(DB_PATH, db_acct, items, summary_kind="pending")
    for it in items:
        log("新邮件 uid=%s %s | %s" % (it["uid"], it["dt"], (it["subj"] or "")[:100]))
    if n > 0:
        _work_evt.set()
    return n if n > 0 else 0


def catch_up(M, mod, domains, apply_filter, db_acct):
    """连上（或重连）后的一次全量比对：库里没有的 UID 才算新邮件。返回 (last_uid, n)。"""
    rows = mod.list_headers(M)
    if not rows:
        return 0, 0
    known, floor = account_known(db_acct)
    last_uid = max(r["uid"] for r in rows)
    cand = [r for r in rows
            if r["uid"] not in known
            and (floor is None or r["uid"] >= floor)
            and r["dt"] is not None]
    cand.sort(key=lambda r: r["uid"])
    n = store_rows(M, mod, cand, domains, apply_filter, db_acct)
    return last_uid, n


def idle_once(M, mod, last_uid, domains, apply_filter, db_acct):
    """进入 IDLE 等推送。返回新的 last_uid；连接超时/断开时返回 None 交给外层重连。"""
    tag = M._new_tag()
    M.sock.settimeout(CMD_TIMEOUT)
    M.send(tag + b" IDLE\r\n")
    while True:
        line = M.readline()
        if not line:
            raise ConnectionError("IDLE 未得到 + 响应，连接被关闭")
        if line.startswith(b"+"):
            break

    # 等推送：Gmail 有新信时会发 "* N EXISTS"。超过 IDLE_TTL 没动静就超时重连。
    M.sock.settimeout(IDLE_TTL)
    seen = False
    while True:
        line = M.readline()
        if not line:
            raise ConnectionError("空闲期间连接被服务器关闭")
        if b"EXISTS" in line:
            seen = True
            break

    M.sock.settimeout(CMD_TIMEOUT)
    M.send(b"DONE\r\n")
    while True:
        line = M.readline()
        if not line:
            raise ConnectionError("DONE 后连接被关闭")
        if line.startswith(tag):
            break
    if not seen:
        return last_uid

    rows = fetch_headers_since(M, mod, last_uid)
    if not rows:
        return last_uid
    store_rows(M, mod, rows, domains, apply_filter, db_acct)
    return max(r["uid"] for r in rows)


def run_session(mod, addr, pw, domains, label, apply_filter, db_acct):
    M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=CMD_TIMEOUT)
    try:
        M.login(addr, pw)
        mod.select_mailbox(M, label)
        last_uid, n = catch_up(M, mod, domains, apply_filter, db_acct)
        log("已连接并在监听（上次补抓 %d 封，当前最高 UID %s）" % (n, last_uid))
        while True:
            try:
                nxt = idle_once(M, mod, last_uid, domains, apply_filter, db_acct)
            except (socket.timeout, TimeoutError):
                # 静默超过 IDLE_TTL：断开重连，顺便做一次全量比对
                log("空闲满 %d 分钟，重连刷新" % (IDLE_TTL // 60))
                return
            if nxt is not None:
                last_uid = nxt
    finally:
        try:
            M.shutdown()
        except Exception:
            pass


def _pending_count():
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10)
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM emails WHERE summary_kind='pending'").fetchone()[0]
        finally:
            conn.close()
    except Exception:
        return 0


def _pipeline_worker():
    """等信号 → 防抖 40 秒 → 调 AI 流水线处理 pending 邮件；失败留待重试。"""
    while not _stop_evt.is_set():
        _work_evt.wait(timeout=300)
        if _stop_evt.is_set():
            break
        _work_evt.clear()
        time.sleep(DEBOUNCE)
        if not _pending_count():
            continue
        try:
            from . import pipeline as mail_ai_pipeline
            stats = mail_ai_pipeline.process_pending()
            log("AI 流水线完成: 处理 %d/%d 封，条目 %d，日历事件 %d，%s%s"
                % (stats.get("processed", 0), stats.get("total", 0),
                   stats.get("items", 0), stats.get("events", 0),
                   stats.get("calendar") or "",
                   "，重建日报" if stats.get("rebuilt") else ""))
            if stats.get("errors"):
                log("AI 流水线备注: " + "；".join(stats["errors"])[:300])
            if stats.get("pending_left"):
                time.sleep(60)
                _work_evt.set()
        except Exception as exc:
            log("AI 流水线异常: %s: %s（60 秒后重试）" % (type(exc).__name__, exc))
            time.sleep(60)
            if _pending_count():
                _work_evt.set()


def main():
    lock = acquire_lock()
    if lock is None:
        return 0
    mod = load_fetch()
    backoff = RECONNECT_MIN
    log("=== mail_watch 启动 ===")
    threading.Thread(target=_pipeline_worker, daemon=True).start()
    if _pending_count():
        _work_evt.set()
    while True:
        try:
            addr, pw, domains, label, no_filter_default = mod.load_conf("gmail")
            # 去掉发件域名白名单：Gmail 收件箱所有来信都入库（AI 判噪音/广告）
            apply_filter = False
            db_acct = "gmail" if not label else "gmail:%s" % label
            run_session(mod, addr, pw, domains, label, apply_filter, db_acct)
            backoff = RECONNECT_MIN
        except SystemExit:
            log("取信模块要求退出（登录/枚举/配置失败），60 秒后重试")
            time.sleep(60)
        except KeyboardInterrupt:
            break
        except Exception as exc:
            log("连接/监听异常: %s: %s（%d 秒后重连）" % (type(exc).__name__, exc, backoff))
            time.sleep(backoff)
            backoff = min(backoff * 2, RECONNECT_MAX)
    _stop_evt.set()
    try:
        lock.close()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
