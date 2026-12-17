#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""累积式每日日程日报：维护一份数据仓，重建单个 HTML 瀑布流。

用法：
    # 每天（定时任务）：把今天的内容并入数据仓，重建 HTML
    python build_report.py --in <当天内容.json>

    # 一次性回填：解析 邮件预览\\摘要-*.md 里的全部历史
    python build_report.py --backfill

    # 只重建 HTML（数据仓已存在）
    python build_report.py --rebuild

    # 组合：先回填再并入今天
    python build_report.py --backfill --in <当天内容.json>

产物：
    数据库  <数据目录>/schedule.db
    网页    <数据目录>/report.html   ← 只需要看这一个
"""

import argparse
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime

try:
    from . import config as _appcfg
except Exception:  # pragma: no cover
    import config as _appcfg  # type: ignore

DEFAULT_DIR = _appcfg.data_dir()
DEFAULT_HTML_DIR = _appcfg.data_dir()
DEFAULT_SUMMARIES = _appcfg.summaries_dir()
DB_NAME = _appcfg.db_name()
OUTPUT_NAME = _appcfg.report_name()
LEGACY_STORE_NAME = "日报数据.json"
LEGACY_TRANSLATION_NAME = "日报翻译.json"
DEFAULT_LEDGER = _appcfg.ledger_path()

WEEKDAYS = "一二三四五六日"
CATEGORY_ORDER = ["活动", "岗位", "秋招", "福利", "其他"]
CATEGORY_CLASS = {
    "活动": "career",
    "岗位": "career",
    "秋招": "exam",
    "福利": "event",
    "其他": "bus",
}
ALERT_LEVELS = {"hot", "warm", "info"}
SECTION_STATE = {"✅": "已报名", "🆕": "可报名", "📝": "限时完成"}

ACTIVITY_KW = re.compile(
    r"宣讲会|Campus Talk|\bTalk\b|Workshop|工作坊|Training|讲座|Lecture|Seminar|"
    r"Webinar|Career Fair|招聘会|\bFair\b|Open House|Information Session|Info Session|"
    r"Briefing|Town Hall|Company Visit|Club Visit|\bVisit\b|Luncheon|Tea Party|Mixer|"
    r"Networking|Congregation|Ceremony|Gathering|\bCamp\b|Competition|比赛|Forum|Panel|"
    r"Sharing|Series|Day\b|Chat|Coaching|Consultation|Advising|Clinic|Bootcamp",
    re.I,
)
JOB_KW = re.compile(
    r"校园招聘|校招|招聘正式启动|网申|Intern|实习|管培|Management Trainee|Graduate|"
    r"Programme|Ambassador|Committee|Recruitment|Recruit|Hiring|岗位|招募|Application|"
    r"申请|Fellowship|Scholarship|招聘|助理|经理|Assistant|Analyst|Associate|Officer|"
    r"Specialist|Consultant|Advisor|Trainee",
    re.I,
)
BENEFIT_KW = re.compile(r"Subscription|订阅|Premium|会员|免费|Licence|License", re.I)

KIND_RULES = [
    (r"宣讲会|Campus Talk", "宣讲会"),
    (r"Workshop|工作坊", "工作坊"),
    (r"Career Fair|招聘会|Open House|\bFair\b", "招聘会"),
    (r"Company Visit|Club Visit|\bVisit\b|参观", "参观 / 拜访"),
    (r"Briefing|Information Session|Info Session|Town Hall|说明会", "说明会"),
    (r"Lecture|Talk|讲座|Seminar|Panel|Forum|分享", "讲座 / 分享"),
    (r"Luncheon|Tea Party|Mixer|Networking|Gathering|交流", "交流活动"),
    (r"Congregation|Ceremony", "典礼"),
    (r"Competition|比赛", "比赛"),
    (r"Training", "培训"),
    (r"Recruitment|Recruit|招聘|校招|网申|Intern|实习|招募", "招聘 / 项目"),
    (r"Subscription|订阅|Premium|会员", "福利订阅"),
]


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def esc(value):
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def multiline(value):
    return esc(value).replace("\r\n", "\n").replace("\n", "<br>")


def http_url(value):
    value = (value or "").strip()
    if re.match(r"^https?://", value, re.IGNORECASE):
        return value
    return ""


def date_label(value):
    try:
        dt = datetime.strptime(str(value), "%Y-%m-%d")
    except (TypeError, ValueError):
        return str(value or "")
    return "%d年%d月%d日 · 周%s" % (dt.year, dt.month, dt.day, WEEKDAYS[dt.weekday()])


def short_date(value):
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", str(value or ""))
    if not m:
        return str(value or "")
    return "%s-%s" % (m.group(2), m.group(3))


def infer_category(name, section):
    if section == "📝":
        return "秋招"
    if BENEFIT_KW.search(name or ""):
        return "福利"
    if ACTIVITY_KW.search(name or ""):
        return "活动"
    if JOB_KW.search(name or ""):
        return "岗位"
    if section == "✅":
        return "活动"
    return "其他"


def infer_kind(name):
    for pattern, label in KIND_RULES:
        if re.search(pattern, name or "", re.I):
            return label
    return ""


def infer_org(name):
    if "·" in (name or ""):
        left = name.split("·", 1)[0].strip()
        if 0 < len(left) <= 24:
            return left
    return ""


def norm_key(name):
    s = (name or "").strip()
    s = re.sub(r"^\s*[（(]\s*updated\s*[)）]\s*", "", s, flags=re.I)
    s = re.sub(r"\s*[（(]\s*last call\s*[)）]\s*$", "", s, flags=re.I)
    s = re.sub(r"\s+", "", s)
    return s.lower()


STOPWORDS = {"the", "a", "an", "of", "and", "for", "to", "at", "in", "on", "with", "by", "from", "session"}


def cluster_key(name):
    """英文名按词袋归一：同样一组词、只是顺序或标点不同，视为同一件事。"""
    tokens = re.findall(r"[a-z0-9]+", (name or "").lower())
    tokens = [t for t in tokens if t not in STOPWORDS]
    if len(tokens) < 3:
        return ""
    return " ".join(sorted(tokens))


def due_date(item, day_date):
    text = " ".join(
        str(item.get(k) or "")
        for k in ("time", "reg_open", "reg_deadline", "period")
    )
    dates = re.findall(r"(20\d{2})-(\d{2})-(\d{2})", text)
    if dates:
        return max("%s-%s-%s" % (a, b, c) for a, b, c in dates)
    return str(day_date or "")


def today_str():
    return datetime.now().strftime("%Y-%m-%d")


def has_cjk(text):
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def translation_key(name, desc):
    return hashlib.sha1(
        ((name or "").strip() + "|" + (desc or "").strip()).encode("utf-8")
    ).hexdigest()


def load_translations(path):
    if not os.path.exists(path):
        return {}, []
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, dict):
            return {}, ["翻译缓存结构不正确，已忽略"]
        return {k: v for k, v in entries.items() if isinstance(v, dict)}, []
    except Exception as exc:  # noqa: BLE001
        return {}, ["翻译缓存读取失败（%s），英文介绍将被隐藏" % exc]


def lookup_translation(translations, name, source):
    if not source:
        return None
    record = translations.get(translation_key(name, source))
    if not record:
        record = translations.get(
            "desc:" + hashlib.sha1(source.encode("utf-8")).hexdigest()
        )
    if record and str(record.get("zh") or "").strip():
        return str(record["zh"]).strip()
    return None


def retranslate_db(conn, translations):
    """库里之前因为缺中文而隐藏的英文介绍，补上翻译后重新填回。"""
    updated = 0
    rows = conn.execute(
        "SELECT rid,name,desc,desc_original FROM items WHERE desc_original!=''"
    ).fetchall()
    for row in rows:
        desc = row["desc"] or ""
        if desc and has_cjk(desc):
            continue
        zh = lookup_translation(translations, row["name"] or "", row["desc_original"] or "")
        if zh:
            conn.execute("UPDATE items SET desc=? WHERE rid=?", (zh, row["rid"]))
            updated += 1
    if updated:
        conn.commit()
    return updated


def apply_translations(days, translations):
    """把英文邮件摘要换成中文摘要；找不到中文就隐藏英文原文。"""
    applied = hidden = 0
    for day in days:
        for item in day.get("items") or []:
            desc = str(item.get("desc") or "").strip()
            if desc and has_cjk(desc):
                continue
            orig = str(item.get("desc_original") or "").strip()
            source = desc or orig
            if not source:
                continue
            record = translations.get(translation_key(item.get("name", ""), source))
            if not record:
                record = translations.get(
                    "desc:" + hashlib.sha1(source.encode("utf-8")).hexdigest()
                )
            if record and str(record.get("zh") or "").strip():
                if not orig:
                    item["desc_original"] = source
                item["desc"] = str(record["zh"]).strip()
                applied += 1
            elif desc and not has_cjk(desc):
                item["desc_original"] = desc
                item["desc"] = ""
                hidden += 1
    return applied, hidden


# --------------------------------------------------------------------------
# 统一数据库（SQLite）
# --------------------------------------------------------------------------
ITEM_COLUMNS = (
    "name", "category", "org", "kind", "state", "time_text", "location",
    "reg_open", "reg_deadline", "deadline_label", "period", "exam", "link",
    "desc", "desc_original", "note", "in_calendar", "calendar_note",
    "first_seen", "last_seen",
)


def connect_db(path):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta(
          key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS days(
          date TEXT PRIMARY KEY, source TEXT, generated_at TEXT, mail_range TEXT,
          summary TEXT, alerts_json TEXT, calendar_json TEXT, sources_json TEXT);
        CREATE TABLE IF NOT EXISTS items(
          rid INTEGER PRIMARY KEY AUTOINCREMENT, day_date TEXT NOT NULL,
          name TEXT, category TEXT, org TEXT, kind TEXT, state TEXT,
          time_text TEXT, location TEXT, reg_open TEXT, reg_deadline TEXT,
          deadline_label TEXT, period TEXT, exam TEXT, link TEXT,
          desc TEXT, desc_original TEXT, note TEXT,
          in_calendar INTEGER DEFAULT 0, calendar_note TEXT,
          first_seen TEXT, last_seen TEXT);
        CREATE INDEX IF NOT EXISTS idx_items_day ON items(day_date);
        CREATE INDEX IF NOT EXISTS idx_items_name ON items(name);
        CREATE INDEX IF NOT EXISTS idx_items_deadline ON items(reg_deadline);
        CREATE TABLE IF NOT EXISTS translations(
          key TEXT PRIMARY KEY, name TEXT, zh TEXT);
        CREATE TABLE IF NOT EXISTS calendar_events(
          uid TEXT PRIMARY KEY, summary TEXT, start TEXT, end TEXT,
          location TEXT, note TEXT, rrule TEXT, added TEXT,
          source TEXT DEFAULT 'ledger');
        CREATE INDEX IF NOT EXISTS idx_cal_start ON calendar_events(start);
        """
    )
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
        if cols and "topic" not in cols:
            conn.execute("ALTER TABLE items ADD COLUMN topic TEXT DEFAULT ''")
    except Exception:
        pass
    conn.commit()


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn, key, value):
    conn.execute(
        "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )
    conn.commit()


def db_translations(conn):
    return {
        row["key"]: {"name": row["name"] or "", "zh": row["zh"] or ""}
        for row in conn.execute("SELECT key,name,zh FROM translations")
    }


def save_translations(conn, entries):
    rows = [
        (key, str((value or {}).get("name") or ""), str((value or {}).get("zh") or ""))
        for key, value in (entries or {}).items()
        if key and (value or {}).get("zh")
    ]
    if rows:
        conn.executemany(
            "INSERT OR IGNORE INTO translations(key,name,zh) VALUES(?,?,?)", rows
        )
        conn.commit()


def load_json_translations(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        entries = data.get("entries") if isinstance(data, dict) else None
        return entries if isinstance(entries, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def import_legacy(conn, out_dir):
    """一次性导入旧的 JSON 数据仓和翻译缓存，幂等。"""
    warnings = []
    trans_path = os.path.join(out_dir, LEGACY_TRANSLATION_NAME)
    if (
        conn.execute("SELECT COUNT(*) FROM translations").fetchone()[0] == 0
        and os.path.exists(trans_path)
    ):
        save_translations(conn, load_json_translations(trans_path))

    store_path = os.path.join(out_dir, LEGACY_STORE_NAME)
    if (
        get_meta(conn, "legacy_imported") is None
        and conn.execute("SELECT COUNT(*) FROM days").fetchone()[0] == 0
        and os.path.exists(store_path)
    ):
        try:
            with open(store_path, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            trans = db_translations(conn)
            count = 0
            for raw_day in data.get("days") or []:
                day = normalize_day(raw_day)
                apply_translations([day], trans)
                insert_day(conn, day)
                count += 1
            set_meta(conn, "legacy_imported", datetime.now().strftime("%Y-%m-%d %H:%M"))
            warnings.append("已把旧的日报数据仓导入数据库（%d 天）" % count)
        except Exception as exc:  # noqa: BLE001
            warnings.append("旧数据仓导入失败（%s），将按空库继续" % exc)
    return warnings


def _item_values(day_date, item):
    return (
        day_date,
        str(item.get("name") or ""),
        str(item.get("category") or ""),
        str(item.get("org") or ""),
        str(item.get("kind") or ""),
        str(item.get("state") or ""),
        str(item.get("time") or ""),
        str(item.get("location") or ""),
        str(item.get("reg_open") or ""),
        str(item.get("reg_deadline") or ""),
        str(item.get("deadline_label") or ""),
        str(item.get("period") or ""),
        str(item.get("exam") or ""),
        str(item.get("link") or ""),
        str(item.get("desc") or ""),
        str(item.get("desc_original") or ""),
        str(item.get("note") or ""),
        1 if item.get("in_calendar") else 0,
        str(item.get("calendar_note") or ""),
        str(item.get("first_seen") or day_date),
        str(item.get("last_seen") or day_date),
    )


def insert_day(conn, day):
    date = day["date"]
    conn.execute("DELETE FROM items WHERE day_date=?", (date,))
    conn.execute("DELETE FROM days WHERE date=?", (date,))
    conn.execute(
        "INSERT INTO days(date,source,generated_at,mail_range,summary,alerts_json,calendar_json,sources_json)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (
            date,
            day.get("source") or "daily",
            day.get("generated_at") or "",
            day.get("mail_range") or "",
            day.get("summary") or "",
            json.dumps(day.get("alerts") or [], ensure_ascii=False),
            json.dumps(day.get("calendar") or {}, ensure_ascii=False),
            json.dumps(day.get("sources") or [], ensure_ascii=False),
        ),
    )
    conn.executemany(
        "INSERT INTO items(day_date,%s) VALUES(?,%s)"
        % (",".join(ITEM_COLUMNS), ",".join(["?"] * len(ITEM_COLUMNS))),
        [_item_values(date, item) for item in (day.get("items") or [])],
    )
    conn.commit()


def replace_day(conn, day, translations):
    day = dict(day)
    day["items"] = [dict(item) for item in (day.get("items") or [])]
    applied, hidden = apply_translations([day], translations)
    insert_day(conn, day)
    return applied, hidden


def delete_days_by_source(conn, source):
    old_dates = [
        row["date"]
        for row in conn.execute("SELECT date FROM days WHERE source=?", (source,))
    ]
    for date in old_dates:
        conn.execute("DELETE FROM items WHERE day_date=?", (date,))
    conn.execute("DELETE FROM days WHERE source=?", (source,))
    conn.commit()
    return len(old_dates)


def _row_to_item(row):
    item = {
        "name": row["name"],
        "category": row["category"],
        "topic": (row["topic"] if "topic" in row.keys() else "") or "",
        "org": row["org"],
        "kind": row["kind"],
        "state": row["state"],
        "time": row["time_text"],
        "location": row["location"],
        "reg_open": row["reg_open"],
        "reg_deadline": row["reg_deadline"],
        "deadline_label": row["deadline_label"],
        "period": row["period"],
        "exam": row["exam"],
        "link": row["link"],
        "desc": row["desc"],
        "desc_original": row["desc_original"],
        "note": row["note"],
        "in_calendar": bool(row["in_calendar"]),
        "calendar_note": row["calendar_note"],
        "first_seen": row["first_seen"],
        "last_seen": row["last_seen"],
    }
    return item


def load_days(conn):
    items_by_day = defaultdict(list)
    for row in conn.execute("SELECT * FROM items ORDER BY rid"):
        items_by_day[row["day_date"]].append(_row_to_item(row))
    days = []
    for row in conn.execute("SELECT * FROM days ORDER BY date DESC"):
        try:
            alerts = json.loads(row["alerts_json"] or "[]")
        except json.JSONDecodeError:
            alerts = []
        try:
            calendar = json.loads(row["calendar_json"] or "{}")
        except json.JSONDecodeError:
            calendar = {}
        try:
            sources = json.loads(row["sources_json"] or "[]")
        except json.JSONDecodeError:
            sources = []
        days.append(
            {
                "date": row["date"],
                "source": row["source"],
                "generated_at": row["generated_at"],
                "mail_range": row["mail_range"],
                "summary": row["summary"],
                "alerts": alerts if isinstance(alerts, list) else [],
                "items": items_by_day.get(row["date"], []),
                "calendar": calendar if isinstance(calendar, dict) else {},
                "sources": sources if isinstance(sources, list) else [],
            }
        )
    return days


def sync_ledger(conn, path):
    if not path or not os.path.exists(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except Exception:  # noqa: BLE001
        return 0
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        return 0
    rows = [
        (
            str(e.get("uid") or ""),
            str(e.get("title") or ""),
            str(e.get("start") or ""),
            str(e.get("end") or ""),
            str(e.get("location") or ""),
            str(e.get("note") or ""),
            str(e.get("rrule") or ""),
            str(e.get("added") or ""),
        )
        for e in events
        if isinstance(e, dict) and e.get("uid")
    ]
    conn.executemany(
        "INSERT INTO calendar_events(uid,summary,start,end,location,note,rrule,added,source)"
        " VALUES(?,?,?,?,?,?,?,?,'ledger')"
        " ON CONFLICT(uid) DO UPDATE SET summary=excluded.summary,start=excluded.start,"
        " end=excluded.end,location=excluded.location,note=excluded.note,"
        " rrule=excluded.rrule,added=excluded.added",
        rows,
    )
    conn.commit()
    return len(rows)


def archive_legacy(conn, out_dir):
    """数据库已经承接数据后，把旧的 JSON 数据仓挪进 _archive 子目录。"""
    if conn.execute("SELECT COUNT(*) FROM days").fetchone()[0] == 0:
        return ""
    existing = [
        os.path.join(out_dir, name)
        for name in (LEGACY_STORE_NAME, LEGACY_TRANSLATION_NAME)
        if os.path.exists(os.path.join(out_dir, name))
    ]
    if not existing:
        return ""
    import shutil

    archive_dir = os.path.join(out_dir, "_archive", datetime.now().strftime("%Y%m%d"))
    os.makedirs(archive_dir, exist_ok=True)
    for path in existing:
        shutil.move(path, os.path.join(archive_dir, os.path.basename(path)))
    return archive_dir


def normalize_item(item):
    if not isinstance(item, dict):
        return None
    name = str(item.get("name") or item.get("summary") or "").strip()
    if not name:
        return None
    category = item.get("category")
    if category not in CATEGORY_ORDER:
        category = infer_category(name, "")
    clean = {
        "name": name,
        "category": category,
        "topic": str(item.get("topic") or "").strip(),
        "org": str(item.get("org") or infer_org(name)).strip(),
        "kind": str(item.get("kind") or infer_kind(name)).strip(),
        "state": str(item.get("state") or SECTION_STATE.get(item.get("section"), "")).strip(),
        "time": str(item.get("time") or "").strip(),
        "location": str(item.get("location") or "").strip(),
        "reg_open": str(item.get("reg_open") or "").strip(),
        "reg_deadline": str(item.get("reg_deadline") or "").strip(),
        "deadline_label": str(item.get("deadline_label") or "报名截止").strip(),
        "period": str(item.get("period") or "").strip(),
        "exam": str(item.get("exam") or "").strip(),
        "link": http_url(item.get("link")),
        "desc": str(item.get("desc") or "").strip(),
        "desc_original": str(item.get("desc_original") or "").strip(),
        "note": str(item.get("note") or "").strip(),
        "in_calendar": bool(item.get("in_calendar")),
        "calendar_note": str(item.get("calendar_note") or "").strip(),
        "first_seen": str(item.get("first_seen") or "").strip(),
        "last_seen": str(item.get("last_seen") or "").strip(),
    }
    return clean


def normalize_day(data):
    date = str(data.get("date") or "").strip()
    if not date:
        date = today_str()
    alerts = data.get("alerts") if isinstance(data.get("alerts"), list) else []
    raw_items = data.get("items") if isinstance(data.get("items"), list) else []
    items = [x for x in (normalize_item(i) for i in raw_items) if x]
    for item in items:
        item.setdefault("first_seen", date)
        item.setdefault("last_seen", date)
        item["first_seen"] = item["first_seen"] or date
        item["last_seen"] = item["last_seen"] or date
    calendar = data.get("calendar") if isinstance(data.get("calendar"), dict) else {}
    return {
        "date": date,
        "source": str(data.get("source") or "daily"),
        "generated_at": str(data.get("generated_at") or datetime.now().strftime("%Y-%m-%d %H:%M")),
        "mail_range": str(data.get("mail_range") or "").strip(),
        "summary": str(data.get("summary") or "").strip(),
        "alerts": [a for a in alerts if isinstance(a, dict)],
        "items": items,
        "calendar": calendar,
        "sources": [str(s) for s in (data.get("sources") or []) if s],
    }


# --------------------------------------------------------------------------
# 历史摘要回填
# --------------------------------------------------------------------------
DAY_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})（周[一二三四五六日]）")
SEC_RE = re.compile(r"^###\s+(✅|🆕|📝)")
ENTRY_RE = re.compile(r"^\*\*(.+?)\*\*\s*(?:—\s*(.+))?$")
FIELD_RE = re.compile(r"^- (.+)$")


def clean_field_value(value):
    value = value.replace("**", "").strip()
    value = re.sub(r"^[\s：:]+", "", value)
    return value.strip()


def parse_summary_file(path):
    text = open(path, "r", encoding="utf-8-sig").read()
    cut = text.find("## 附录：原始邮件")
    body = text[:cut] if cut >= 0 else text

    days = defaultdict(list)
    cur_date = None
    cur_sec = None
    cur_entry = None

    for raw in body.splitlines():
        line = raw.rstrip()
        m = DAY_RE.match(line)
        if m:
            cur_date = m.group(1)
            cur_sec = None
            cur_entry = None
            continue
        if line.startswith("# "):
            continue
        m = SEC_RE.match(line)
        if m and cur_date:
            cur_sec = m.group(1)
            cur_entry = None
            continue
        if cur_date is None or cur_sec is None:
            continue
        if line.strip() in ("", "—", "-", "---"):
            continue
        m = ENTRY_RE.match(line)
        if m and not line.startswith("- "):
            cur_entry = {
                "section": cur_sec,
                "name": m.group(1).strip(),
                "fields": [],
                "warnings": [],
            }
            days[cur_date].append(cur_entry)
            continue
        m = FIELD_RE.match(line)
        if m and cur_entry is not None:
            payload = m.group(1).strip()
            fm = re.match(r"^(.+?)[：:]\s*(.*)$", payload)
            if fm:
                label = clean_field_value(fm.group(1))
                value = fm.group(2).strip()
            else:
                label, value = payload, ""
            cur_entry["fields"].append((label, value))
            continue
        if cur_entry is not None:
            if line.startswith("⚠️"):
                cur_entry["warnings"].append(line.strip())
            elif cur_entry["fields"]:
                label, value = cur_entry["fields"][-1]
                cur_entry["fields"][-1] = (label, (value + " " + line.strip()).strip())
    return dict(days)


def parse_appendix(path):
    text = open(path, "r", encoding="utf-8-sig").read()
    idx = text.find("## 附录：原始邮件")
    if idx < 0:
        return []
    chunks = re.split(r"^--- \[\d+\] ---\s*$", text[idx:], flags=re.M)[1:]
    emails = []
    for chunk in chunks:
        sm = re.search(r"^主题:\s*(.+)$", chunk, flags=re.M)
        if not sm:
            continue
        bm = re.search(r"^正文:\s*\r?\n([\s\S]*)$", chunk, flags=re.M)
        emails.append({"subject": sm.group(1).strip(), "body": bm.group(1) if bm else ""})
    return emails


def clean_excerpt(body):
    text = html.unescape(body or "")
    text = re.sub(r"\[cid:[^\]]+\]", " ", text)
    text = re.sub(r"<(?:mailto|https?):[^>]+>", " ", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if re.match(r"^(dear|hi|hello)\b", low):
            continue
        if any(
            k in low
            for k in (
                "problems with how this message",
                "view it in a web browser",
                "this message is displayed",
                "please register for the available",
                "you may visit our career portal",
                "latest career fairs",
                "unsubscribe",
            )
        ):
            continue
        if low in (
            "exclusive for you",
            "exclusive for masters' student",
            "exclusive for masters’ student",
            "exclusive for the programme",
        ):
            continue
        if low.startswith("message from hku business school"):
            line = re.sub(r"^message from HKU Business School[:：]?\s*", "", line, flags=re.I)
            if not line:
                continue
        if re.match(r"^(best|kind|warm)( regards| wishes)?[,!]?$", low):
            continue
        lines.append(line)
    text = re.sub(r"\s+", " ", " ".join(lines)).strip()
    sentences = re.split(r"(?<=[.!?。！？])\s+", text)
    kept = []
    for sentence in sentences:
        low = sentence.lower()
        if len(sentence) < 30:
            continue
        if any(
            k in low
            for k in (
                "unsubscribe",
                "privacy policy",
                "all rights reserved",
                "confidential",
                "if you have any enquiries",
                "friendly reminder",
                "click here",
                "web browser",
                "&nbsp;",
            )
        ):
            continue
        kept.append(sentence.strip())
        if sum(len(x) for x in kept) >= 220:
            break
    out = " ".join(kept).strip()
    if len(out) > 300:
        cut = out[:300]
        idx = max(cut.rfind("."), cut.rfind("。"), cut.rfind("!"), cut.rfind("?"))
        if idx >= 120:
            cut = cut[: idx + 1]
        else:
            space = cut.rfind(" ")
            cut = cut[:space] if space >= 120 else cut
        out = cut.rstrip(" ,;，；")
        if not out.endswith((".", "。", "!", "?", "！", "？", "…")):
            out += "…"
    return out if len(out) >= 45 else ""


def name_tokens(text):
    return set(w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9&+.'\-]{2,}", text or ""))


def match_email(name, emails):
    nt = name_tokens(name)
    low_name = (name or "").lower()
    best, best_score = None, 0
    for email in emails:
        subject = email.get("subject") or ""
        low_sub = subject.lower()
        score = 0
        if low_name and low_name in low_sub:
            score = 3
        else:
            st = name_tokens(subject)
            if nt and st and len(nt & st) / len(nt) >= 0.6:
                score = 2
        if score > best_score:
            best, best_score = email, score
    return best, best_score


def make_item_from_entry(entry, emails, day_date):
    section = entry["section"]
    name = entry["name"].strip()
    fields = entry["fields"]
    item = {
        "name": name,
        "category": infer_category(name, section),
        "org": infer_org(name),
        "kind": infer_kind(name),
        "state": SECTION_STATE.get(section, ""),
        "time": "",
        "location": "",
        "reg_open": "",
        "reg_deadline": "",
        "deadline_label": "报名截止",
        "period": "",
        "exam": "",
        "link": "",
        "desc": "",
        "note": "",
        "in_calendar": False,
        "calendar_note": "",
        "first_seen": day_date,
        "last_seen": day_date,
    }
    extras = []
    for label, value in fields:
        label = clean_field_value(label)
        if not label:
            if value:
                extras.append(value)
            continue
        value = value.replace("**", "").strip()
        if label == "时间":
            item["time"] = value
        elif label == "地点":
            item["location"] = value
        elif label == "开始报名":
            item["reg_open"] = value
        elif label in ("报名截止", "完成截止"):
            m = re.match(
                r"^(20\d{2}-\d{2}-\d{2}（周[一二三四五六日]）"
                r"(?:\s*\d{1,2}:\d{2}(?:\s*[–\-~至]\s*\d{1,2}:\d{2})?)?)",
                value,
            )
            if m:
                rest = value[m.end():].strip(" ;；,，")
                value = m.group(1).strip()
                if rest:
                    item["note"] = (item["note"] + "；" + rest).strip("；")
            item["reg_deadline"] = value
            item["deadline_label"] = "报名截止" if label == "报名截止" else "完成截止"
        elif label in ("报名", "入口"):
            if not item["link"]:
                item["link"] = http_url(value)
            elif value:
                extras.append(value)
        elif label == "备注":
            item["note"] = (item["note"] + "；" + value).strip("；") if value else item["note"]
        elif label == "测评":
            item["exam"] = value
        elif label == "订阅期":
            item["period"] = value
            item["time"] = item["time"] or value
        elif label == "状态":
            extras.append(value)
        elif value:
            extras.append("%s：%s" % (label, value))

    for warning in entry.get("warnings", []):
        item["note"] = (item["note"] + "；" + warning).strip("；")
    if extras:
        item["note"] = (item["note"] + "；" + "；".join(extras)).strip("；")

    email, score = match_email(name, emails)
    if email and score >= 2:
        excerpt = clean_excerpt(email.get("body") or "")
        if excerpt:
            item["desc"] = excerpt
    return item


def build_backfill_days(summaries_dir):
    if not os.path.isdir(summaries_dir):
        raise SystemExit("找不到摘要目录：%s" % summaries_dir)
    files = [
        os.path.join(summaries_dir, f)
        for f in os.listdir(summaries_dir)
        if f.startswith("摘要-") and f.endswith(".md")
    ]
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)

    per_day = defaultdict(list)
    parsed_files = []
    for path in files:
        parsed = parse_summary_file(path)
        if not parsed:
            continue
        emails = parse_appendix(path)
        parsed_files.append(os.path.basename(path))
        for date, entries in parsed.items():
            for entry in entries:
                per_day[date].append((path, emails, entry))

    days = []
    for date, entries in per_day.items():
        items, seen = [], set()
        for path, emails, entry in entries:
            key = norm_key(entry["name"])
            if not key or key in seen:
                continue
            seen.add(key)
            items.append(make_item_from_entry(entry, emails, date))
        if not items:
            continue
        items.sort(key=lambda it: (due_date(it, date) or "9999", it["name"]))
        days.append(
            {
                "date": date,
                "source": "backfill",
                "generated_at": "",
                "mail_range": "",
                "summary": "",
                "alerts": [],
                "items": items,
                "calendar": {},
                "sources": [os.path.basename(path) for path, _, _ in entries][:1],
            }
        )
    days.sort(key=lambda d: d["date"])
    return days, parsed_files


# --------------------------------------------------------------------------
# 去重与渲染数据
# --------------------------------------------------------------------------
MERGE_FIELDS = (
    "org", "kind", "state", "time", "location", "reg_open", "reg_deadline",
    "deadline_label", "period", "exam", "link", "desc", "note", "category",
    "topic", "in_calendar", "calendar_note",
)


def collect_cards(days):
    """跨天去重：同名条目只保留最新一天，并补齐旧记录里的字段。"""
    order = sorted(days, key=lambda d: d["date"])
    merged = {}  # key -> (day_date, item)
    for day in order:
        for raw in day.get("items") or []:
            item = normalize_item(raw)
            if not item:
                continue
            item["first_seen"] = item["first_seen"] or day["date"]
            item["last_seen"] = day["date"]
            key = cluster_key(item["name"]) or norm_key(item["name"])
            if key in merged:
                old_day, old = merged[key]
                for field in MERGE_FIELDS:
                    if not item.get(field) and old.get(field):
                        item[field] = old[field]
                item["first_seen"] = old.get("first_seen") or old_day or day["date"]
            merged[key] = (day["date"], item)

    by_day = defaultdict(list)
    for key, (day_date, item) in merged.items():
        by_day[day_date].append(item)

    today = today_str()
    day_records = []
    for date, items in by_day.items():
        for item in items:
            item["due"] = due_date(item, date)
            item["status"] = "open" if item["due"] >= today else "past"
        items.sort(key=lambda it: (it["due"] or "9999", it["name"]))
        day_records.append({"date": date, "items": items})
    day_records.sort(key=lambda d: d["date"], reverse=True)
    all_items = [item for d in day_records for item in d["items"]]
    return day_records, all_items


def latest_alerts(days):
    for day in sorted(days, key=lambda d: d["date"], reverse=True):
        alerts = [a for a in (day.get("alerts") or []) if isinstance(a, dict)]
        if alerts:
            return day, alerts
    return None, []


# --------------------------------------------------------------------------
# 渲染
# --------------------------------------------------------------------------
TOPIC_ORDER = ["秋招·求职", "项目·比赛", "讲座·培训", "学业·课程", "证照·考试", "福利·资源", "其他"]
TOPIC_CLASS = {
    "秋招·求职": "career",
    "项目·比赛": "career",
    "讲座·培训": "event",
    "学业·课程": "exam",
    "证照·考试": "exam",
    "福利·资源": "event",
    "其他": "bus",
}


def filter_group(category=None, topic=None):
    """筛选分组：优先用 AI 标的 topic（秋招·求职 / 项目·比赛 / 讲座·培训 / 学业·课程 /
    证照·考试 / 福利·资源 / 其他）；没有 topic 的旧条目按旧分类粗映射。"""
    t = (topic or "").strip()
    if t in TOPIC_ORDER:
        return t
    if category in ("岗位", "秋招"):
        return "秋招·求职"
    if category == "活动":
        return "讲座·培训"
    if category == "福利":
        return "福利·资源"
    return "其他"


def _norm_text_key(s):
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (s or "").lower())


def render_alert(alert, cat_group="", search=""):
    level = alert.get("level")
    if level not in ALERT_LEVELS:
        level = "info"
    when = esc(alert.get("when"))
    title = esc(alert.get("title"))
    text = multiline(alert.get("text"))
    meta = multiline(alert.get("meta"))
    parts = ['<div class="alert %s" data-cat="%s" data-search="%s">'
             % (level, esc(cat_group), esc(search))]
    if when:
        parts.append('<div class="when">%s</div>' % when)
    parts.append('<div class="abody">')
    if title:
        parts.append("<b>%s</b>" % title)
    if text:
        parts.append("<p>%s</p>" % text)
    if meta:
        parts.append('<div class="meta">%s</div>' % meta)
    parts.append("</div></div>")
    return "".join(parts)


def render_card(item, day_date):
    category = item.get("category")
    if category not in CATEGORY_CLASS:
        category = "其他"
    group = filter_group(category, item.get("topic"))
    tag_class = TOPIC_CLASS.get(group) or CATEGORY_CLASS.get(category, "bus")
    category = group
    name = esc(item.get("name"))
    org = esc(item.get("org"))
    kind = esc(item.get("kind"))
    state = esc(item.get("state"))

    facts = []
    for label, key, strong in (
        ("活动时间", "time", False),
        ("地点", "location", False),
        ("开始报名", "reg_open", False),
        (item.get("deadline_label") or "报名截止", "reg_deadline", True),
        ("订阅期", "period", False),
        ("形式", "exam", False),
    ):
        value = esc(item.get(key))
        if not value:
            continue
        if key == "time" and item.get("period") and value == esc(item.get("period")):
            continue
        value_html = "<strong>%s</strong>" % value if strong else value
        facts.append('<div class="fact"><dt>%s</dt><dd>%s</dd></div>' % (label, value_html))

    desc = multiline(item.get("desc"))
    note = multiline(item.get("note"))
    link = http_url(item.get("link"))

    parts = [
        '<article class="card" data-cat="%s" data-status="%s" data-search="%s">'
        % (
            esc(group),
            esc(item.get("status") or "past"),
            esc(
                " ".join(
                    str(item.get(k) or "")
                    for k in ("name", "org", "kind", "time", "location", "desc", "note")
                ).lower()
            ),
        )
    ]
    header = '<header><h3>%s</h3><span class="tag %s">%s</span>' % (name, tag_class, esc(category))
    if state:
        state_cls = {"已报名": "ok", "可报名": "info", "限时完成": "warn"}.get(item.get("state"), "")
        header += '<span class="pill %s">%s</span>' % (state_cls, state)
    header += "</header>"
    parts.append(header)

    meta_line = " · ".join([x for x in (org, kind) if x])
    if meta_line:
        parts.append('<p class="org">%s</p>' % meta_line)
    if facts:
        parts.append('<dl class="facts">%s</dl>' % "".join(facts))
    if desc:
        parts.append('<p class="desc">%s</p>' % desc)
    if note:
        parts.append('<p class="note">%s</p>' % note)

    foot = []
    if link:
        label = "测评 / 入口" if category == "秋招" else "报名 / 入口"
        foot.append(
            '<a class="btn" href="%s" target="_blank" rel="noopener noreferrer">%s</a>'
            % (esc(link), label)
        )
    if item.get("in_calendar"):
        note_cal = esc(item.get("calendar_note"))
        foot.append('<span class="cal on">%s</span>' % ("已写入日历" + (" · " + note_cal if note_cal else "")))
    elif item.get("calendar_note"):
        foot.append('<span class="cal off">%s</span>' % esc(item.get("calendar_note")))

    first_seen = item.get("first_seen") or day_date
    last_seen = item.get("last_seen") or day_date
    if first_seen and last_seen and first_seen != last_seen:
        src = "收于 %s · 更新 %s" % (short_date(first_seen), short_date(last_seen))
    else:
        src = "收于 %s" % short_date(last_seen or day_date)
    foot.append('<span class="src">%s</span>' % src)
    parts.append('<div class="cardfoot">%s</div>' % "".join(foot))
    parts.append("</article>")
    return "".join(parts)


def render_calendar_details(calendar):
    if not isinstance(calendar, dict):
        return ""
    files = [f for f in (calendar.get("files") or []) if isinstance(f, dict)]
    events = [e for e in (calendar.get("events") or []) if isinstance(e, dict)]
    skipped = [s for s in (calendar.get("skipped") or []) if isinstance(s, dict)]
    if not files and not events and not skipped:
        return ""
    lines = []
    for f in files:
        lines.append(
            "<li>%s%s</li>"
            % (
                esc(f.get("name")),
                (" · %s 条" % esc(f.get("count"))) if f.get("count") else "",
            )
        )
    body = ""
    if events:
        body += "<p>已写入日历：</p><ul>%s</ul>" % "".join(
            "<li>%s%s%s</li>"
            % (
                esc(e.get("start") or ""),
                (" · " + esc(e.get("title"))) if e.get("title") else "",
                ("（%s）" % esc(e.get("calendar"))) if e.get("calendar") else "",
            )
            for e in events
        )
    if lines:
        body += "<p>生成 .ics：</p><ul>%s</ul>" % "".join(lines)
    if skipped:
        body += "<p>按规则没进日历：</p><ul>%s</ul>" % "".join(
            "<li>%s%s</li>"
            % (esc(s.get("name")), (" · " + esc(s.get("reason"))) if s.get("reason") else "")
            for s in skipped
        )
    return '<details class="calbox"><summary>当日日历</summary>%s</details>' % body


def render_day(day):
    items = day["items"]
    cards = "".join(render_card(item, day["date"]) for item in items)
    return (
        '<section class="day" data-day="%s">'
        '<h2 class="dayh">%s<span class="dcount">%d 项</span></h2>'
        '<div class="masonry">%s</div>%s</section>'
        % (esc(day["date"]), esc(date_label(day["date"])), len(items), cards, "")
    )


PAGE = """<!DOCTYPE html>
<html lang="zh-Hans" data-theme="auto">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{TITLE}}</title>
<style>
:root{
  --bg:#F5F7FA; --card:#FFFFFF; --line:#E2E8F0;
  --ink:#0F172A; --muted:#475569; --weak:#94A3B8;
  --accent:#4F46E5; --accent-hover:#4338CA; --accent-soft:#EEF2FF;
  --shadow:0 1px 3px rgba(15,23,42,.05), 0 1px 2px rgba(15,23,42,.03);
  --shadow-hover:0 8px 20px rgba(15,23,42,.07), 0 2px 6px rgba(79,70,229,.06);
  --bar-bg:rgba(245,247,250,.88);
  --hot:#DC2626; --hot-bg:#FEF2F2; --hot-line:#FECACA;
  --warm:#D97706; --warm-bg:#FFFBEB; --warm-line:#FDE68A;
  --info:#4F46E5; --info-bg:#EEF2FF; --info-line:#C7D2FE;
  --ok:#059669; --ok-bg:#ECFDF5; --ok-line:#A7F3D0;
  --exam:#DC2626; --career:#4F46E5; --event:#059669; --bus:#475569;
  --radius:12px; --radius-sm:10px;
}
@media (prefers-color-scheme: dark){
  html[data-theme="auto"]{
    --bg:#0F172A; --card:#1E293B; --line:#334155;
    --ink:#F8FAFC; --muted:#CBD5E1; --weak:#94A3B8;
    --accent:#6366F1; --accent-hover:#4F46E5; --accent-soft:#312E81;
    --shadow:0 1px 3px rgba(0,0,0,.25);
    --shadow-hover:0 10px 24px rgba(0,0,0,.35);
    --bar-bg:rgba(15,23,42,.88);
    --hot:#F87171; --hot-bg:rgba(220,38,38,.14); --hot-line:rgba(248,113,113,.3);
    --warm:#FBBF24; --warm-bg:rgba(217,119,6,.14); --warm-line:rgba(251,191,36,.3);
    --info:#818CF8; --info-bg:rgba(99,102,241,.16); --info-line:rgba(129,140,248,.35);
    --ok:#34D399; --ok-bg:rgba(5,150,105,.15); --ok-line:rgba(52,211,153,.3);
    --exam:#F87171; --career:#818CF8; --event:#34D399; --bus:#CBD5E1;
  }
}
html[data-theme="dark"]{
  --bg:#0F172A; --card:#1E293B; --line:#334155;
  --ink:#F8FAFC; --muted:#CBD5E1; --weak:#94A3B8;
  --accent:#6366F1; --accent-hover:#4F46E5; --accent-soft:#312E81;
  --shadow:0 1px 3px rgba(0,0,0,.25);
  --shadow-hover:0 10px 24px rgba(0,0,0,.35);
  --bar-bg:rgba(15,23,42,.88);
  --hot:#F87171; --hot-bg:rgba(220,38,38,.14); --hot-line:rgba(248,113,113,.3);
  --warm:#FBBF24; --warm-bg:rgba(217,119,6,.14); --warm-line:rgba(251,191,36,.3);
  --info:#818CF8; --info-bg:rgba(99,102,241,.16); --info-line:rgba(129,140,248,.35);
  --ok:#34D399; --ok-bg:rgba(5,150,105,.15); --ok-line:rgba(52,211,153,.3);
  --exam:#F87171; --career:#818CF8; --event:#34D399; --bus:#CBD5E1;
}
*{box-sizing:border-box}
[hidden]{display:none !important}
html{-webkit-text-size-adjust:100%}
body{
  margin:0;background:var(--bg);color:var(--ink);
  font:14.5px/1.6 "HarmonyOS Sans SC","Inter","Microsoft YaHei UI","PingFang SC",system-ui,sans-serif;
  transition:background .15s ease,color .15s ease;
}
a{color:var(--accent);word-break:break-all;text-decoration:none}
a:hover{text-decoration:underline}
.wrap{max-width:1240px;margin:0 auto;padding:0 24px}

/* Bento 顶部总览区 */
.hero{padding:24px 0 18px}
.hero-bento{
  display:grid;
  grid-template-columns:1.55fr 1fr;
  gap:16px;
  align-items:stretch;
}
.hero-main{
  background:var(--card);
  border:1px solid var(--line);
  border-radius:var(--radius);
  padding:22px 24px;
  box-shadow:var(--shadow);
  display:flex;
  flex-direction:column;
  justify-content:space-between;
  gap:12px;
}
.hero-top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.kicker{
  display:inline-flex;align-items:center;gap:6px;
  font-size:12px;font-weight:600;
  color:var(--accent);background:var(--accent-soft);
  padding:4px 12px;border-radius:999px;
}
.theme-btn{
  border:1px solid var(--line);background:var(--bg);color:var(--muted);
  border-radius:999px;padding:5px 12px;font-size:12px;font-weight:600;
  cursor:pointer;font-family:inherit;transition:all .15s ease;
}
.theme-btn:hover{border-color:var(--accent);color:var(--ink)}
.hero h1{margin:2px 0 4px;font-size:24px;font-weight:700;letter-spacing:-.2px;color:var(--ink)}
.hero .sub{margin:0;color:var(--muted);font-size:13.5px;line-height:1.6}

.stats{
  display:grid;
  grid-template-columns:1fr;
  gap:12px;
}
.stat{
  background:var(--card);
  border:1px solid var(--line);
  border-radius:var(--radius);
  padding:16px 18px;
  box-shadow:var(--shadow);
  display:flex;flex-direction:column;justify-content:center;
  transition:all .15s ease;
}
.stat:hover{border-color:var(--accent);box-shadow:var(--shadow-hover)}
.stat.primary{
  background:linear-gradient(135deg,var(--accent) 0%,var(--accent-hover) 100%);
  border-color:transparent;color:#fff;
}
.stat .n{font-size:24px;font-weight:700;color:var(--ink);line-height:1.2}
.stat .n .u{font-size:13px;font-weight:600;margin-left:2px;color:var(--muted)}
.stat.primary .n{color:#fff}
.stat.primary .n .u{color:rgba(255,255,255,.8)}
.stat .l{font-size:12.5px;font-weight:600;color:var(--ink);margin-top:4px}
.stat.primary .l{color:#fff}
.stat .s{font-size:11px;color:var(--weak);margin-top:2px;line-height:1.45}
.stat.primary .s{color:rgba(255,255,255,.78)}

/* 吸顶工具栏 */
.bar{
  position:sticky;top:0;z-index:20;
  background:var(--bar-bg);
  border-top:1px solid var(--line);
  border-bottom:1px solid var(--line);
  backdrop-filter:blur(10px);
}
.barin{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:10px 24px}
.chip{
  border:1px solid var(--line);background:var(--card);border-radius:999px;
  padding:5px 13px;font-size:12.5px;font-weight:500;color:var(--muted);
  cursor:pointer;font-family:inherit;transition:all .15s ease;
}
.chip:hover{border-color:var(--accent);color:var(--ink)}
.chip.on{background:var(--accent);color:#fff;border-color:var(--accent)}
.chip .c{font-size:11px;opacity:.75;margin-left:5px}
.fhint{font-size:11px;color:var(--muted);margin-left:4px;white-space:nowrap}
.sep{width:1px;height:18px;background:var(--line);margin:0 2px}
#q{
  margin-left:auto;border:1px solid var(--line);border-radius:999px;
  padding:6px 14px;font-size:13px;font-family:inherit;
  background:var(--card);color:var(--ink);width:220px;outline:none;
  transition:all .15s ease;
}
#q::placeholder{color:var(--weak)}
#q:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
#latest{
  border:1px solid var(--line);background:var(--card);color:var(--muted);
  border-radius:999px;padding:5px 13px;font-size:12.5px;font-weight:500;
  cursor:pointer;font-family:inherit;transition:all .15s ease;
}
#latest:hover{border-color:var(--accent);color:var(--accent)}
#shown{font-size:12px;color:var(--weak);margin-left:4px}

/* 提醒 Bento 区块 */
.alerts{margin:22px 0 8px}
h2.sec{
  font-size:15.5px;font-weight:700;margin:0 0 12px;
  display:flex;align-items:center;gap:10px;color:var(--ink);
}
h2.sec::before{
  content:"";width:4px;height:16px;border-radius:999px;background:var(--accent);
}
h2.sec span{font-size:12px;color:var(--weak);font-weight:500}
.alert{
  display:grid;grid-template-columns:168px 1fr;gap:14px;
  background:var(--card);border:1px solid var(--line);border-left:4px solid var(--info);
  border-radius:var(--radius);padding:14px 18px;margin-bottom:10px;
  box-shadow:var(--shadow);transition:all .15s ease;
}
.alert:hover{box-shadow:var(--shadow-hover)}
.alert.hot{border-left-color:var(--hot);background:var(--hot-bg)}
.alert.warm{border-left-color:var(--warm)}
.alert .when{font-size:12.5px;font-weight:700;color:var(--info);line-height:1.55}
.alert.hot .when{color:var(--hot)}
.alert.warm .when{color:var(--warm)}
.alert .abody b{font-size:14.5px;color:var(--ink)}
.alert .abody p{margin:4px 0 0;font-size:13.5px;color:var(--muted)}
.alert .meta{margin-top:6px;font-size:12px;color:var(--weak);word-break:break-all}

/* 日期分组与 Bento 网格 */
.day{margin:24px 0 8px}
h2.dayh{
  position:sticky;top:51px;z-index:10;
  background:var(--bg);
  font-size:14.5px;font-weight:700;color:var(--ink);
  margin:0 0 12px;padding:8px 0;
  display:flex;align-items:center;gap:10px;
  border-bottom:1px solid var(--line);
}
h2.dayh::before{
  content:"";width:8px;height:8px;border-radius:999px;background:var(--accent);
}
h2.dayh .dcount{
  font-size:11.5px;color:var(--accent);background:var(--accent-soft);
  font-weight:600;padding:2px 10px;border-radius:999px;margin-left:auto;
}
.masonry{
  display:grid;
  grid-template-columns:repeat(auto-fill,minmax(460px,1fr));
  gap:14px;
  align-items:start;
}
.card{
  background:var(--card);
  border:1px solid var(--line);
  border-radius:var(--radius);
  padding:18px 20px;
  box-shadow:var(--shadow);
  display:flex;flex-direction:column;gap:8px;
  transition:transform .15s ease,box-shadow .15s ease,border-color .15s ease;
}
.card:hover{
  transform:translateY(-2px);
  box-shadow:var(--shadow-hover);
  border-color:var(--accent);
}
.card header{display:flex;align-items:flex-start;gap:8px;flex-wrap:wrap}
.card h3{margin:0;font-size:15.5px;font-weight:700;line-height:1.45;flex:1 1 auto;color:var(--ink)}

/* 胶囊徽章 Pill */
.tag,.pill,.cal{
  font-size:11px;font-weight:600;border-radius:999px;
  padding:2px 10px;white-space:nowrap;border:1px solid;
}
.tag{margin-top:2px}
.tag.exam{background:var(--hot-bg);color:var(--exam);border-color:var(--hot-line)}
.tag.career{background:var(--info-bg);color:var(--career);border-color:var(--info-line)}
.tag.event{background:var(--ok-bg);color:var(--event);border-color:var(--ok-line)}
.tag.bus{background:var(--bg);color:var(--bus);border-color:var(--line)}
.pill{margin-top:2px}
.pill.ok{background:var(--ok-bg);color:var(--ok);border-color:var(--ok-line)}
.pill.info{background:var(--info-bg);color:var(--info);border-color:var(--info-line)}
.pill.warn{background:var(--hot-bg);color:var(--hot);border-color:var(--hot-line)}

.org{margin:0;font-size:12.5px;color:var(--muted)}
.facts{display:grid;grid-template-columns:1fr;gap:4px;margin:4px 0 0;padding:10px 12px;background:var(--bg);border-radius:var(--radius-sm)}
.fact{display:grid;grid-template-columns:72px 1fr;gap:8px;font-size:13px;line-height:1.55}
.fact dt{color:var(--weak);white-space:nowrap;font-weight:500}
.fact dd{margin:0;color:var(--ink)}
.card .desc{
  margin:4px 0 0;font-size:13.5px;color:var(--muted);
  padding-left:10px;border-left:3px solid var(--accent-soft);line-height:1.65;
}
.card .note{margin:2px 0 0;font-size:12.5px;color:var(--weak);line-height:1.6}
.cardfoot{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:6px;padding-top:10px;border-top:1px solid var(--line)}
.btn{
  display:inline-flex;align-items:center;gap:4px;
  background:var(--accent);color:#fff;text-decoration:none;
  font-size:12.5px;font-weight:600;padding:6px 14px;border-radius:var(--radius-sm);
  transition:background .15s ease;
}
.btn:hover{background:var(--accent-hover);text-decoration:none}
.cal.on{background:var(--ok-bg);color:var(--ok);border-color:var(--ok-line)}
.cal.off{background:var(--warm-bg);color:var(--warm);border-color:var(--warm-line)}
.src{margin-left:auto;font-size:11.5px;color:var(--weak)}

.calbox{margin:10px 0 4px;font-size:12.5px;color:var(--muted);background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:10px 16px}
.calbox summary{cursor:pointer;color:var(--accent);font-size:12.5px;font-weight:600}
.calbox ul{margin:6px 0 0;padding-left:18px}
.calbox p{margin:6px 0 0}
#empty{
  display:none;color:var(--muted);font-size:14px;background:var(--card);
  border:1px dashed var(--line);border-radius:var(--radius);padding:24px;margin:24px 0;text-align:center;
}
footer{
  margin:36px 0 60px;padding-top:16px;border-top:1px solid var(--line);
  color:var(--weak);font-size:12px;line-height:1.8;
}
@media (max-width:900px){
  .hero-bento{grid-template-columns:1fr}
  .masonry{grid-template-columns:1fr}
  .wrap{padding:0 16px}
  .barin{padding:10px 16px}
  #q{width:100%;margin-left:0}
  .alert{grid-template-columns:1fr;gap:4px}
  h2.dayh{top:96px}
}
@media print{
  .bar,#latest,#q,.theme-btn{display:none}
  .card,.alert,.hero-main,.stat{box-shadow:none}
  .card,.alert{break-inside:avoid}
  h2.dayh{position:static}
}
</style>
</head>
<body>
<header class="hero">
  <div class="wrap">
    <div class="hero-bento">
      <div class="hero-main">
        <div class="hero-top">
          <span class="kicker">每日日程日报 · 累积汇总</span>
          <button id="themeToggle" class="theme-btn" type="button" title="切换明暗模式">主题：跟随系统</button>
        </div>
        <div>
          <h1>日程日报</h1>
          <p class="sub">{{SUBTITLE}}</p>
        </div>
      </div>
      <div class="stats">
        <div class="stat" title="本月邮件 AI 处理的估算费用（DeepSeek）">
          <div class="n">{{AI_FEE}}</div>
          <div class="l">本月 AI 费用</div>
          <div class="s">{{AI_FEE_LABEL}}</div>
        </div>
      </div>
    </div>
  </div>
</header>
<div class="bar">
  <div class="wrap barin">
    <button class="chip on" data-cat="全部" title="恢复显示全部分类">全部<span class="c">{{TOTAL}}</span></button>
    {{CAT_CHIPS}}
    <span class="fhint">点分类可隐藏 / 再点恢复</span>
    <span class="sep"></span>
    <button class="chip on" data-status="全部">全部状态</button>
    <button class="chip" data-status="待关注">待关注<span class="c">{{OPEN}}</span></button>
    <button class="chip" data-status="已结束">已结束<span class="c">{{PAST}}</span></button>
    <span class="sep"></span>
    <button id="latest" title="回到最新的一天">最新</button>
    <span id="shown"></span>
    <input id="q" placeholder="搜索活动 / 公司 / 地点…" autocomplete="off">
  </div>
</div>
<main class="wrap">
  {{ALERTS_BLOCK}}
  <div id="stream">
    {{DAYS}}
  </div>
  <p id="empty">没有符合筛选条件的记录。</p>
  <footer>
    数据来源：{{SOURCES}}<br>
    本页只汇总邮件中写明的事实；历史条目来自本地缓存摘要，未保留介绍的部分不补写。
    新的一天会合并进这份 HTML，不会覆盖历史。
  </footer>
</main>
<script>
(function(){
  var root = document.documentElement;
  var themeBtn = document.getElementById('themeToggle');
  var modes = ['auto', 'light', 'dark'];
  var modeLabels = {auto:'主题：跟随系统', light:'主题：浅色', dark:'主题：深色'};
  var savedTheme = 'auto';
  try { savedTheme = localStorage.getItem('dailyReportTheme') || 'auto'; } catch(e) {}
  if (modes.indexOf(savedTheme) === -1) savedTheme = 'auto';
  function setTheme(m){
    root.setAttribute('data-theme', m);
    if (themeBtn) themeBtn.textContent = modeLabels[m];
    try { localStorage.setItem('dailyReportTheme', m); } catch(e) {}
  }
  setTheme(savedTheme);
  if (themeBtn) {
    themeBtn.addEventListener('click', function(){
      var cur = root.getAttribute('data-theme') || 'auto';
      var next = modes[(modes.indexOf(cur) + 1) % modes.length];
      setTheme(next);
    });
  }

    var cards = [].slice.call(document.querySelectorAll('.card'));
    var days = [].slice.call(document.querySelectorAll('.day'));
    var alerts = [].slice.call(document.querySelectorAll('.alerts .alert'));
    var alertsSection = document.querySelector('.alerts');
    var catChips = [].slice.call(document.querySelectorAll('.chip[data-cat]'));
  var allCats = catChips.filter(function(b){ return b.dataset.cat !== '全部'; })
                        .map(function(b){ return b.dataset.cat; });
  var state = {cats:{}, status:'全部', q:''};
  allCats.forEach(function(c){ state.cats[c] = true; });
  // 长期记住上次的隐藏分类与状态筛选（localStorage，重开窗口/重启电脑都还在）
  try {
    var savedFilter = JSON.parse(localStorage.getItem('dailyReportFilter') || 'null');
    if (savedFilter) {
      if (savedFilter.hiddenCats && savedFilter.hiddenCats.length !== undefined) {
        savedFilter.hiddenCats.forEach(function(c){
          if (Object.prototype.hasOwnProperty.call(state.cats, c)) state.cats[c] = false;
        });
      }
      if (savedFilter.status) state.status = savedFilter.status;
    }
  } catch(e) {}
  var shownEl = document.getElementById('shown');
  var emptyEl = document.getElementById('empty');

  function catAllowed(cat){
    return state.cats.hasOwnProperty(cat) ? !!state.cats[cat] : true;
  }
  function syncChips(){
    catChips.forEach(function(b){
      var cat = b.dataset.cat;
      if (cat === '全部') {
        b.classList.toggle('on', allCats.every(function(c){ return state.cats[c]; }));
      } else {
        b.classList.toggle('on', !!state.cats[cat]);
      }
    });
    document.querySelectorAll('.chip[data-status]').forEach(function(b){
      b.classList.toggle('on', b.dataset.status === state.status);
    });
  }
  function persist(){
    try {
      localStorage.setItem('dailyReportFilter', JSON.stringify({
        hiddenCats: allCats.filter(function(c){ return !state.cats[c]; }),
        status: state.status
      }));
    } catch(e) {}
  }

  function apply(){
    var shown = 0;
    cards.forEach(function(c){
      var ok = true;
      if (!catAllowed(c.dataset.cat)) ok = false;
      if (ok && state.status === '待关注' && c.dataset.status !== 'open') ok = false;
      if (ok && state.status === '已结束' && c.dataset.status !== 'past') ok = false;
      if (ok && state.q && (c.dataset.search || '').indexOf(state.q) === -1) ok = false;
      c.hidden = !ok;
      if (ok) shown++;
    });
    days.forEach(function(d){
      var n = d.querySelectorAll('.card:not([hidden])').length;
      d.hidden = n === 0;
      var cnt = d.querySelector('.dcount');
      if (cnt) cnt.textContent = n + ' 项';
    });
    alerts.forEach(function(a){
      var ok = catAllowed(a.dataset.cat);
      if (ok && state.q && (a.dataset.search || '').indexOf(state.q) === -1) ok = false;
      a.hidden = !ok;
    });
    if (alertsSection) {
      var visAlerts = alerts.filter(function(a){ return !a.hidden; }).length;
      alertsSection.hidden = visAlerts === 0;
    }
    shownEl.textContent = '显示 ' + shown + ' / ' + cards.length;
    emptyEl.style.display = (shown === 0) ? 'block' : 'none';
  }

  catChips.forEach(function(btn){
    btn.addEventListener('click', function(){
      var cat = btn.dataset.cat;
      if (cat === '全部') {
        allCats.forEach(function(c){ state.cats[c] = true; });
      } else {
        state.cats[cat] = !state.cats[cat];
      }
      syncChips();
      persist();
      apply();
    });
  });
  document.querySelectorAll('.chip[data-status]').forEach(function(btn){
    btn.addEventListener('click', function(){
      state.status = btn.dataset.status;
      syncChips();
      persist();
      apply();
    });
  });
  var q = document.getElementById('q');
  q.addEventListener('input', function(){
    state.q = q.value.trim().toLowerCase();
    apply();
  });
  document.getElementById('latest').addEventListener('click', function(){
    var first = days.filter(function(d){ return !d.hidden; })[0];
    if (first) window.scrollTo({top: first.offsetTop - 60, behavior: 'smooth'});
  });
  syncChips();
  apply();
})();
</script>
</body>
</html>
"""


def ai_fee_summary(conn):
    """本月 AI 调用费用（读 ai_usage 表；由 ai_client.py 每次调用记入）。返回 (主值, 小字说明)。"""
    try:
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(prompt_tokens),0), COALESCE(SUM(completion_tokens),0),"
            " COALESCE(SUM(cost_usd),0) FROM ai_usage WHERE ts LIKE ?",
            (datetime.now().strftime("%Y-%m") + "%",)).fetchone()
        n, pin, pout, cost = int(row[0] or 0), int(row[1] or 0), int(row[2] or 0), float(row[3] or 0)
    except Exception:
        return ("—", "")
    if n <= 0:
        return ("¥0", "本月暂无调用")
    cny = cost * 7.2
    value = ("¥%.2f" % cny) if cny >= 0.01 else "¥%.4f" % cny
    sub = "本月 %d 次调用 · $%.4f" % (n, cost)
    return (value, sub)


def build_page(days, store):
    day_records, all_items = collect_cards(days)
    today = today_str()
    ai_fee, ai_fee_label = (store or {}).get("ai_fee") or ("—", "")
    total = len(all_items)
    open_count = sum(1 for it in all_items if it.get("status") == "open")
    past_count = total - open_count
    n_days = len(day_records)

    group_counts = {g: 0 for g in TOPIC_ORDER}
    for item in all_items:
        group_counts[filter_group(item.get("category"), item.get("topic"))] += 1

    cat_chips = []
    for group in TOPIC_ORDER:
        cat_chips.append(
            '<button class="chip on" data-cat="%s" title="点击隐藏/显示该类">%s<span class="c">%d</span></button>'
            % (esc(group), esc(group), group_counts.get(group, 0))
        )

    # 提醒条目按标题匹配回对应分类组，分类筛选/搜索同样作用于「最近一期提醒」
    item_group_by_key = {}
    for item in all_items:
        k = _norm_text_key(item.get("name"))
        if k:
            item_group_by_key[k] = filter_group(item.get("category"), item.get("topic"))

    alert_day, alerts = latest_alerts(days)
    if alerts:
        alert_parts = []
        for a in alerts:
            akey = _norm_text_key(a.get("title"))
            grp = None
            if akey:
                if akey in item_group_by_key:
                    grp = item_group_by_key[akey]
                else:
                    best = ""
                    for k, g in item_group_by_key.items():
                        if (akey in k or k in akey) and len(k) > len(best):
                            best, grp = k, g
            if grp is None:
                grp = "其他"
            search = " ".join(
                str(a.get(f) or "") for f in ("title", "text", "meta", "when")
            ).lower()
            alert_parts.append(render_alert(a, grp, search))
        alert_html = "".join(alert_parts)
        alerts_block = (
            '<section class="alerts"><h2 class="sec">最近一期提醒'
            '<span>来自 %s 的日报</span></h2>%s</section>'
            % (esc(date_label(alert_day["date"])), alert_html)
        )
    else:
        alerts_block = ""

    rendered_days = []
    for record in day_records:
        source_day = next((d for d in days if d.get("date") == record["date"]), {})
        cards = "".join(render_card(item, record["date"]) for item in record["items"])
        cal = render_calendar_details(source_day.get("calendar"))
        rendered_days.append(
            '<section class="day" data-day="%s">'
            '<h2 class="dayh">%s<span class="dcount">%d 项</span></h2>'
            '<div class="masonry">%s</div>%s</section>'
            % (
                esc(record["date"]),
                esc(date_label(record["date"])),
                len(record["items"]),
                cards,
                cal,
            )
        )

    oldest = day_records[-1]["date"] if day_records else ""
    newest = day_records[0]["date"] if day_records else ""
    if oldest and newest:
        subtitle = "滚动查看全部记录：%s 至 %s。可按分类与状态筛选，支持关键词搜索；新的一天会追加到最上方。" % (
            date_label(oldest),
            date_label(newest),
        )
        latest_short = short_date(newest)
    else:
        subtitle = "还没有任何记录。"
        latest_short = "—"

    sources = []
    for day in days:
        for src in day.get("sources") or []:
            if src and src not in sources:
                sources.append(src)
    sources_html = "、".join(esc(s) for s in sources[:8])
    if len(sources) > 8:
        sources_html += " 等 %d 份摘要" % len(sources)

    page = (
        PAGE.replace("{{TITLE}}", "日程日报 · %s" % (date_label(newest) if newest else "汇总"))
        .replace("{{SUBTITLE}}", esc(subtitle))
        .replace("{{TOTAL}}", str(total))
        .replace("{{OPEN}}", str(open_count))
        .replace("{{PAST}}", str(past_count))
        .replace("{{NDAYS}}", str(n_days))
        .replace("{{LATEST_SHORT}}", esc(latest_short))
        .replace("{{AI_FEE}}", esc(ai_fee))
        .replace("{{AI_FEE_LABEL}}", esc(ai_fee_label))
        .replace("{{CAT_CHIPS}}", "".join(cat_chips))
        .replace("{{ALERTS_BLOCK}}", alerts_block)
        .replace("{{DAYS}}", "".join(rendered_days))
        .replace("{{SOURCES}}", sources_html or "—")
    )
    return page, {"total": total, "open": open_count, "days": n_days,
                  "oldest": oldest, "newest": newest}


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="生成累积式日程日报 HTML（统一 SQLite 数据库）")
    parser.add_argument("--in", dest="input", help="当天内容 JSON")
    parser.add_argument("--backfill", action="store_true", help="解析历史摘要并回填")
    parser.add_argument("--rebuild", action="store_true", help="只根据数据库重建 HTML")
    parser.add_argument("--out-dir", default=DEFAULT_DIR, help="数据库与摘要目录")
    parser.add_argument("--html-out", default=DEFAULT_HTML_DIR, help="HTML 输出目录（默认桌面）")
    parser.add_argument("--summaries-dir", default=DEFAULT_SUMMARIES, help="摘要目录")
    parser.add_argument("--db", default="", help="数据库路径（默认在输出目录）")
    parser.add_argument("--ledger", default=DEFAULT_LEDGER, help="日历台账，同步进数据库")
    parser.add_argument("--no-sync-ledger", action="store_true", help="不同步日历台账")
    parser.add_argument("--no-open", action="store_true", help="不自动打开 HTML")
    args = parser.parse_args(argv)

    if not args.input and not args.backfill and not args.rebuild:
        parser.error("至少给出 --in / --backfill / --rebuild 之一")

    db_path = args.db or os.path.join(args.out_dir, DB_NAME)
    conn = connect_db(db_path)
    init_db(conn)
    warnings = import_legacy(conn, args.out_dir)
    translations = db_translations(conn)
    translated_total = hidden_total = 0
    translated_total += retranslate_db(conn, translations)

    if args.backfill:
        backfill_days, parsed_files = build_backfill_days(args.summaries_dir)
        daily_dates = {
            row["date"]
            for row in conn.execute("SELECT date FROM days WHERE source='daily'")
        }
        delete_days_by_source(conn, "backfill")
        kept = 0
        for day in backfill_days:
            if day["date"] in daily_dates:
                kept += 1
                continue
            applied, hidden = replace_day(conn, day, translations)
            translated_total += applied
            hidden_total += hidden
        warnings.append(
            "回填 %d 份摘要，生成 %d 天记录（%d 天已有当天日报，保留日报）"
            % (len(parsed_files), len(backfill_days) - kept, kept)
        )

    if args.input:
        try:
            with open(args.input, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            sys.exit("找不到输入 JSON：%s" % args.input)
        except json.JSONDecodeError as exc:
            sys.exit("输入 JSON 解析失败：%s" % exc)
        if not isinstance(data, dict):
            sys.exit("输入 JSON 顶层必须是对象")
        day = normalize_day(data)
        applied, hidden = replace_day(conn, day, translations)
        translated_total += applied
        hidden_total += hidden

    synced = 0
    if not args.no_sync_ledger:
        synced = sync_ledger(conn, args.ledger)

    if translated_total:
        warnings.append("已把 %d 条英文介绍替换为中文摘要" % translated_total)
    if hidden_total:
        warnings.append("%d 条英文介绍没有中文摘要，已隐藏" % hidden_total)

    days = load_days(conn)
    page, stats = build_page(days, {"ai_fee": ai_fee_summary(conn)})

    os.makedirs(args.html_out, exist_ok=True)
    out_path = os.path.join(args.html_out, OUTPUT_NAME)
    with open(out_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(page)

    # 可选镜像目录（config.json 的 report.mirror_dir）
    mirror_path = ""
    mirror_dir = ((_appcfg.load_config().get("report") or {}).get("mirror_dir") or "").strip()
    if os.path.isdir(mirror_dir) and os.path.abspath(mirror_dir) != os.path.abspath(args.html_out):
        try:
            mirror_path = os.path.join(mirror_dir, OUTPUT_NAME)
            with open(mirror_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(page)
        except Exception as exc:  # noqa: BLE001
            warnings.append("镜像到 %s 失败：%s" % (mirror_dir, exc))
            mirror_path = ""

    archived = archive_legacy(conn, args.out_dir)
    if archived:
        warnings.append("旧 JSON 文件已归档到 %s" % archived)

    conn.close()

    opened = False
    if not args.no_open:
        try:
            os.startfile(out_path)  # type: ignore[attr-defined]
            opened = True
        except Exception:
            opened = False

    print(
        json.dumps(
            {
                "wrote": out_path,
                "wrote_mirror": mirror_path,
                "db": db_path,
                "opened": opened,
                "stats": stats,
                "ledger_events_synced": synced,
                "translated": translated_total,
                "hidden_english": hidden_total,
                "warnings": warnings,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
