#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
calmgr.py — calendar-manager 的机械层。

把「不该由语言模型手算」的部分全部收进代码：
UID 生成、截止提醒时刻推算、75 字节折行、ICS 转义、DTSTAMP、文件命名与重名探测、
台账读写与回填、以及生成后的格式校验。

子命令
    build        事件 JSON -> .ics（并追加台账）
    validate     校验一个 .ics 文件
    ledger-sync  从目录里已有的 .ics 回填台账
    outpath      只算一个不重名的输出文件名

约定：所有时间都是「浮动本地时间」（不带时区），DTSTAMP 例外，必须是 UTC。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------- 常量

HKT = timezone(timedelta(hours=8))          # 本机按香港时间解释「现在」
UID_SUFFIX = "@claude-calendar-manager"
LINE_LIMIT = 75                             # RFC 5545 每行字节上限
NAME_LIMIT = 100                            # 文件名（含 .ics）字符上限
NAME_WIDTHS = (12, 8, 6)                    # 事件名逐级缩短的档位
ILLEGAL = r'\/:*?"<>|'
WEEKDAY = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
try:
    from . import config as _appcfg
    DEFAULT_OUT_DIR = _appcfg.ics_dir()
except Exception:  # pragma: no cover
    DEFAULT_OUT_DIR = ""
DEFAULT_LEDGER = os.path.join(DEFAULT_OUT_DIR, "events-ledger.json")

# ---------------------------------------------------------------- 小工具


def now_hkt() -> datetime:
    return datetime.now(HKT)


def compact(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%S")


def dash(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M")


def parse_dt(s: str) -> datetime:
    s = (s or "").strip()
    for f in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, f)
        except ValueError:
            pass
    raise ValueError("无法解析时间：%r（应为 YYYY-MM-DDTHH:MM）" % s)


def from_compact(s: str) -> datetime:
    return datetime.strptime(s.strip(), "%Y%m%dT%H%M%S")


_PUNCT = re.compile(
    r"[\s，。、；：！？（）【】《》“”‘’\"'’,.;:!?()\[\]<>|/\\@#*~`+=—\-_·]+"
)


def canon_title(s: str) -> str:
    """标题规范化：只用于算 UID 与台账精确比对，不用于展示。"""
    s = unicodedata.normalize("NFC", s or "")
    return _PUNCT.sub("", s).lower()


def make_uid(dtstart_compact: str, source_title: str) -> str:
    """UID = DTSTART + 原文标题哈希。

    哈希的是**录入时的原文标题**（邮件主题、课表格子里的原名），不是模型
    翻译/概括之后的 SUMMARY。这样标题怎么措辞都不影响 UID 的稳定性。
    """
    h = hashlib.sha1(canon_title(source_title).encode("utf-8")).hexdigest()[:10]
    return "%s-%s%s" % (dtstart_compact, h, UID_SUFFIX)


def esc(v: str) -> str:
    """ICS 属性值转义。反斜杠必须最先处理。"""
    v = (v or "").replace("\\", "\\\\")
    v = v.replace(";", "\\;").replace(",", "\\,")
    v = v.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")
    return v


def unfold_text(raw: str) -> list:
    """把物理行还原成逻辑行（续行以空格或制表符开头）。"""
    out = []
    for ln in raw.split("\r\n") if "\r\n" in raw else raw.split("\n"):
        if ln[:1] in (" ", "\t") and out:
            out[-1] += ln[1:]
        else:
            out.append(ln)
    return out


def fold(line: str) -> list:
    """按 75 字节折行，绝不切断一个 UTF-8 字符。续行行首加一个空格。"""
    if len(line.encode("utf-8")) <= LINE_LIMIT:
        return [line]
    chunks, cur = [], b""
    for ch in line:
        cb = ch.encode("utf-8")
        limit = LINE_LIMIT if not chunks else LINE_LIMIT - 1
        if len(cur) + len(cb) > limit:
            chunks.append(cur)
            cur = b""
        cur += cb
    if cur:
        chunks.append(cur)
    return [chunks[0].decode("utf-8")] + [" " + c.decode("utf-8") for c in chunks[1:]]


# ---------------------------------------------------------------- 截止提醒


def deadline_window(deadline: datetime):
    """报名截止提醒的时间窗。

    统一落在**截止当天上午 11:00–11:20**。报名截止普遍写 23:59，减 20 分钟就掉进
    23:39 这种深夜——提醒等于没用；报名本身只是点一下鼠标的事，上午工作时段提醒
    一次就够。截止本身就在 11:20 或更早的，挪到**前一天上午 11:00**。

    晚上 20:00 那一档不在这里——它只留给「需要整块时间才能做」的重要事项
    （企业秋招测评／笔试），由调用方显式给 remind_at。

    任何分支都必须落在截止**之前**——提醒晚于截止是纯粹的负价值。
    """
    start = datetime(deadline.year, deadline.month, deadline.day, 11, 0, 0)
    if start + timedelta(minutes=20) > deadline:
        d = deadline.date() - timedelta(days=1)
        start = datetime(d.year, d.month, d.day, 11, 0, 0)
    return start, start + timedelta(minutes=20)


def deadline_description(deadline: datetime, activity_time: str,
                         activity_location: str, note: str,
                         label: str = "报名截止") -> str:
    """段序固定，空段整段省略。"""
    parts = [label + " " + deadline.strftime("%Y-%m-%d %H:%M")]
    if activity_time:
        parts.append("活动时间 " + activity_time)
    if activity_location:
        parts.append("活动地点 " + activity_location)
    if note:
        parts.append("备注 " + note)
    return "｜".join(parts)


# ---------------------------------------------------------------- 文件名


def sanitize_name(s: str) -> str:
    s = "".join(ch for ch in (s or "") if ch not in ILLEGAL)
    s = s.replace(" ", "-").strip()
    return s


def rrule_until(rrule: str):
    """从 RRULE 里取 UNTIL 的日期（无 UNTIL 返回 None）。"""
    m = re.search(r"UNTIL=(\d{8})(?:T(\d{6}))?Z?", rrule or "", re.I)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d").date()
    except ValueError:
        return None


def covered_range(built: list):
    """本批事件覆盖的日期范围 (起始日, 结束日)，取 YYYY-MM-DD 字符串。

    起点取最早 DTSTART，终点取最晚 DTEND；重复事件再看 RRULE 的 UNTIL，
    否则一份周课表会只写成开课那一天的日期。
    """
    first = last = None
    for _, _, e, _ in built:
        try:
            s = parse_dt(e["start"]).date()
        except (KeyError, ValueError):
            continue
        d = s
        try:
            if e.get("end"):
                d = max(d, parse_dt(e["end"]).date())
        except ValueError:
            pass
        until = rrule_until(e.get("rrule"))
        if until:
            d = max(d, until)
        first = s if first is None or s < first else first
        last = d if last is None or d > last else last
    if first is None:
        first = last = now_hkt().date()
    return first.strftime("%Y-%m-%d"), last.strftime("%Y-%m-%d")


def build_filename(start_date: str, end_date: str, names: list):
    """返回 (文件名, 是否截断了列表)。事件名逐级缩短以塞进 NAME_LIMIT。

    文件名里的日期是**本批事件覆盖的日期范围**（起止同日只写一天），
    不是生成当天——用户翻目录时看名字就知道这份日历管哪段时间。
    """
    span = start_date if start_date == end_date else "%s至%s" % (start_date, end_date)
    clean = [sanitize_name(n) or "未命名" for n in names]
    for width in NAME_WIDTHS:
        parts = [(c[:width].rstrip("：:") or c[:width]) for c in clean]
        fn = "日历-%s-%s.ics" % (span, "、".join(parts))
        if len(fn) <= NAME_LIMIT:
            return fn, False
    keep = []
    for c in [(x[:6] or x) for x in clean]:
        trial = "日历-%s-%s、等%d项.ics" % (span, "、".join(keep + [c]), len(clean))
        if len(trial) > NAME_LIMIT:
            break
        keep.append(c)
    return "日历-%s-%s、等%d项.ics" % (span, "、".join(keep), len(clean)), True


def resolve_path(directory: str, filename: str) -> str:
    """重名不覆盖：依次取 -2、-3…。

    用 os.listdir 探测而不是 shell glob —— 长中文文件名会让 bash 的
    通配符和 test -f 全部失效，Python 不受影响。
    """
    try:
        existing = set(os.listdir(directory))
    except OSError:
        existing = set()
    if filename not in existing:
        return os.path.join(directory, filename)
    base, ext = os.path.splitext(filename)
    i = 2
    while "%s-%d%s" % (base, i, ext) in existing:
        i += 1
    return os.path.join(directory, "%s-%d%s" % (base, i, ext))


# ---------------------------------------------------------------- 台账


def load_ledger(path: str):
    """返回 (ledger, warning)。文件缺失或损坏都当空台账，但要如实上报。"""
    if not os.path.exists(path):
        return {"version": 1, "settings": {"target": "google",
                                           "output_mode": "incremental"},
                "events": []}, None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("events"), list):
            raise ValueError("结构不对")
        data.setdefault("version", 1)
        data.setdefault("settings", {"target": "google",
                                     "output_mode": "incremental"})
        return data, None
    except Exception as e:
        return ({"version": 1,
                 "settings": {"target": "google", "output_mode": "incremental"},
                 "events": []},
                "台账读不出来（%s），本次按空台账处理，重复可能没拦住。" % e)


def save_ledger(path: str, ledger: dict) -> None:
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(ledger, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def ledger_index(ledger: dict) -> dict:
    """(开始时刻, 规范化标题) -> 已存的 uid，用于精确复用。"""
    idx = {}
    for ev in ledger.get("events", []):
        try:
            key = (canon_title(dash(parse_dt(ev["start"]))), canon_title(ev.get("title", "")))
        except Exception:
            continue
        idx[key] = ev.get("uid")
    return idx


# ---------------------------------------------------------------- 构建 ICS


def build_events(spec: dict):
    """把 JSON 规格转成 [(uid, lines, ledger_entry)]，并回传告警。"""
    warn = []
    out = []
    seen_uid = {}

    ledger_path = spec["ledger"]
    ledger, lw = load_ledger(ledger_path)
    if lw:
        warn.append(lw)
    idx = ledger_index(ledger)
    reuse = spec.get("reuse_ledger_uid", True)

    dtstamp = compact(now_hkt().astimezone(timezone.utc)).replace("+00:00", "") + "Z"

    for raw in spec.get("events", []):
        kind = raw.get("kind", "event")
        source_title = raw.get("source_title") or raw.get("summary") or ""

        if kind == "deadline":
            if not raw.get("deadline"):
                raise ValueError("deadline 类事件缺 deadline 字段：%r" % raw.get("summary"))
            dl = parse_dt(raw["deadline"])
            # remind_at：显式指定提醒起点，给「需要整块时间才能做」的事项用
            # （如秋招在线测评，截止前 20 分钟相当于没提醒）。必须早于截止，
            # 否则退回默认窗口并告警——提醒晚于截止是纯粹的负价值。
            if raw.get("remind_at"):
                rs = parse_dt(raw["remind_at"])
                if rs >= dl:
                    warn.append("remind_at 不早于 deadline，已改回默认提醒窗口：%r"
                                % raw.get("summary"))
                    start, end = deadline_window(dl)
                else:
                    start, end = rs, rs + timedelta(minutes=20)
            else:
                start, end = deadline_window(dl)
            summary = raw["summary"]
            location = ""
            desc = deadline_description(dl, raw.get("activity_time", ""),
                                        raw.get("activity_location", ""),
                                        raw.get("note", ""),
                                        raw.get("deadline_label") or "报名截止")
            rrule = exdate = None
        else:
            start = parse_dt(raw["start"])
            if raw.get("end"):
                end = parse_dt(raw["end"])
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

        # UID：先看台账里有没有同一事件（开始时刻 + 规范化标题精确相同），有就原样复用
        uid = raw.get("uid")
        reused = False
        if not uid and reuse:
            uid = idx.get((canon_title(dash(start)), canon_title(summary)))
            reused = bool(uid)
        if not uid:
            uid = make_uid(compact(start), source_title)
        if uid in seen_uid:
            n = 2
            while "%s-%d" % (uid, n) in seen_uid:
                n += 1
            uid = "%s-%d" % (uid, n)
        seen_uid[uid] = True

        lines = ["BEGIN:VEVENT", "UID:" + uid, "DTSTAMP:" + dtstamp,
                 "DTSTART:" + compact(start)]
        if end:
            lines.append("DTEND:" + compact(end))
        if rrule:
            lines.append("RRULE:" + rrule)
        if exdate:
            vals = exdate if isinstance(exdate, list) else [exdate]
            lines.append("EXDATE:" + ",".join(vals))
        lines.append("SUMMARY:" + esc(summary))
        if location:
            lines.append("LOCATION:" + esc(location))
        if desc:
            lines.append("DESCRIPTION:" + esc(desc))
        lines.append("END:VEVENT")

        entry = {"uid": uid, "start": dash(start), "end": dash(end),
                 "title": summary, "location": location, "added": spec["gen_date"]}
        if rrule:
            entry["rrule"] = rrule
        out.append((uid, lines, entry, reused))

    return out, ledger, warn


def cmd_build(args) -> int:
    with open(args.input, "r", encoding="utf-8") as f:
        spec = json.load(f)

    spec.setdefault("gen_date", now_hkt().strftime("%Y-%m-%d"))
    spec.setdefault("ledger", args.ledger)
    spec.setdefault("output_dir", args.out_dir)

    try:
        built, ledger, warn = build_events(spec)
    except (ValueError, KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False, indent=2))
        return 2

    if not built:
        print(json.dumps({"ok": True, "wrote": None, "new": 0,
                          "warnings": warn + ["没有可写入的事件，未生成文件。"],
                          "events": []}, ensure_ascii=False, indent=2))
        return 0

    names = [e["title"] for _, _, e, _ in built]
    if spec.get("filename_tag"):                # 如全量重建时传 "全量"
        names = [str(spec["filename_tag"])]
    start_date, end_date = covered_range(built)
    filename, truncated = build_filename(start_date, end_date, names)
    path = resolve_path(spec["output_dir"], filename)
    if truncated:
        warn.append("文件名撞上 %d 字符上限，事件名已压缩或列表已截断。" % NAME_LIMIT)

    body = ["BEGIN:VCALENDAR", "VERSION:2.0",
            "PRODID:-//Claude Code//Calendar Manager//ZH", "CALSCALE:GREGORIAN"]
    for _, lines, _, _ in built:
        body.extend(lines)
    body.append("END:VCALENDAR")

    flat = []
    for ln in body:
        flat.extend(fold(ln))
    text = "\r\n".join(flat) + "\r\n"

    report = check_text(text)
    if not report["ok"]:
        warn.append("生成的 .ics 未通过自检：" + "；".join(report["errors"]))

    if args.dry_run:
        print(json.dumps({
            "ok": report["ok"], "wrote": None, "would_write": path,
            "opened": False,
            "new": len(built), "truncated_filename": truncated,
            "uid_reused_from_ledger": sum(1 for _, _, _, r in built if r),
            "warnings": warn,
            "events": [{"uid": u, "start": e["start"], "end": e["end"],
                        "title": e["title"], "location": e["location"]}
                       for u, _, e, _ in built],
            "validate": report,
        }, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    os.makedirs(spec["output_dir"], exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)

    have = {e.get("uid") for e in ledger.get("events", [])}
    for _, _, entry, _ in built:
        if entry["uid"] not in have:
            ledger["events"].append(entry)
            have.add(entry["uid"])
    save_ledger(spec["ledger"], ledger)

    # 生成完直接交给系统默认程序打开（Windows 的 os.startfile），
    # 省掉用户去目录里找文件那一步。打开失败不影响文件本身，只告警。
    opened = False
    if not args.no_open:
        try:
            os.startfile(path)                       # type: ignore[attr-defined]
            opened = True
        except (OSError, AttributeError) as e:
            warn.append("自动打开失败（%s），请手动双击：%s" % (e, path))

    if args.input_cleanup:
        try:
            os.remove(args.input)
        except OSError:
            pass

    print(json.dumps({
        "ok": report["ok"], "wrote": path, "opened": opened,
        "new": len(built),
        "truncated_filename": truncated,
        "uid_reused_from_ledger": sum(1 for _, _, _, r in built if r),
        "warnings": warn,
        "events": [{"uid": u, "start": e["start"], "end": e["end"],
                    "title": e["title"], "location": e["location"]}
                   for u, _, e, _ in built],
        "validate": report,
    }, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


# ---------------------------------------------------------------- 校验


def check_file(path: str) -> dict:
    try:
        with open(path, "rb") as f:
            raw_bytes = f.read()
    except OSError as e:
        return {"ok": False, "errors": ["读不出文件：%s" % e], "warnings": []}
    rep = check_text(raw_bytes.decode("utf-8", errors="replace"))
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        rep["errors"].insert(0, "文件带 UTF-8 BOM，部分日历客户端会解析失败。")
        rep["ok"] = False
    return rep


def check_text(raw: str) -> dict:
    errors, warns = [], []
    raw_bytes = raw.encode("utf-8")

    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        errors.append("文件带 UTF-8 BOM，部分日历客户端会解析失败。")
    if "\r\n" not in raw:
        warns.append("没有 CRLF 换行（标准要求 CRLF，多数客户端仍可接受）。")

    phys = [l for l in raw.replace("\r\n", "\n").split("\n") if l != ""]
    for i, ln in enumerate(phys, 1):
        if len(ln.encode("utf-8")) > LINE_LIMIT:
            errors.append("第 %d 行超过 %d 字节，未正确折行。" % (i, LINE_LIMIT))

    logical = [l for l in unfold_text(raw) if l.strip()]
    if logical[:1] != ["BEGIN:VCALENDAR"]:
        errors.append("文件没有以 BEGIN:VCALENDAR 开头。")
    if logical[-1:] != ["END:VCALENDAR"]:
        errors.append("文件没有以 END:VCALENDAR 结尾。")

    events, cur = [], None
    for ln in logical:
        if ln == "BEGIN:VEVENT":
            cur = []
        elif ln == "END:VEVENT":
            if cur is None:
                errors.append("有 END:VEVENT 没有对应的 BEGIN:VEVENT。")
            else:
                events.append(cur)
            cur = None
        elif cur is not None:
            cur.append(ln)
    if cur is not None:
        errors.append("有 VEVENT 没有闭合。")

    uids, stamps = [], []
    for ev in events:
        fields = {}
        for ln in ev:
            k, _, v = ln.partition(":")
            fields.setdefault(k.strip(), v)
        for req in ("UID", "DTSTAMP", "DTSTART", "SUMMARY"):
            if req not in fields:
                errors.append("有 VEVENT 缺 %s（%s）" % (req, fields.get("SUMMARY", "?")))
        uids.append(fields.get("UID", ""))
        stamps.append(fields.get("DTSTAMP", ""))

        dtstart, dtend = fields.get("DTSTART", ""), fields.get("DTEND", "")
        if dtstart and dtend:
            try:
                if from_compact(dtend) <= from_compact(dtstart):
                    errors.append("DTEND 不晚于 DTSTART：%s" % fields.get("SUMMARY", "?"))
            except ValueError:
                errors.append("DTSTART/DTEND 格式不对：%s" % fields.get("SUMMARY", "?"))

        if fields.get("DTSTART", "").endswith("Z"):
            errors.append("DTSTART 带了 Z（本技能用浮动时间）：%s" % fields.get("SUMMARY", "?"))

        rrule = fields.get("RRULE", "")
        if rrule:
            m = re.search(r"UNTIL=([0-9TZ]+)", rrule)
            if m and m.group(1).endswith("Z"):
                errors.append("RRULE 的 UNTIL 带了 Z，与浮动 DTSTART 不匹配：%s"
                              % fields.get("SUMMARY", "?"))
            m2 = re.search(r"BYDAY=([A-Z,]+)", rrule)
            if m2 and dtstart:
                try:
                    wd = WEEKDAY[from_compact(dtstart).weekday()]
                    if wd not in m2.group(1).split(","):
                        errors.append("BYDAY 与 DTSTART 的星期不一致：%s" % fields.get("SUMMARY", "?"))
                except ValueError:
                    pass
            if m and dtstart:
                try:
                    if from_compact(m.group(1)) < from_compact(dtstart):
                        errors.append("UNTIL 早于 DTSTART：%s" % fields.get("SUMMARY", "?"))
                except ValueError:
                    pass

        for key in ("SUMMARY", "LOCATION", "DESCRIPTION"):
            v = fields.get(key)
            if v is None:
                continue
            scan = re.sub(r"\\[\\;,n]", "", v)
            if re.search(r"[,;]", scan) or "\\" in scan:
                warns.append("%s 里可能有未转义的半角 , ; \\：%s"
                             % (key, fields.get("SUMMARY", "?")))

    if len(uids) != len(set(uids)):
        dup = sorted({u for u in uids if uids.count(u) > 1})
        errors.append("文件内 UID 重复：%s（Google 会就地覆盖，等于丢事件）" % ", ".join(dup))
    for u, s in zip(uids, stamps):
        stem = s.rstrip("Z")
        if u and stem and stem in u:
            errors.append("UID 里含生成时间戳（旧方案遗留），Google 重导会堆重复：%s" % u)

    return {"ok": not errors, "errors": errors, "warnings": warns,
            "events": len(events)}


def cmd_validate(args) -> int:
    """校验单个 .ics，或一个目录里的全部 .ics。

    接受目录是必要的：超长中文文件名在 bash 里连 test -f 都失败，
    没法当参数传进来，只能让脚本自己用 os.listdir 去找。
    """
    target = args.file
    if os.path.isdir(target):
        files = [os.path.join(target, n) for n in sorted(os.listdir(target))
                 if n.lower().endswith(".ics")]
        if not files:
            print(json.dumps({"ok": True, "note": "目录里没有 .ics",
                              "dir": target}, ensure_ascii=False, indent=2))
            return 0
    else:
        files = [target]

    bad = 0
    out = []
    for p in files:
        rep = check_file(p)
        rep["file"] = p
        if not rep["ok"]:
            bad += 1
        out.append(rep)

    if len(out) == 1:
        print(json.dumps(out[0], ensure_ascii=False, indent=2))
    else:
        print(json.dumps({"ok": bad == 0, "checked": len(out), "failed": bad,
                          "files": out}, ensure_ascii=False, indent=2))
    return 0 if bad == 0 else 1


# ---------------------------------------------------------------- 台账回填


def parse_ics_events(path: str) -> list:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        raw = f.read()
    out, cur = [], None
    for ln in unfold_text(raw):
        if ln == "BEGIN:VEVENT":
            cur = {}
        elif ln == "END:VEVENT":
            if cur is not None:
                out.append(cur)
            cur = None
        elif cur is not None:
            k, _, v = ln.partition(":")
            k = k.strip()
            if k in cur:
                continue
            v = re.sub(r"\\n", "\n", v)
            v = re.sub(r"\\([\\;,])", r"\1", v)
            cur[k] = v
    return out


def cmd_ledger_sync(args) -> int:
    ledger, warn = load_ledger(args.ledger)
    have = {e.get("uid") for e in ledger.get("events", [])}
    added, scanned = [], []

    for name in sorted(os.listdir(args.dir)):
        if not name.lower().endswith(".ics"):
            continue
        p = os.path.join(args.dir, name)
        if not os.path.isfile(p):
            continue
        scanned.append(name)
        try:
            mtime = datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%d")
        except OSError:
            mtime = args.today
        for ev in parse_ics_events(p):
            uid = ev.get("UID")
            start, end = ev.get("DTSTART"), ev.get("DTEND")
            if not uid or not start:
                continue
            if uid in have:
                continue
            try:
                s = dash(from_compact(start))
                e = dash(from_compact(end)) if end else s
            except ValueError:
                continue
            entry = {"uid": uid, "start": s, "end": e,
                     "title": ev.get("SUMMARY", ""), "location": ev.get("LOCATION", ""),
                     "added": mtime, "source": "bootstrap:" + name}
            if ev.get("RRULE"):
                entry["rrule"] = ev["RRULE"]
            ledger["events"].append(entry)
            have.add(uid)
            added.append(entry)

    if not args.dry_run and added:
        save_ledger(args.ledger, ledger)

    print(json.dumps({"ok": True, "scanned": scanned, "added": len(added),
                      "ledger": args.ledger, "warning": warn,
                      "events": [{"uid": a["uid"], "start": a["start"],
                                  "title": a["title"], "source": a["source"]}
                                 for a in added]},
                     ensure_ascii=False, indent=2))
    return 0


# ---------------------------------------------------------------- 命名


def cmd_outpath(args) -> int:
    names = [n for n in (args.names or "").split("\u0001") if n]
    fn, truncated = build_filename(args.date, args.end_date or args.date, names)
    print(json.dumps({"filename": fn, "path": resolve_path(args.dir, fn),
                      "truncated": truncated}, ensure_ascii=False, indent=2))
    return 0


# ---------------------------------------------------------------- 入口


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="calendar-manager 机械层")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="事件 JSON -> .ics")
    b.add_argument("--in", dest="input", required=True)
    b.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
    b.add_argument("--ledger", default=DEFAULT_LEDGER)
    b.add_argument("--dry-run", action="store_true")
    b.add_argument("--keep-in", dest="input_cleanup", action="store_false", default=True)
    b.add_argument("--no-open", dest="no_open", action="store_true",
                   help="生成后不用系统默认程序打开文件（默认会打开）")
    b.set_defaults(func=cmd_build)

    v = sub.add_parser("validate", help="校验 .ics")
    v.add_argument("file")
    v.set_defaults(func=cmd_validate)

    s = sub.add_parser("ledger-sync", help="从已有 .ics 回填台账")
    s.add_argument("--dir", default=DEFAULT_OUT_DIR)
    s.add_argument("--ledger", default=DEFAULT_LEDGER)
    s.add_argument("--today", default=now_hkt().strftime("%Y-%m-%d"))
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_ledger_sync)

    o = sub.add_parser("outpath", help="算一个不重名的输出文件名")
    o.add_argument("--dir", default=DEFAULT_OUT_DIR)
    o.add_argument("--date", default=now_hkt().strftime("%Y-%m-%d"))
    o.add_argument("--end-date", dest="end_date", default=None,
                   help="覆盖范围的结束日；缺省与 --date 相同")
    o.add_argument("--names", default="", help="事件名，用 \\x01 分隔")
    o.set_defaults(func=cmd_outpath)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
