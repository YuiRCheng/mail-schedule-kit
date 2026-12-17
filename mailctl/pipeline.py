#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新邮件 AI 处理流水线（实时 / 手动共用）。

流程：
  emails 表里 summary_kind='pending' 的新邮件
    → DeepSeek API（ai_client）分批分析出结构化 JSON
      （分类、摘要、时间/地点/截止/链接、条目 items、日历事件 calendar_events）
    → 写回 emails 摘要字段、mail_ai 全量分析表、items 条目、translations、days
    → calendar_events 经 calsync.py push 推 Google 日历（幂等）
    → build_report.py --rebuild 重建 日程日报.html（窗口自动刷新）

法图（Law Library）预约确认由脚本规则确定性解析，不依赖 AI。
广告邮件保留在库里但标 category='广告'，控制台默认不显示。
"""

import argparse
import datetime
import html
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile

from . import config as appcfg
from . import ai_client

DB_PATH = appcfg.db_path()
LOG_PATH = appcfg.log_path("mail_ai.log")

BATCH_SIZE = 6
BODY_CLIP = 12000
BODY_TAIL = 3000          # 超长信保留开头 + 结尾（截止/链接常在尾部），中间省略
CAT_ALLOWED = ("报名确认", "可报名", "测评/笔试", "报名失败", "行政通知", "私人", "广告")
ITEM_CATS = ("活动", "岗位", "秋招", "福利", "其他")
ITEM_STATES = ("已报名", "可报名", "限时完成", "已预约")
TOPICS = ("秋招·求职", "项目·比赛", "讲座·培训", "学业·课程", "证照·考试", "福利·资源", "其他")


def _norm_topic(value):
    t = (value or "").strip()
    if t in TOPICS:
        return t
    if "秋招" in t or "求职" in t or "校招" in t:
        return "秋招·求职"
    if "项目" in t or "比赛" in t:
        return "项目·比赛"
    if "讲座" in t or "培训" in t:
        return "讲座·培训"
    if "学业" in t or "课程" in t:
        return "学业·课程"
    if "证照" in t or "资格考试" in t:
        return "证照·考试"
    if "福利" in t or "资源" in t:
        return "福利·资源"
    return "其他"

SYSTEM_PROMPT = """你是「日程管理」的邮件处理助手。你会收到一批来自用户 Gmail 收件箱的邮件（uid、收件时间、发件人、主题、正文）。
请逐封分析并输出一个 JSON 对象：
{"results":[{"uid":123,"category":"...","summary":"...","action":"...","deadline":"","event_time":"","items":[...],"calendar_events":[...]}]}

category 只能是以下之一：
- 报名确认：明确说报名成功 / 名额已确认 / 预约确认（含 Law Library 预约确认信）
- 可报名：还能报名的职业类活动 / 岗位 / 项目（宣讲会、招聘会、工作坊、培训、实习或交换项目申请），以及 Student Enrichment 主办的可报名活动
- 测评/笔试：企业要本人在某个时刻前完成的在线测评 / 笔试 / OT / AI 面，或「简历通过筛选」「邀请面试」等流程推进通知
- 报名失败：名额已满、候补、waitlist、不再接受
- 行政通知：学校行政、课程事务、学生社团活动、已结束的活动、群发通知等
- 私人：个人邮件（购物订单、银行个人通知、验证码、社交平台通知、个人往来）
- 广告：营销推广、商家促销、订阅推广、newsletter / 广告邮件（与用户个人无关）

字段要求：
- summary：2-3 句简体中文摘要，保留公司 / 项目英文名和关键信息（日期、时间、地点、截止）。专有名词保留原文。
- action：需要用户做的事（如「完成在线测评」「报名」「查看邮件并处理」），没有就 ""。
- deadline：报名截止或完成截止（YYYY-MM-DD HH:MM），没有就 ""。只能来自邮件原文，不得猜测。
- event_time：活动本身举行时间（YYYY-MM-DD HH:MM），没有就 ""。
- items：只对「报名确认」「可报名」「测评/笔试」类邮件抽取，其余一律 []。每个事项：
  {"name":"活动/岗位/项目名（保留原文）","category":"活动|岗位|秋招|其他|福利","state":"已报名|可报名|限时完成|已预约",
   "topic":"秋招·求职|项目·比赛|讲座·培训|学业·课程|证照·考试|福利·资源|其他 之一",
   "time":"活动时间（如 2026-09-21（周一）14:30–16:30），没有就空","location":"地点，没有就空",
   "reg_deadline":"报名/完成截止 YYYY-MM-DD HH:MM，没有就空",
   "link":"报名或测评入口 URL；只取真正的报名/入口链接，不要海报图/退订/社交链接；没有就空",
   "desc":"2 句以内简体中文说明这是什么（只写邮件里的事实）",
   "desc_original":"邮件里对应的 1-3 句英文原文摘录，没有就空",
   "exam":"测评/笔试题型、时长、设备要求（可空）"}
  topic 分类口径（给用户筛选用的主题，必填）：
   · 秋招·求职：企业校园招聘 / 实习岗位 / 网申与投递截止 / 企业宣讲会·招聘会 / 笔试·面试·测评 / 企业招聘流程通知
   · 项目·比赛：Study Module / 交换 / Global Centre / 海外模块、比赛竞赛（案例赛·创业赛等）、奖学金 / 资助申请 / fellowship、科研机会
   · 讲座·培训：技能或职业培训、工作坊（Workshop）、讲座（Lecture / Seminar / Webinar）、分享会、非企业校招的宣讲
   · 学业·课程：选课 / Add-Drop、课程考试、作业 / 测验、成绩、Tutorial、Moodle 课程通知、缺勤 / 学籍 / Transcript
   · 证照·考试：CPA / CFA / ACCA / HKICPA / FRM / 语言考试等资格考试与报名
   · 福利·资源：软件订阅 / 免费资源 / 优惠折扣 / MTR 学生补贴 / 纪念品领取 / 学生福利
   · 其他：法图等个人预约、社团活动、counseling / wellbeing、行政杂项
  同一封邮件多个岗位 / 多场次 → 拆成多个 item；邮件没写的字段留空字符串，绝不编造。
- calendar_events：只写「确定性日程」，没有就 []。规则：
  1) 秋招类（仅限「企业校园招聘」）：企业岗位网申截止（kind=deadline）、企业宣讲会/招聘会（有确切日期钟点，kind=event）、企业秋招笔试/面试本身（kind=event，start/end）、企业测评完成截止（kind=deadline）。
  2) 任何「在未来明确时刻开始登记」的事（活动报名开放、选课窗口、预约抢位）：写明日期和钟点 → kind=event，start=开放时刻前 30 分钟，duration_min=30，summary 写「<事项名> 报名开放」。
  3) 学院 / 学校 / 社团 / 比赛 / 项目 / 课程 的报名截止一律不进日历（只有第 2 条的「开放时刻」例外）。
  4) 场地/座位预约确认信（正文含 Library/Facility/Date/Session 或类似字段）→ kind=event：summary "<场所> · <Facility>"，start/end 用邮件里的 Date 和 Session，location "<场所> · <Facility>"，calendar "main"。
  每项格式：{"kind":"event|deadline","summary":"...","start":"YYYY-MM-DD HH:MM","end":"YYYY-MM-DD HH:MM","duration_min":30,"deadline":"YYYY-MM-DD HH:MM","location":"","description":"","calendar":"main|pending|bus"}
  calendar：确定的日程 → main；报名开放提醒 / 未确认报名 → pending；校车 → bus。默认 main。
  时间只能来自邮件原文；邮件没写钟点就不输出该日历事件；不要猜测。"""

QUIET_LOGS = []


def log(msg):
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = "[%s] %s" % (stamp, msg)
    QUIET_LOGS.append(line)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if os.path.getsize(LOG_PATH) > 512 * 1024:
            with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-1000:]
            with open(LOG_PATH, "w", encoding="utf-8") as f:
                f.writelines(lines)
    except Exception:
        pass


def _connect(db_path):
    conn = sqlite3.connect(db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_tables(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS mail_ai("
        "uid INTEGER PRIMARY KEY, model TEXT, category TEXT,"
        " raw_json TEXT, processed_at TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS translations("
        "key TEXT PRIMARY KEY, name TEXT, zh TEXT)")
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
        if cols and "topic" not in cols:
            conn.execute("ALTER TABLE items ADD COLUMN topic TEXT DEFAULT ''")
            conn.commit()
    except Exception:
        pass


def _norm_when(value):
    """把 AI 给的日期时间规整成 'YYYY-MM-DD HH:MM'（只有日期则留日期）；无效返回 ''。"""
    s = (value or "").strip().replace("T", " ")
    if not s:
        return ""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:\s+(\d{1,2}):(\d{2}))?", s)
    if not m:
        return ""
    if m.group(4) is None:
        return "%s-%s-%s" % (m.group(1), m.group(2), m.group(3))
    return "%s-%s-%s %02d:%s" % (m.group(1), m.group(2), m.group(3),
                                 int(m.group(4)), m.group(5))


def _norm_category(value):
    c = (value or "").strip()
    if c in CAT_ALLOWED:
        return c
    if "广告" in c or "推广" in c:
        return "广告"
    if "私人" in c:
        return "私人"
    if "测评" in c or "笔试" in c:
        return "测评/笔试"
    if "确认" in c:
        return "报名确认"
    if "可报" in c:
        return "可报名"
    if "失败" in c or "满" in c:
        return "报名失败"
    return "行政通知"


# ---------------------------------------------------------------- 法图预约
_FIELD_RE = re.compile(
    r"^\s*(Library|Facility\s*Type|Facility|Date|Session)\s*[=:]\s*(.+?)\s*$",
    re.I | re.M,
)


def parse_lawlib(body):
    """解析 Law Library 预约确认邮件正文；不是法图预约返回 None。"""
    text = html.unescape(body or "")
    text = re.sub(r"<br\s*/?>|</p>|</div>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    fields = {}
    for m in _FIELD_RE.finditer(text):
        key = re.sub(r"\s+", " ", m.group(1)).strip().lower()
        fields[key] = re.sub(r"\s+", " ", m.group(2).replace("\xa0", " ")).strip()
    library = fields.get("library", "")
    if not library:
        return None
    facility = fields.get("facility", "")
    raw_date = fields.get("date", "")
    dm = re.search(r"\d{4}-\d{2}-\d{2}", raw_date)
    if not facility or not dm:
        return None
    booking_date = dm.group(0)
    session_raw = fields.get("session", "")
    sm = re.search(r"(\d{1,2}):(\d{2})\s*(?:-|–|—|~|至|to)\s*(\d{1,2}):(\d{2})", session_raw, re.I)
    if not sm:
        return None
    start = "%s %02d:%s" % (booking_date, int(sm.group(1)), sm.group(2))
    end = "%s %02d:%s" % (booking_date, int(sm.group(3)), sm.group(4))
    if end <= start:
        return None
    ftype = fields.get("facility type", "")
    session = "%02d:%s–%02d:%s" % (int(sm.group(1)), sm.group(2),
                                   int(sm.group(3)), sm.group(4))
    return {
        "library": library, "facility": facility, "ftype": ftype, "date": booking_date,
        "session": session, "start": start, "end": end,
    }


def _lawlib_item_and_event(mail, law):
    d = datetime.datetime.strptime(law["date"], "%Y-%m-%d")
    weekday = "一二三四五六日"[d.weekday()]
    when = "%s（周%s）%s" % (law["date"], weekday, law["session"])
    mmdd = law["date"][5:10]
    name = "%s · %s（%s）" % (law["library"], law["facility"], mmdd)
    zh_type = "自习桌" if "study table" in law["ftype"].lower() else (
        "研讨室" if "discussion room" in law["ftype"].lower() else (law["ftype"] or "空间"))
    short_fac = re.sub(r"^(Study Table|Discussion Room)\s+", "", law["facility"], flags=re.I).strip()
    desc = "%s %s %s 的预约确认：%s 使用该%s。" % (
        law["library"], zh_type, short_fac or law["facility"], when, zh_type)
    item = {
        "name": name, "category": "活动", "state": "已预约", "topic": "其他",
        "time": when, "location": "%s · %s" % (law["library"], law["facility"]),
        "reg_deadline": "", "link": "",
        "desc": desc, "desc_original": "", "exam": "",
        "in_calendar": 1, "calendar_note": "已推送 Google 日历（主日程）",
    }
    event = {
        "kind": "event",
        "summary": "%s · %s" % (law["library"], law["facility"]),
        "start": law["start"], "end": law["end"],
        "location": "%s · %s" % (law["library"], law["facility"]),
        "description": desc, "calendar": "main",
    }
    return item, event


# ---------------------------------------------------------------- AI 调用
def _clip_body(body):
    body = (body or "").strip()
    if len(body) <= BODY_CLIP:
        return body
    head = BODY_CLIP - BODY_TAIL
    omitted = len(body) - head - BODY_TAIL
    return (body[:head] + "\n…（中略 %d 字符）…\n" % omitted + body[-BODY_TAIL:])


def _build_user_prompt(batch):
    parts = []
    for m in batch:
        body = _clip_body(m["body"])
        parts.append(
            "==== 邮件 uid=%s ====\n收件时间: %s\n发件人: %s\n主题: %s\n正文:\n%s"
            % (m["uid"], m["dt"] or "", m["frm"] or "", m["subj"] or "", body))
    return "\n\n".join(parts)


def _call_ai(batch):
    data = ai_client.chat_json(
        SYSTEM_PROMPT, _build_user_prompt(batch),
        max_tokens=16000, temperature=0.1)
    results = data.get("results") if isinstance(data, dict) else data
    if not isinstance(results, list):
        raise ValueError("AI 返回里没有 results 数组")
    by_uid = {}
    for r in results:
        if isinstance(r, dict) and str(r.get("uid", "")).strip().isdigit():
            by_uid[int(r["uid"])] = r
    return by_uid


# ---------------------------------------------------------------- 写库
def _upsert_item(conn, day, item):
    name = (item.get("name") or "").strip()
    if not name:
        return 0
    cat = (item.get("category") or "其他").strip()
    if cat not in ITEM_CATS:
        cat = "其他"
    state = (item.get("state") or "").strip()
    if state not in ITEM_STATES:
        state = ""
    link = (item.get("link") or "").strip()
    if not link.lower().startswith("http"):
        link = ""
    desc = (item.get("desc") or "").strip()
    desc_original = (item.get("desc_original") or "").strip()
    exam = (item.get("exam") or "").strip()
    topic = _norm_topic(item.get("topic"))
    time_text = _norm_when_or_text(item.get("time"))
    location = (item.get("location") or "").strip()
    reg_deadline = _norm_when(item.get("reg_deadline"))
    in_cal = int(item.get("in_calendar") or 0)
    cal_note = (item.get("calendar_note") or "")
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    row = conn.execute(
        "SELECT rid FROM items WHERE day_date=? AND lower(trim(name))=lower(trim(?))",
        (day, name)).fetchone()
    if row:
        conn.execute(
            "UPDATE items SET category=?, topic=COALESCE(NULLIF(?, ''), topic),"
            " state=COALESCE(NULLIF(?, ''), state),"
            " time_text=COALESCE(NULLIF(?, ''), time_text),"
            " location=COALESCE(NULLIF(?, ''), location),"
            " reg_deadline=COALESCE(NULLIF(?, ''), reg_deadline),"
            " exam=COALESCE(NULLIF(?, ''), exam),"
            " link=COALESCE(NULLIF(?, ''), link),"
            " desc=COALESCE(NULLIF(?, ''), desc),"
            " desc_original=COALESCE(NULLIF(?, ''), desc_original),"
            " note=COALESCE(NULLIF(note, ''), '[AI]'),"
            " last_seen=? WHERE rid=?",
            (cat, topic, state, time_text, location, reg_deadline, exam, link, desc,
             desc_original, stamp, row["rid"]))
        return 0
    conn.execute(
        "INSERT INTO items(day_date,name,category,topic,org,kind,state,time_text,location,"
        "reg_open,reg_deadline,deadline_label,period,exam,link,desc,desc_original,note,"
        "in_calendar,calendar_note,first_seen,last_seen)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (day, name, cat, topic, "", "", state, time_text, location, "", reg_deadline, "",
         "", exam, link, desc, desc_original, "[AI]", in_cal, cal_note, day, day))
    return 1


def _norm_when_or_text(value):
    """活动时间可能是整段文字（'2026-09-21（周一）14:30–16:30'），保留原文。"""
    s = (value or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2} \d{1,2}:\d{2}$", s):
        return _norm_when(s)
    return s


def _ensure_day(conn, day):
    if not day:
        return
    conn.execute(
        "INSERT OR IGNORE INTO days(date,source,generated_at,mail_range,summary,"
        "alerts_json,calendar_json,sources_json) VALUES(?,?,?,?,?,?,?,?)",
        (day, "ai", datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
         day, "", "[]", "{}", json.dumps(["实时AI处理"], ensure_ascii=False)))


def _norm_calendar_event(ev):
    """校验并规整一个日历事件；不合法返回 None。"""
    if not isinstance(ev, dict):
        return None
    summary = (ev.get("summary") or "").strip()
    if not summary:
        return None
    kind = (ev.get("kind") or "event").strip()
    if kind not in ("event", "deadline"):
        kind = "event"
    cal = (ev.get("calendar") or "main").strip()
    if cal not in ("main", "pending", "bus"):
        cal = "main"
    out = {"kind": kind, "summary": summary, "calendar": cal,
           "location": (ev.get("location") or "").strip(),
           "description": (ev.get("description") or "").strip()}
    if kind == "deadline":
        dl = _norm_when(ev.get("deadline"))
        if not re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", dl):
            return None
        out["deadline"] = dl
        return out
    start = _norm_when(ev.get("start"))
    if not re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", start):
        return None
    end = _norm_when(ev.get("end"))
    if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", end) and end > start:
        out["start"], out["end"] = start, end
    else:
        try:
            dur = int(ev.get("duration_min") or 60)
        except Exception:
            dur = 60
        dur = max(15, min(dur, 24 * 60))
        sdt = datetime.datetime.strptime(start, "%Y-%m-%d %H:%M")
        out["start"] = start
        out["end"] = (sdt + datetime.timedelta(minutes=dur)).strftime("%Y-%m-%d %H:%M")
    return out


def _apply_one(conn, mail, res, events_out, stats):
    uid = mail["uid"]
    day = mail["day"] or datetime.date.today().isoformat()
    category = _norm_category(res.get("category"))
    summary = (res.get("summary") or "").strip()[:2000]
    action = (res.get("action") or "").strip()[:1000]
    deadline = _norm_when(res.get("deadline"))
    event_time = _norm_when(res.get("event_time"))
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    law = parse_lawlib(mail["body"])
    items_in = []
    events_in = []
    if law:
        category = "报名确认"
        li, le = _lawlib_item_and_event(mail, law)
        items_in = [li]
        events_in = [le]
        if not summary:
            summary = "预约确认：%s %s" % (law["facility"], law["session"])
    else:
        if category in ("报名确认", "可报名", "测评/笔试"):
            items_in = res.get("items") if isinstance(res.get("items"), list) else []
        events_in = res.get("calendar_events") if isinstance(res.get("calendar_events"), list) else []

    if category in ("私人", "广告"):
        items_in, events_in = [], []
    stats["by_cat"][category] = stats["by_cat"].get(category, 0) + 1

    conn.execute(
        "UPDATE emails SET summary=?, summary_kind='ai', category=?, action=?,"
        " deadline=?, event_time=?, summary_at=? WHERE uid=?",
        (summary, category, action, deadline, event_time, stamp, uid))
    conn.execute(
        "INSERT OR REPLACE INTO mail_ai(uid, model, category, raw_json, processed_at)"
        " VALUES(?,?,?,?,?)",
        (uid, ai_client.load_config().get("model") or "deepseek-chat", category,
         json.dumps(res, ensure_ascii=False), stamp))

    if items_in:
        _ensure_day(conn, day)
        for it in items_in:
            if isinstance(it, dict):
                stats["items"] += _upsert_item(conn, day, it)
                nm = (it.get("name") or "").strip()
                if nm:
                    stats["item_names"].append(nm)
                if it.get("desc") and it.get("name"):
                    key = (it.get("name") or "").strip().lower()
                    conn.execute(
                        "INSERT OR IGNORE INTO translations(key,name,zh) VALUES(?,?,?)",
                        (key, (it.get("name") or "").strip(), (it.get("desc") or "").strip()))

    for ev in events_in:
        nev = _norm_calendar_event(ev)
        if nev:
            events_out.append(nev)

    if category == "广告":
        stats["ads"] += 1
    elif category == "私人":
        stats["private"] += 1


def _push_calendar(events, dry_run=False):
    if not events:
        return ""
    from . import calsync
    spec = {"gen_date": datetime.date.today().isoformat(),
            "default_calendar": "main", "events": events}
    fd, path = tempfile.mkstemp(prefix="mail_ai_cal_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(spec, f, ensure_ascii=False, indent=2)
        try:
            data = calsync.push_spec_file(path, dry_run=dry_run)
        except Exception as exc:
            return "推送异常: %s" % exc
        if data.get("ok"):
            if dry_run:
                return "dry-run: %d 条待推送" % len(data.get("events") or [])
            acted = [r for r in data.get("events", [])
                     if r.get("action") in ("inserted", "updated", "moved")]
            return "推送 %d 条（新增/更新 %d）" % (len(events), len(acted))
        return "推送失败: %s" % (data.get("error") or data.get("raw") or "")
    finally:
        try:
            os.remove(path)
        except Exception:
            pass



def _rebuild_html():
    try:
        from . import report as _report
        _report.main(["--rebuild", "--no-open"])
        return True
    except Exception as exc:
        log("重建日报失败: %s" % exc)
        return False



def _notify_done(stats):
    """右下角弹一张不抢焦点的卡片：本次处理了什么、加了什么条目和日历事件。"""
    if os.name != "nt":
        return
    ps1 = appcfg.asset_path("assets", "notify-mail.ps1")
    if not os.path.exists(ps1):
        return
    by = stats.get("by_cat") or {}
    main_cats = [k for k in ("报名确认", "可报名", "测评/笔试", "报名失败", "行政通知")
                 if by.get(k)]
    line1 = "处理 %d 封新邮件" % stats.get("processed", 0)
    if main_cats:
        line1 += "：" + " · ".join("%s %d" % (k, by[k]) for k in main_cats)
    noise = []
    if by.get("广告"):
        noise.append("广告 %d" % by["广告"])
    if by.get("私人"):
        noise.append("私人 %d" % by["私人"])
    if noise:
        line1 += "（%s 已忽略）" % "、".join(noise)
    lines = [line1]

    names = []
    for n in stats.get("item_names") or []:
        if n and n not in names:
            names.append(n)
    if names:
        lines.append("新增条目：" + "；".join(names[:3])
                     + (" 等 %d 项" % len(names) if len(names) > 3 else ""))
    evs = stats.get("events_list") or []
    if evs:
        show = []
        for e in evs[:3]:
            when = (e.get("when") or "").replace("T", " ")
            show.append("%s（%s）" % (e["summary"], when) if when else e["summary"])
        lines.append("已加入 Google 日历：" + "；".join(show)
                     + (" 等 %d 条" % len(evs) if len(evs) > 3 else ""))
    if not names and not evs:
        lines.append("没有新增日程条目或日历事件")

    payload = {
        "title": "日程已更新 · %s" % datetime.datetime.now().strftime("%H:%M"),
        "body": "\n".join(lines),
        "seconds": 9,
        "link": appcfg.html_path(),
    }
    fd, path = tempfile.mkstemp(prefix="mail_notify_", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(["powershell.exe", "-NoProfile", "-File", ps1, path],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=flags)


def process_pending(db_path=DB_PATH, uids=None, push_calendar=True, dry_run=False,
                    rebuild=True, batch_size=BATCH_SIZE):
    """处理 emails 表里 summary_kind='pending' 的邮件（或 uids 指定的邮件）。

    返回统计 dict。API 失败的批次保持 pending，留给下次重试。
    """
    stats = {"total": 0, "processed": 0, "items": 0, "events": 0,
             "ads": 0, "private": 0, "pending_left": 0, "errors": [],
             "calendar": "", "rebuilt": False,
             "by_cat": {}, "item_names": [], "events_list": []}
    conn = _connect(db_path)
    try:
        _ensure_tables(conn)
        if uids:
            marks = ",".join("?" * len(uids))
            conn.execute("UPDATE emails SET summary_kind='pending' WHERE uid IN (%s)" % marks,
                         list(uids))
            conn.commit()
            rows = conn.execute(
                "SELECT uid, dt, day, frm, subj, body FROM emails WHERE uid IN (%s)"
                " ORDER BY dt" % marks, list(uids)).fetchall()
        else:
            rows = conn.execute(
                "SELECT uid, dt, day, frm, subj, body FROM emails"
                " WHERE summary_kind='pending' ORDER BY dt").fetchall()
        mails = [dict(r) for r in rows]
        stats["total"] = len(mails)
        if not mails:
            stats["pending_left"] = 0
            return stats

        events_out = []
        for i in range(0, len(mails), batch_size):
            batch = mails[i:i + batch_size]
            try:
                by_uid = _call_ai(batch)
            except Exception as exc:
                msg = "AI 处理失败（%d 封留待重试）: %s" % (len(batch), exc)
                stats["errors"].append(msg)
                log(msg)
                continue
            for m in batch:
                res = by_uid.get(m["uid"])
                if not res:
                    stats["errors"].append("uid=%s 不在 AI 返回结果里" % m["uid"])
                    continue
                try:
                    _apply_one(conn, m, res, events_out, stats)
                    stats["processed"] += 1
                except Exception as exc:
                    stats["errors"].append("uid=%s 写库失败: %s" % (m["uid"], exc))
                    log("uid=%s 写库失败: %s" % (m["uid"], exc))
            conn.commit()
            log("本批处理 %d 封（累计 %d/%d）" % (len(batch), stats["processed"], stats["total"]))

        events_future = [e for e in events_out if _is_future(e)]
        dropped = len(events_out) - len(events_future)
        if dropped:
            log("丢弃 %d 条已过期的日历事件" % dropped)
        events_out = events_future
        stats["events"] = len(events_out)
        stats["events_list"] = [
            {"summary": e.get("summary"), "when": e.get("start") or e.get("deadline") or "",
             "calendar": e.get("calendar") or "main"} for e in events_out]
        if events_out and push_calendar:
            try:
                stats["calendar"] = _push_calendar(events_out, dry_run=dry_run)
            except Exception as exc:
                stats["calendar"] = "推送异常: %s" % exc
            log("Google 日历: " + stats["calendar"])
        if stats["processed"] and rebuild and not dry_run:
            try:
                stats["rebuilt"] = _rebuild_html()
            except Exception as exc:
                log("重建日报失败: %s" % exc)
        stats["pending_left"] = conn.execute(
            "SELECT COUNT(*) FROM emails WHERE summary_kind='pending'").fetchone()[0]
        log("完成：处理 %d/%d 封，新增条目 %d，日历事件 %d，广告 %d，私人 %d%s"
            % (stats["processed"], stats["total"], stats["items"], stats["events"],
               stats["ads"], stats["private"],
               ("，待重试 %d" % stats["pending_left"]) if stats["pending_left"] else ""))
        if stats["processed"] and not dry_run:
            try:
                _notify_done(stats)
            except Exception as exc:
                log("弹窗通知失败: %s" % exc)
        return stats
    finally:
        conn.close()


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="处理 pending 新邮件：AI 分析 → 写库 → 推日历 → 重建日报")
    ap.add_argument("--uids", default="", help="只处理这些 uid（逗号分隔，强制重新处理）")
    ap.add_argument("--dry-run", action="store_true", help="日历只 dry-run，不重建")
    ap.add_argument("--no-calendar", action="store_true")
    ap.add_argument("--no-rebuild", action="store_true")
    ap.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    args = ap.parse_args()
    uids = [int(x) for x in re.findall(r"\d+", args.uids)]
    stats = process_pending(uids=uids or None,
                            push_calendar=not args.no_calendar,
                            dry_run=args.dry_run,
                            rebuild=not args.no_rebuild,
                            batch_size=args.batch_size)
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
