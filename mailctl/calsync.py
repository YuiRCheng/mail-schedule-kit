#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""calsync.py — 日程事件直推 Google 日历（不再手动导入 .ics）。

与 calendar-manager 的 calmgr.py 共用同一份事件 JSON 和同一套 UID / 提醒规则。
每条事件在 Google 侧按 UID 幂等更新：同一条邮件重跑不会产生重复。

用法：
    python calsync.py auth                    # 一次性授权（需要 credentials/client_secret.json）
    python calsync.py setup                   # 创建 / 绑定 主日程、待确认、校巴 三个日历
    python calsync.py status                  # 查看授权与日历配置
    python calsync.py push --in events.json   # 推送事件（默认主日程，可用 calendar 字段分流）
    python calsync.py list --from 2026-12-10 --to 2026-12-13
    python calsync.py agenda --days 3         # 终端里看未来几天
    python calsync.py agenda --days 3 --notify  # 同时推送到手机（ntfy）
    python calsync.py delete --calendar pending --before 2026-12-01 [--apply]
    python calsync.py delete --calendar all --keyword 宣讲会 --from 2026-12-01 --to 2026-12-10 [--apply]
    python calsync.py notify --title 提醒 --text "内容"
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

from . import config as _appcfg
from . import calmgr  # noqa: E402

BASE = _appcfg.data_dir()
DB_PATH = _appcfg.db_path()
CONFIG_PATH = _appcfg.gcal_config_path()
CRED_DIR = _appcfg.credentials_dir()
CLIENT_SECRET = _appcfg.client_secret_path()
TOKEN_PATH = _appcfg.token_path()

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

HKT = timezone(timedelta(hours=8))
TZ_NAME = "Asia/Hong_Kong"
SCOPES = ["https://www.googleapis.com/auth/calendar"]


DEFAULT_CALENDARS = {
    "main": "主日程",
    "pending": "待确认",
    "bus": "校巴",
}


# ---------------------------------------------------------------- 基础

def load_config() -> dict:
    if not os.path.exists(CONFIG_PATH):
        return {"version": 1, "calendars": {}, "notify": {"ntfy": {"server": "https://ntfy.sh", "topic": ""}}}
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    cfg.setdefault("calendars", {})
    cfg.setdefault("notify", {"ntfy": {"server": "https://ntfy.sh", "topic": ""}})
    return cfg


def save_config(cfg: dict) -> None:
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, CONFIG_PATH)


def local_dt(s: str) -> datetime:
    return calmgr.parse_dt(s)


def iso_hkt(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=HKT)
    return dt.astimezone(HKT).isoformat()


def gcal_time(dt: datetime) -> dict:
    return {"dateTime": iso_hkt(dt), "timeZone": TZ_NAME}


def get_service():
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    if not os.path.exists(TOKEN_PATH):
        raise SystemExit(
            "还没有 Google 授权。请先准备 credentials/client_secret.json，"
            "然后运行：python calsync.py auth"
        )
    creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(TOKEN_PATH, "w", encoding="utf-8") as f:
            f.write(creds.to_json())
    if not creds.valid:
        raise SystemExit("Google 授权已失效，请重新运行：python calsync.py auth")
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def link_conn() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.execute(
        """CREATE TABLE IF NOT EXISTS calendar_links(
               uid TEXT PRIMARY KEY, calendar TEXT, event_id TEXT, updated TEXT)"""
    )
    return con


# ---------------------------------------------------------------- 授权

def cmd_auth(args) -> int:
    from google_auth_oauthlib.flow import InstalledAppFlow

    secret = args.client_secret or CLIENT_SECRET
    if not os.path.exists(secret):
        print(json.dumps({
            "ok": False,
            "error": "找不到 OAuth 客户端文件：%s" % secret,
            "steps": [
                "1. 打开 https://console.cloud.google.com/apis/credentials",
                "2. 新建项目（或选一个已有项目），先到「库」里启用 Google Calendar API",
                "3. 到「OAuth 权限请求页面」：用户类型选「外部」，填应用名，"
                "测试用户里加上你自己的 Gmail 地址；保存后点「发布应用」"
                "（停留在测试模式时 refresh token 只有 7 天有效期）",
                "4. 回到「凭据」→ 创建凭据 → OAuth 客户端 ID → 应用类型选「桌面应用」→ 下载 JSON",
                "5. 把下载的文件保存为：%s" % CLIENT_SECRET,
                "6. 回到设置页点「去 Google 授权」",
            ],
        }, ensure_ascii=False, indent=2))
        return 2

    os.makedirs(CRED_DIR, exist_ok=True)
    flow = InstalledAppFlow.from_client_secrets_file(secret, SCOPES)
    creds = flow.run_local_server(
        port=args.port, access_type="offline", prompt="consent",
        open_browser=not args.no_browser)
    with open(TOKEN_PATH, "w", encoding="utf-8") as f:
        f.write(creds.to_json())
    print(json.dumps({"ok": True, "token": TOKEN_PATH,
                      "note": "授权完成。接着运行：python calsync.py setup"}, ensure_ascii=False, indent=2))
    return 0


def _find_or_create_calendar(service, name: str) -> str:
    page = None
    while True:
        res = service.calendarList().list(pageToken=page, maxResults=250).execute()
        for c in res.get("items", []):
            if c.get("summary") == name:
                return c["id"]
        page = res.get("nextPageToken")
        if not page:
            break
    created = service.calendars().insert(body={"summary": name, "timeZone": TZ_NAME}).execute()
    return created["id"]


def cmd_setup(args) -> int:
    service = get_service()
    cfg = load_config()
    added, existing = [], []
    for key, name in DEFAULT_CALENDARS.items():
        if cfg["calendars"].get(key):
            existing.append({"key": key, "name": name, "id": cfg["calendars"][key]})
            continue
        cid = _find_or_create_calendar(service, name)
        cfg["calendars"][key] = cid
        added.append({"key": key, "name": name, "id": cid})
    save_config(cfg)
    print(json.dumps({"ok": True, "added": added, "existing": existing,
                      "config": CONFIG_PATH}, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args) -> int:
    cfg = load_config()
    out = {
        "ok": True,
        "client_secret": os.path.exists(CLIENT_SECRET),
        "token": os.path.exists(TOKEN_PATH),
        "calendars": cfg.get("calendars", {}),
        "ntfy": cfg.get("notify", {}).get("ntfy", {}),
    }
    if args.check:
        try:
            service = get_service()
            for key, cid in out["calendars"].items():
                c = service.calendars().get(calendarId=cid).execute()
                out.setdefault("resolved", {})[key] = c.get("summary")
        except SystemExit as e:
            out["ok"] = False
            out["error"] = str(e)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


# ---------------------------------------------------------------- 事件构建

def _convert_rrule(rrule: str) -> str:
    """UNTIL 转成 UTC Z；Google 要求带时区的事件用 UTC 表示 UNTIL。"""
    def repl(m):
        raw, z = m.group(1), m.group(2)
        if z:
            return "UNTIL=%sZ" % raw
        dt = datetime.strptime(raw, "%Y%m%dT%H%M%S").replace(tzinfo=HKT)
        return "UNTIL=%s" % dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return re.sub(r"UNTIL=(\d{8}T\d{6})(Z?)", repl, rrule)


def build_spec_events(spec: dict):
    """与 calmgr.build_events 同语义：返回推送条目，并给出告警。"""
    warn = []
    ledger_path = spec.get("ledger") or os.path.join(
        _appcfg.ledger_path())
    ledger, lw = calmgr.load_ledger(ledger_path)
    if lw:
        warn.append(lw)
    idx = calmgr.ledger_index(ledger)

    out, seen_uid = [], {}
    for raw in spec.get("events", []):
        kind = raw.get("kind", "event")
        source_title = raw.get("source_title") or raw.get("summary") or ""

        if kind == "deadline":
            if not raw.get("deadline"):
                raise ValueError("deadline 类事件缺 deadline 字段：%r" % raw.get("summary"))
            dl = local_dt(raw["deadline"])
            if raw.get("remind_at"):
                rs = local_dt(raw["remind_at"])
                if rs >= dl:
                    warn.append("remind_at 不早于 deadline，已改回默认窗口：%r" % raw.get("summary"))
                    start, end = calmgr.deadline_window(dl)
                else:
                    start, end = rs, rs + timedelta(minutes=20)
            else:
                start, end = calmgr.deadline_window(dl)
            summary = raw["summary"]
            location = ""
            desc = calmgr.deadline_description(
                dl, raw.get("activity_time", ""), raw.get("activity_location", ""),
                raw.get("note", ""), raw.get("deadline_label") or "报名截止")
            rrule = exdate = None
            reminder_minutes = raw.get("reminders_minutes") or [0, 10]
        else:
            start = local_dt(raw["start"])
            if raw.get("end"):
                end = local_dt(raw["end"])
            elif raw.get("duration_min"):
                end = start + timedelta(minutes=int(raw["duration_min"]))
            else:
                raise ValueError("事件缺 end / duration_min：%r" % raw.get("summary"))
            if end <= start:
                raise ValueError("结束时间不晚于开始时间：%r" % raw.get("summary"))
            summary = raw["summary"]
            location = raw.get("location", "")
            desc = raw.get("description", "")
            rrule = raw.get("rrule")
            exdate = raw.get("exdate")
            reminder_minutes = raw.get("reminders_minutes") or [1440, 120, 30]

        uid = raw.get("uid")
        reused = False
        if not uid:
            uid = idx.get((calmgr.canon_title(calmgr.dash(start)),
                           calmgr.canon_title(summary)))
            reused = bool(uid)
        if not uid:
            uid = calmgr.make_uid(calmgr.compact(start), source_title)
        if uid in seen_uid:
            n = 2
            while "%s-%d" % (uid, n) in seen_uid:
                n += 1
            uid = "%s-%d" % (uid, n)
        seen_uid[uid] = True

        out.append({
            "uid": uid, "reused": reused, "kind": kind,
            "summary": summary, "location": location, "description": desc,
            "start": start, "end": end, "rrule": rrule, "exdate": exdate,
            "reminder_minutes": reminder_minutes,
            "calendar": raw.get("calendar") or spec.get("default_calendar") or "main",
            "entry": {"uid": uid, "start": calmgr.dash(start), "end": calmgr.dash(end),
                      "title": summary, "location": location,
                      "added": spec.get("gen_date") or datetime.now(HKT).strftime("%Y-%m-%d"),
                      **({"rrule": rrule} if rrule else {})},
        })
    return out, ledger, ledger_path, warn


def google_body(ev: dict) -> dict:
    if ev.get("calendar") == "bus":
        reminders = {"useDefault": False, "overrides": []}   # 校巴只做参考，不弹通知
    else:
        reminders = {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": int(m)}
                          for m in ev["reminder_minutes"]][:5],
        }
    body = {
        "summary": ev["summary"],
        "start": gcal_time(ev["start"]),
        "end": gcal_time(ev["end"]),
        "reminders": reminders,
        "extendedProperties": {"private": {"uid": ev["uid"]}},
        "source": {"title": "日程库 / Claude", "url": "https://calendar.google.com"},
    }
    if ev["location"]:
        body["location"] = ev["location"]
    if ev["description"]:
        body["description"] = ev["description"]
    recurrence = []
    if ev["rrule"]:
        recurrence.append("RRULE:" + _convert_rrule(ev["rrule"]))
    if ev["exdate"]:
        vals = ev["exdate"] if isinstance(ev["exdate"], list) else [ev["exdate"]]
        recurrence.append("EXDATE;TZID=%s:%s" % (TZ_NAME, ",".join(vals)))
    if recurrence:
        body["recurrence"] = recurrence
    return body


def _read_link(con, uid):
    row = con.execute("SELECT calendar, event_id FROM calendar_links WHERE uid=?",
                      (uid,)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def _save_link(con, uid, calendar, event_id):
    con.execute(
        "INSERT INTO calendar_links(uid, calendar, event_id, updated) VALUES(?,?,?,?) "
        "ON CONFLICT(uid) DO UPDATE SET calendar=excluded.calendar, "
        "event_id=excluded.event_id, updated=excluded.updated",
        (uid, calendar, event_id, datetime.now(HKT).isoformat(timespec="seconds")))
    con.commit()


def _find_by_uid(service, cid, uid):
    res = service.events().list(
        calendarId=cid,
        privateExtendedProperty="uid=%s" % uid,
        timeMin="2000-01-01T00:00:00Z",
        timeMax="2100-01-01T00:00:00Z",
        maxResults=5, singleEvents=False).execute()
    for it in res.get("items", []):
        if it.get("status") != "cancelled":
            return it["id"]
    return None


def cmd_import_ledger(args) -> int:
    """把 events-ledger.json 里的历史事件全部推送进 Google 日历。"""
    path = args.ledger or _appcfg.ledger_path()
    if not os.path.exists(path):
        print(json.dumps({"ok": False, "error": "台账不存在：%s" % path}, ensure_ascii=False, indent=2))
        return 2
    data = json.load(open(path, encoding="utf-8"))
    out = []
    for e in data.get("events", []):
        title = (e.get("title") or "").strip()
        if not title or not e.get("start") or not e.get("end"):
            continue
        if args.start and e["start"][:10] < args.start:
            continue
        if args.end and e["start"][:10] > args.end:
            continue
        is_bus = title.startswith(("校巴", "校车"))
        out.append({
            "kind": "event", "summary": title, "source_title": e.get("uid") or title,
            "start": e["start"], "end": e["end"],
            "location": e.get("location") or "",
            "uid": e.get("uid"), "calendar": "bus" if is_bus else "main",
            **({"rrule": e["rrule"]} if e.get("rrule") else {}),
        })
    spec = {"gen_date": datetime.now(HKT).strftime("%Y-%m-%d"),
            "default_calendar": "main", "events": out}
    evs, ledger, ledger_path, warn = build_spec_events(spec)
    counts = {"main": sum(1 for e in evs if e["calendar"] == "main"),
              "bus": sum(1 for e in evs if e["calendar"] == "bus")}
    if args.dry_run:
        print(json.dumps({"ok": True, "dry_run": True, "count": len(evs),
                          "by_calendar": counts, "warnings": warn},
                         ensure_ascii=False, indent=2))
        return 0

    cfg = load_config()
    missing = [e["calendar"] for e in evs if not cfg["calendars"].get(e["calendar"])]
    if missing:
        print(json.dumps({"ok": False, "error": "日历还没绑定：%s" % sorted(set(missing)),
                          "hint": "先运行 python calsync.py setup"},
                         ensure_ascii=False, indent=2))
        return 2

    service = get_service()
    con = link_conn()
    linked = {r[0] for r in con.execute("SELECT uid FROM calendar_links")}
    todo = [e for e in evs if e["uid"] not in linked]
    results = []
    try:
        batches = []
        for cal_key in ("main", "bus"):
            items = [e for e in todo if e["calendar"] == cal_key]
            for start in range(0, len(items), 50):
                batches.append((cal_key, items[start:start + 50]))
        done = 0
        for batch_idx, (cal_key, chunk) in enumerate(batches):
            meta = {}

            def callback(request_id, response, exception, meta=meta):
                ev, cid = meta[request_id]
                if exception is not None:
                    results.append({"uid": ev["uid"], "action": "failed",
                                    "title": ev["summary"],
                                    "error": str(exception)[:300]})
                else:
                    eid = (response or {}).get("id", "")
                    _save_link(con, ev["uid"], cid, eid)
                    results.append({"uid": ev["uid"], "action": "inserted",
                                    "calendar": ev["calendar"],
                                    "title": ev["summary"], "event_id": eid})

            batch = service.new_batch_http_request(callback=callback)
            for i, ev in enumerate(chunk):
                cid = cfg["calendars"][ev["calendar"]]
                rid = "b%d_e%d" % (batch_idx, i)
                meta[rid] = (ev, cid)
                batch.add(service.events().insert(calendarId=cid, body=google_body(ev)),
                          request_id=rid)
            batch.execute()
            done += len(chunk)
            print("progress %d/%d" % (done, len(todo)), file=sys.stderr, flush=True)
    finally:
        con.close()

    failed = [r for r in results if r["action"] == "failed"]
    print(json.dumps({"ok": not failed, "skipped_linked": len(evs) - len(todo),
                      "inserted": len(results) - len(failed), "failed": len(failed),
                      "failures": failed[:20], "warnings": warn},
                     ensure_ascii=False, indent=2))
    return 0 if not failed else 1


def cmd_push(args) -> int:
    with open(args.input, "r", encoding="utf-8") as f:
        spec = json.load(f)
    spec.setdefault("gen_date", datetime.now(HKT).strftime("%Y-%m-%d"))
    spec.setdefault("default_calendar", args.calendar)

    evs, ledger, ledger_path, warn = build_spec_events(spec)
    if not evs:
        print(json.dumps({"ok": True, "new": 0, "warnings": warn + ["没有可推送的事件。"]},
                         ensure_ascii=False, indent=2))
        return 0

    cfg = load_config()
    results = []

    if args.dry_run:
        for ev in evs:
            results.append({"uid": ev["uid"], "action": "would_push",
                            "calendar": ev["calendar"], "title": ev["summary"],
                            "start": calmgr.dash(ev["start"]),
                            "calendar_id": cfg["calendars"].get(ev["calendar"])})
        print(json.dumps({"ok": True, "dry_run": True, "events": results, "warnings": warn},
                         ensure_ascii=False, indent=2))
        return 0

    service = get_service()
    missing = [ev["calendar"] for ev in evs if not cfg["calendars"].get(ev["calendar"])]
    if missing:
        print(json.dumps({"ok": False,
                          "error": "日历还没绑定：%s" % sorted(set(missing)),
                          "hint": "先运行 python calsync.py setup"}, ensure_ascii=False, indent=2))
        return 2

    con = link_conn()
    try:
        for i, ev in enumerate(evs, 1):
            if getattr(args, "progress", False) and (i == 1 or i % 25 == 0):
                print("progress %d/%d" % (i, len(evs)), file=sys.stderr, flush=True)
            cid = cfg["calendars"][ev["calendar"]]
            body = google_body(ev)
            action = "inserted"
            try:
                old_cal, event_id = _read_link(con, ev["uid"])
                if old_cal in cfg["calendars"]:      # 兼容旧记录里存的是 main/pending 键
                    old_cal = cfg["calendars"][old_cal]
                if event_id:
                    try:
                        service.events().get(calendarId=old_cal or cid, eventId=event_id).execute()
                    except Exception:
                        event_id = None  # 已被手动删除，按新增处理
                if not event_id:
                    event_id = _find_by_uid(service, cid, ev["uid"])
                    if event_id:
                        action = "updated"
                if event_id and old_cal and old_cal != cid:
                    # 换日历：Google 不支持跨日历 patch，必须先删后建
                    service.events().delete(calendarId=old_cal, eventId=event_id).execute()
                    got = service.events().insert(calendarId=cid, body=body).execute()
                    event_id = got["id"]
                    action = "moved"
                elif event_id:
                    got = service.events().patch(calendarId=cid, eventId=event_id, body=body).execute()
                    action = "updated"
                    event_id = got["id"]
                else:
                    got = service.events().insert(calendarId=cid, body=body).execute()
                    event_id = got["id"]
                _save_link(con, ev["uid"], cid, event_id)
                results.append({"uid": ev["uid"], "action": action,
                                "calendar": ev["calendar"], "title": ev["summary"],
                                "start": calmgr.dash(ev["start"]), "event_id": event_id,
                                "link": got.get("htmlLink")})
            except Exception as e:
                results.append({"uid": ev["uid"], "action": "failed",
                                "calendar": ev["calendar"], "title": ev["summary"],
                                "error": str(e)})
    finally:
        con.close()

    # 台账同步：成功推送的事件写回 events-ledger.json，日报仍能据此入库
    index = {e.get("uid"): e for e in ledger.get("events", [])}
    ok_uids = {r["uid"] for r in results if r["action"] in ("inserted", "updated", "moved")}
    for ev in evs:
        if ev["uid"] in ok_uids:
            index[ev["uid"]] = ev["entry"]
    ledger["events"] = list(index.values())
    calmgr.save_ledger(ledger_path, ledger)

    failed = [r for r in results if r["action"] == "failed"]
    print(json.dumps({"ok": not failed, "calendar": cfg["calendars"].get(args.calendar),
                      "count": len(results), "failed": len(failed),
                      "events": results, "warnings": warn},
                     ensure_ascii=False, indent=2))
    return 0 if not failed else 1


# ---------------------------------------------------------------- 查询 / 删除

def _resolve_calendars(cfg, key):
    if key == "all":
        return list(cfg["calendars"].items())
    cid = cfg["calendars"].get(key)
    if not cid:
        raise SystemExit("没有绑定日历 %r，先运行 setup" % key)
    return [(key, cid)]


def _list_events(service, cid, tmin, tmax):
    out, page = [], None
    while True:
        res = service.events().list(
            calendarId=cid, timeMin=tmin, timeMax=tmax, singleEvents=True,
            orderBy="startTime", maxResults=2500, pageToken=page).execute()
        out.extend(res.get("items", []))
        page = res.get("nextPageToken")
        if not page:
            break
    return out


def _ev_start(ev):
    d = ev.get("start", {})
    if "dateTime" in d:
        return datetime.fromisoformat(d["dateTime"]).astimezone(HKT)
    return datetime.fromisoformat(d["date"] + "T00:00:00").replace(tzinfo=HKT)


def cmd_list(args) -> int:
    service = get_service()
    cfg = load_config()
    tmin = iso_hkt(local_dt(args.start) if "T" in args.start else
                   datetime.fromisoformat(args.start).replace(tzinfo=HKT))
    tmax = iso_hkt(local_dt(args.end) if "T" in args.end else
                   (datetime.fromisoformat(args.end) + timedelta(days=1)).replace(tzinfo=HKT))
    rows = []
    for key, cid in _resolve_calendars(cfg, args.calendar):
        for ev in _list_events(service, cid, tmin, tmax):
            st = _ev_start(ev)
            rows.append({"calendar": key, "title": ev.get("summary", ""),
                         "start": st.strftime("%Y-%m-%d %H:%M"),
                         "location": ev.get("location", ""), "id": ev["id"]})
    rows.sort(key=lambda r: r["start"])
    print(json.dumps({"ok": True, "events": rows}, ensure_ascii=False, indent=2))
    return 0


def cmd_agenda(args) -> int:
    service = get_service()
    cfg = load_config()
    now = datetime.now(HKT)
    tmin = now.replace(hour=0, minute=0, second=0, microsecond=0)
    tmax = (tmin + timedelta(days=args.days)).astimezone(timezone.utc)
    if args.calendar == "default":
        keys = ["main", "pending"]
    elif args.calendar == "all":
        keys = list(cfg["calendars"])
    else:
        keys = [args.calendar]
    rows = []
    for key in keys:
        cid = cfg["calendars"].get(key)
        if not cid:
            continue
        for ev in _list_events(service, cid, iso_hkt(tmin), iso_hkt(tmax)):
            rows.append({"calendar": key, "title": ev.get("summary", ""),
                         "start": _ev_start(ev),
                         "location": ev.get("location", "")})
    rows.sort(key=lambda r: r["start"])

    weekdays = "一二三四五六日"
    lines, current = [], None
    for r in rows:
        d = r["start"].date()
        if d != current:
            current = d
            lines.append("%d-%02d-%02d 周%s" % (d.year, d.month, d.day, weekdays[d.weekday()]))
        loc = ("（%s）" % r["location"]) if r["location"] else ""
        lines.append("  %s  %s%s" % (r["start"].strftime("%H:%M"), r["title"], loc))
    text = "\n".join(lines) if lines else "未来 %d 天没有日程。" % args.days
    print(text)

    if args.notify:
        rc = _notify("未来 %d 天日程" % args.days, text)
        if rc != 0:
            return rc
    return 0


def _list_masters(service, cid, tmin, tmax):
    out, page = [], None
    while True:
        res = service.events().list(
            calendarId=cid, timeMin=tmin, timeMax=tmax, singleEvents=False,
            maxResults=2500, pageToken=page).execute()
        out.extend(res.get("items", []))
        page = res.get("nextPageToken")
        if not page:
            break
    return out


def cmd_mute(args) -> int:
    """批量关闭某个日历所有事件的通知（默认只做校巴）。"""
    service = get_service()
    cfg = load_config()
    total = 0
    for key, cid in _resolve_calendars(cfg, args.calendar):
        events = _list_masters(service, cid, "2000-01-01T00:00:00Z", "2100-01-01T00:00:00Z")
        for start in range(0, len(events), 50):
            chunk = events[start:start + 50]
            meta = {}

            def callback(request_id, response, exception, meta=meta):
                pass

            batch = service.new_batch_http_request(callback=callback)
            for i, ev in enumerate(chunk):
                rid = "m%d_%d" % (start, i)
                meta[rid] = ev["id"]
                batch.add(service.events().patch(
                    calendarId=cid, eventId=ev["id"],
                    body={"reminders": {"useDefault": False, "overrides": []}}),
                    request_id=rid)
            batch.execute()
            total += len(chunk)
            print("muted %d/%d" % (total, len(events)), file=sys.stderr, flush=True)
    print(json.dumps({"ok": True, "calendar": args.calendar, "muted": total},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_delete(args) -> int:
    service = get_service()
    cfg = load_config()

    if args.uid:
        con = link_conn()
        row = con.execute("SELECT calendar, event_id FROM calendar_links WHERE uid=?",
                          (args.uid,)).fetchone()
        con.close()
        targets = [(row[0], row[1])] if row else []
        if not targets:
            print(json.dumps({"ok": False, "error": "本地没有这个 UID 的记录"}, ensure_ascii=False, indent=2))
            return 2
        for cal, eid in targets:
            service.events().delete(calendarId=cfg["calendars"][cal], eventId=eid).execute()
        print(json.dumps({"ok": True, "deleted": 1}, ensure_ascii=False, indent=2))
        return 0

    tmin = iso_hkt(datetime.fromisoformat(args.start).replace(tzinfo=HKT)) if args.start else "2000-01-01T00:00:00Z"
    if args.before:
        tmax = iso_hkt(datetime.fromisoformat(args.before).replace(tzinfo=HKT))
    elif args.end:
        tmax = iso_hkt((datetime.fromisoformat(args.end) + timedelta(days=1)).replace(tzinfo=HKT))
    else:
        tmax = "2100-01-01T00:00:00Z"

    matches = []
    for key, cid in _resolve_calendars(cfg, args.calendar):
        for ev in _list_events(service, cid, tmin, tmax):
            title = ev.get("summary", "")
            if args.keyword and args.keyword.lower() not in title.lower():
                continue
            matches.append({"calendar": key, "calendar_id": cid, "id": ev["id"],
                            "title": title, "start": _ev_start(ev).strftime("%Y-%m-%d %H:%M")})

    if not args.apply:
        print(json.dumps({"ok": True, "dry_run": True, "count": len(matches),
                          "hint": "加 --apply 才会真正删除", "events": matches},
                         ensure_ascii=False, indent=2))
        return 0

    con = link_conn()
    deleted = 0
    for m in matches:
        try:
            service.events().delete(calendarId=m["calendar_id"], eventId=m["id"]).execute()
            con.execute("DELETE FROM calendar_links WHERE event_id=?", (m["id"],))
            deleted += 1
        except Exception:
            pass
    con.commit()
    con.close()
    print(json.dumps({"ok": True, "deleted": deleted, "events": matches},
                     ensure_ascii=False, indent=2))
    return 0


# ---------------------------------------------------------------- 通知

def _notify(title: str, text: str) -> int:
    cfg = load_config()
    nt = cfg.get("notify", {}).get("ntfy", {})
    topic = (nt.get("topic") or "").strip()
    if not topic:
        print(json.dumps({
            "ok": False,
            "error": "ntfy 还没配置",
            "steps": [
                "安卓装 ntfy App（应用商店或 https://ntfy.sh），订阅一个只有你知道的主题名",
                "把主题名写进 %s 的 notify.ntfy.topic" % CONFIG_PATH,
                "也可以先把 server 换成自建 ntfy 地址",
            ],
        }, ensure_ascii=False, indent=2))
        return 2
    server = (nt.get("server") or "https://ntfy.sh").rstrip("/")
    payload = json.dumps({
        "topic": topic, "title": title, "message": text,
        "priority": nt.get("priority", 3), "tags": ["calendar"],
    }).encode("utf-8")
    req = urllib.request.Request(server, data=payload, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(json.dumps({"ok": True, "status": resp.status}, ensure_ascii=False))
        return 0
    except Exception as e:
        print(json.dumps({"ok": False, "error": "推送失败：%s" % e}, ensure_ascii=False))
        return 1


def cmd_notify(args) -> int:
    return _notify(args.title, args.text)


# ---------------------------------------------------------------- 入口

def main() -> int:
    p = argparse.ArgumentParser(description="Google 日历直连（幂等推送 / 查询 / 批量删除 / 推送通知）")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("auth", help="一次性 OAuth 授权")
    a.add_argument("--client-secret", default="")
    a.add_argument("--no-browser", action="store_true", help="只打印授权链接，不自动开浏览器")
    a.add_argument("--port", type=int, default=0, help="固定回调端口（默认随机）")
    a.set_defaults(func=cmd_auth)

    s = sub.add_parser("setup", help="创建 / 绑定三个日历")
    s.set_defaults(func=cmd_setup)

    st = sub.add_parser("status", help="查看配置状态")
    st.add_argument("--check", action="store_true")
    st.set_defaults(func=cmd_status)

    pu = sub.add_parser("push", help="推送事件 JSON 到 Google 日历")
    pu.add_argument("--in", dest="input", required=True)
    pu.add_argument("--calendar", default="main", choices=["main", "pending", "bus"])
    pu.add_argument("--dry-run", action="store_true")
    pu.add_argument("--progress", action="store_true")
    pu.set_defaults(func=cmd_push)

    im = sub.add_parser("import-ledger", help="把历史 events-ledger.json 全部推送到 Google 日历")
    im.add_argument("--ledger", default="")
    im.add_argument("--start", default="")
    im.add_argument("--end", default="")
    im.add_argument("--dry-run", action="store_true")
    im.set_defaults(func=cmd_import_ledger)

    ls = sub.add_parser("list", help="列出某段时间的事件")
    ls.add_argument("--from", dest="start", default=datetime.now(HKT).strftime("%Y-%m-%d"))
    ls.add_argument("--to", dest="end", default=(datetime.now(HKT) + timedelta(days=3)).strftime("%Y-%m-%d"))
    ls.add_argument("--calendar", default="all", choices=["all", "main", "pending", "bus"])
    ls.set_defaults(func=cmd_list)

    ag = sub.add_parser("agenda", help="终端里的未来日程摘要")
    ag.add_argument("--days", type=int, default=3)
    ag.add_argument("--calendar", default="default",
                    choices=["default", "all", "main", "pending", "bus"],
                    help="默认只看主日程+待确认，不含校巴")
    ag.add_argument("--notify", action="store_true")
    ag.set_defaults(func=cmd_agenda)

    mu = sub.add_parser("mute", help="关闭某个日历所有事件的通知")
    mu.add_argument("--calendar", default="bus", choices=["all", "main", "pending", "bus"])
    mu.set_defaults(func=cmd_mute)

    dl = sub.add_parser("delete", help="批量删除（默认 dry-run）")
    dl.add_argument("--calendar", default="pending", choices=["all", "main", "pending", "bus"])
    dl.add_argument("--uid", default="")
    dl.add_argument("--keyword", default="")
    dl.add_argument("--from", dest="start", default="")
    dl.add_argument("--to", dest="end", default="")
    dl.add_argument("--before", default="")
    dl.add_argument("--apply", action="store_true")
    dl.set_defaults(func=cmd_delete)

    nt = sub.add_parser("notify", help="通过 ntfy 推送一条手机通知")
    nt.add_argument("--title", default="日程提醒")
    nt.add_argument("--text", required=True)
    nt.set_defaults(func=cmd_notify)

    args = p.parse_args()
    try:
        return args.func(args)
    except SystemExit:
        raise
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())


# ---------------------------------------------------------------- 供 GUI 调用的封装

def _capture(fn, ns):
    import io
    import contextlib
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = fn(ns)
    except SystemExit as exc:
        rc = int(getattr(exc, "code", 1) or 1)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "returncode": 1}
    txt = buf.getvalue()
    try:
        out = json.loads(txt[txt.find("{"):]) if "{" in txt else {"ok": rc == 0}
    except Exception:
        out = {"ok": rc == 0, "raw": txt[-500:]}
    if not isinstance(out, dict):
        out = {"ok": rc == 0, "raw": txt[-500:]}
    out["returncode"] = rc
    return out


def auth_flow(no_browser=False, port=0):
    """打开浏览器完成 Google OAuth 授权（阻塞直到回调完成）。"""
    from types import SimpleNamespace
    return _capture(cmd_auth, SimpleNamespace(client_secret=CLIENT_SECRET,
                                               no_browser=no_browser, port=port))


def setup_calendars():
    from types import SimpleNamespace
    return _capture(cmd_setup, SimpleNamespace())


def verify_check():
    from types import SimpleNamespace
    return _capture(cmd_status, SimpleNamespace(check=True))


def push_spec_file(path, calendar="main", dry_run=False, progress=False):
    from types import SimpleNamespace
    return _capture(cmd_push, SimpleNamespace(input=path, calendar=calendar,
                                              dry_run=dry_run, progress=progress))
