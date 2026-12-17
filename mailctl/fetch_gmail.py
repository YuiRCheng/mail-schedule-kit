#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetch_gmail.py —— 从 Gmail 读取收件箱邮件；索引进终端，全文落盘。

它是 fetch-mail.ps1 的 Gmail 版：**输出格式完全一致**，所以 mail-digest 后面
那整条流水线（五板块分类、-From 切片、摘要文件、附录）一行都不用改。

    === 邮件清单 · 2026-09-16（周三） · 共 8 封 ===

    [1] 2026-09-16 14:58 | Student Enrichment Team (SET) <fbe.MasterEnrichment@hku.hk>
        主题: [CONFIRMATION & ZOOM LINK] ...
        附件: image.png
        预览: Dear Students, ...

用法:
  python fetch_gmail.py                              默认：对比 日程库.db 的 emails 表，只读库里没有的新邮件
  python fetch_gmail.py --date 2026-09-16            只读这一天（重读/补读）
  python fetch_gmail.py --date 2026-09-14 --days 4   读 9/14 起 4 天
  python fetch_gmail.py --since "2026-09-10 22:00"   显式起点读到现在
  python fetch_gmail.py --from <dump> --only 2,3     从 dump 切片，完全不连 Gmail
  python fetch_gmail.py --date 2026-09-16 --full     终端直接吐全文

两条硬规则:

  1) 默认是「增量模式」——**存量在 日程库.db 的 emails 表里**：取回全部 UID，
     库里已有的跳过，没见过的（且 UID ≥ 基线）就是新邮件，取正文并写回 emails 表。
     这样不再按「从某天 0 点起到现在」的日期窗读，延迟到达 / 漏跑几天的邮件都不会漏。
     显式 --date / --since 是重读某一段的逃生口；--from 锚在 dump 上。
  2) 失败方向一律选「重复」不选「丢失」：读失败 / 连接失败 → 立刻退出，
     什么都不推进。写库用 INSERT OR IGNORE，重读同一天不会覆盖已有记录。

成本模型（2026-09-17 实测，这决定了整个脚本怎么写）:

  这条链路**每条 IMAP 命令固定约 10.2 秒**，与命令类型和数据量都无关——
  NOOP 是 10.2 秒，取 50KB 和取 300KB 都是 10.2 秒，取 1 封和取 22 封
  也都是 10.2 秒。CONNECT 和 LOGIN 例外（各约 0.5 秒）。

  **所以唯一的成本单位是命令条数，扛多少数据不要钱。** 现在固定 3 条：

      SELECT                      10s
      UID FETCH 1:*  (头部)        10s   ← 同时枚举全部 UID，替代 SEARCH ALL
      UID FETCH <窗口内 UID> (正文) 10s   ← 一条命令吃完，不分批

  由此推出的两条设计约束：
  - 能用一条命令做完的，绝不拆成两条（SEARCH 是白送的一条，已删）。
  - 正文不分批：25 封/批的旧写法在超过 25 封的日子会多花 10 秒/批。
"""

import email
import email.header
import email.utils
import html as html_mod
import imaplib
import json
import os
import re
import sqlite3
import sys
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))

try:
    from . import config as _appcfg
except Exception:  # pragma: no cover
    import config as _appcfg  # type: ignore

DEFAULT_DUMPDIR = ""  # 运行时取 config.dumps_dir()

# 通道表。默认永远是 gmail —— 163 只有在命令行显式给 --account 163 时才会连。
ACCOUNTS = {
    "gmail": {
        "host": "imap.gmail.com",
        "port": 993,
        "conf": "gmail.json",
    },
    "163": {
        "host": "imap.163.com",
        "port": 993,
        "conf": "mail163.json",
        "need_id": True,      # 网易强制登录后先发 ID，否则一律 Unsafe Login
        "one_by_one": True,   # 单条 FETCH 有字节上限，批量会直接断连
        "no_filter": True,    # 整个邮箱都是求职信，不做域名过滤
    },
}
DEFAULT_ACCOUNT = "gmail"

# 每封正文最多取前 300KB。正文永远排在附件前面，所以这个上限足够还原全部
# 正文，又不用把海报 png / 企业挂的 PDF 一起搬下来。
BODY_LIMIT = 300000

HEADER_FIELDS = "(UID BODY.PEEK[HEADER.FIELDS (DATE FROM TO SUBJECT MESSAGE-ID RETURN-PATH)])"

# 只把这些域名的邮件当成"要读的邮件"。Gmail 收件箱里混着私人邮件
# （McDonald's、foodpanda、Telegram 验证码……），不过滤会全部混进摘要。
# 163.com 是你用来收企业校招信的那个邮箱——那类信你在手动转，不能漏。
DEFAULT_INCLUDE = ["hku.hk", "163.com", "pingan.com"]

DOW = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------

def out(s=""):
    sys.stdout.write(str(s) + "\n")


def die(msg, code=1):
    out("")
    out("ERROR: " + msg)
    sys.exit(code)


def decode_hdr(raw):
    if not raw:
        return ""
    try:
        parts = email.header.decode_header(raw)
    except Exception:
        return str(raw)
    buf = []
    for text, enc in parts:
        if isinstance(text, bytes):
            for e in (enc, "utf-8", "gb18030", "big5", "latin-1"):
                if not e:
                    continue
                try:
                    buf.append(text.decode(e))
                    break
                except Exception:
                    continue
            else:
                buf.append(text.decode("utf-8", errors="replace"))
        else:
            buf.append(text)
    return "".join(buf).strip()


def clean_body(b):
    if not b:
        return ""
    b = b.replace("\r\n", "\n").replace("\r", "\n")
    b = "\n".join(line.rstrip() for line in b.split("\n"))
    b = re.sub(r"\n{3,}", "\n\n", b)
    return b.strip()


def html_to_text(h):
    h = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>", "\n", h)
    h = re.sub(r"(?i)</(p|div|tr|li|h[1-6]|table)>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = html_mod.unescape(h)
    h = re.sub(r"[ \t\xa0]+", " ", h)
    h = re.sub(r"\n\s*\n\s*\n+", "\n\n", h)
    return h.strip()


def parse_when(s):
    """'2026-09-16' 或 '2026-09-16 14:30' -> naive datetime；解析不了返回 None"""
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def local_dt(date_hdr):
    """邮件 Date 头 -> 本地时区的 aware datetime；解析不了返回 None"""
    try:
        dt = email.utils.parsedate_to_datetime(date_hdr)
    except Exception:
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone()




# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------

def load_conf(account=DEFAULT_ACCOUNT):
    if account != "gmail":
        acct = ACCOUNTS[account]
        conf_path = os.path.join(_appcfg.data_dir(), acct["conf"])
        if not os.path.exists(conf_path):
            die("找不到配置文件: %s" % conf_path)
        with open(conf_path, "r", encoding="utf-8") as f:
            c = json.load(f)
        addr = (c.get("address") or "").strip()
        pw = (c.get("app_password") or c.get("auth_code") or "").strip().replace(" ", "")
        if not addr or not pw:
            die("%s 里缺少 address / auth_code" % acct["conf"])
        return addr, pw, [], (c.get("label") or "").strip(), True
    g = (_appcfg.load_config().get("gmail") or {})
    addr = (g.get("address") or "").strip()
    pw = (g.get("app_password") or "").strip().replace(" ", "")
    if not addr or not pw:
        die("还没配置邮箱：请打开设置页填写 Gmail 地址和应用专用密码")
    label = (g.get("label") or "").strip()
    domains = g.get("include_domains") or []
    if g.get("no_filter", True) or not domains:
        return addr, pw, [], label, True
    return addr, pw, [d.lower() for d in domains], label, False


# --------------------------------------------------------------------------
# 模式一：从已有 dump 切片（不连 Gmail）
# --------------------------------------------------------------------------

def slice_from_dump(dump_path, only_str, outdir):
    if not os.path.exists(dump_path):
        die("找不到 dump 文件: %s" % dump_path)

    with open(dump_path, "r", encoding="utf-8", errors="replace") as f:
        raw = f.read()
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    lines = raw.split("\n")

    header_line = ""
    starts = []
    for i, line in enumerate(lines):
        if not header_line and line.startswith("=== "):
            header_line = line
        m = re.match(r"^--- \[(\d+)\] ---$", line)
        if m:
            starts.append((int(m.group(1)), i))

    if not starts:
        die("该文件里没有邮件块（--- [N] ---）: %s" % dump_path)

    blocks = {}
    for k, (idx, s) in enumerate(starts):
        e = starts[k + 1][1] - 1 if k + 1 < len(starts) else len(lines) - 1
        while e > s and lines[e].strip() == "":
            e -= 1
        blocks[idx] = lines[s:e + 1]

    want = set()
    if only_str:
        for tok in only_str.split(","):
            tok = tok.strip()
            if tok.isdigit():
                want.add(int(tok))

    picked = sorted(n for n in blocks if not want or n in want)
    if not picked:
        die("--only 指定的序号在 dump 里不存在。该 dump 的序号范围是 1 - %d" % len(starts))

    if header_line:
        new_header = re.sub(r"· 共 (\d+) 封 ===$", "· 已筛选 %d 封（原共 \\1 封）===" % len(picked), header_line)
    else:
        new_header = "=== 邮件清单 · 已筛选 %d 封 ===" % len(picked)

    emit = [new_header, ""]
    for n in picked:
        emit.extend(blocks[n])
        emit.append("")

    text = "\n".join(emit)
    out(text)

    if outdir:
        base = os.path.splitext(os.path.basename(dump_path))[0]
        if base.startswith("dump-"):
            base = base[5:]
        if not os.path.isdir(outdir):
            os.makedirs(outdir, exist_ok=True)
        p = os.path.join(outdir, "邮件-%s.md" % base)
        # 带 BOM：SKILL.md 里拼接附录时用 tail -c +4 跳过前 3 字节
        with open(p, "w", encoding="utf-8-sig", newline="") as f:
            f.write(text + "\r\n")
        out("")
        out("（已保存: %s）" % p)


# --------------------------------------------------------------------------
# 模式二：从 Gmail 取信
# --------------------------------------------------------------------------

def id_command(M):
    """NetEase 要求登录后先发 ID，否则后续命令一律回 Unsafe Login。"""
    imaplib.Commands.setdefault("ID", ("AUTH", "SELECTED"))
    typ, dat = M._simple_command(
        "ID", '("name" "mail-digest" "version" "1.0" "vendor" "local")')
    M._untagged_response(typ, dat, "ID")


def select_mailbox(M, label):
    if label:
        typ, _ = M.select('"%s"' % label, readonly=True)
        if typ != "OK":
            die("打不开标签 %r。检查 gmail.json 里的 label，或先去掉它（改用域名过滤）。" % label)
        return "标签 %s" % label
    typ, _ = M.select("INBOX", readonly=True)
    if typ != "OK":
        die("打不开 INBOX")
    return "INBOX"


def close_quietly(M):
    """直接断开，不发 LOGOUT。

    LOGOUT 要等一次往返（约 10 秒）才能确认，而这时该读的都读完了、该落盘的
    也都落盘了，没必要为一句道别再等十秒。服务端会自行清理这个只读连接。
    """
    try:
        M.shutdown()
    except Exception:
        pass


def parse_header_block(text):
    """从一段 RFC822 头部文本里抽出六个字段。"""
    def get(name):
        m = re.search(r"(?im)^%s:\s*(.*(?:\n[ \t].*)*)" % name, text)
        return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""

    return {
        "date_raw": get("Date"),
        "frm": decode_hdr(get("From")),
        "to": decode_hdr(get("To")),
        "subj": decode_hdr(get("Subject")),
        "msgid": get("Message-ID"),
        "rpath": get("Return-Path"),
    }


def list_headers(M):
    """一条命令取回收件箱里**全部**邮件的 UID + 头部，返回 dict 列表。

    `UID FETCH 1:*` 里的 `1:*` 就是"全部 UID"的通配语法，响应里每条都自带
    自己的 UID——所以这一条命令同时干了枚举 UID 和取头部两件事。旧写法先用
    `UID SEARCH ALL` 枚举、再分批取头部，等于白送一条命令（10 秒）。

    实测 525 封头部一次取回 10.7 秒，和单发一条 SEARCH 同价。既然封数不影响
    耗时，就不分批、不缓存：**每次都是这个数，冷启动不退化，也没有任何状态
    文件可以失真或过期。**

    这里**不能**改成 `SEARCH SINCE <起点>` 来省候选——理由见 main() 里的注释。
    """
    try:
        typ, d = M.uid("FETCH", "1:*", HEADER_FIELDS)
    except Exception as e:
        die("取头部失败: %s: %s" % (type(e).__name__, e))
    if typ != "OK":
        die("取头部被服务器拒绝: %s" % typ)

    rows = []
    for item in d:
        if not isinstance(item, tuple):
            continue
        mu = re.search(r"UID (\d+)", item[0].decode("utf-8", errors="replace"))
        if not mu:
            continue
        rec = parse_header_block(item[1].decode("utf-8", errors="replace"))
        rec["uid"] = int(mu.group(1))
        rec["dt"] = local_dt(rec["date_raw"])
        rows.append(rec)
    return rows


def domain_ok(row, domains):
    blob = " ".join([row["frm"], row["to"], row["subj"], row["rpath"], row["msgid"]]).lower()
    return any(d in blob for d in domains)


def short_from(frm):
    """'Foo Bar <a@b.com>' -> 'b.com'。取不出域名就返回原文前 40 字。"""
    m = re.search(r"@([\w.-]+)", frm or "")
    if m:
        return m.group(1).lower()
    return (frm or "?")[:40]


def fetch_message(M, uid, limit=BODY_LIMIT):
    """单封兜底取正文（前 limit 字节）。

    带大附件的邮件（PwC 那封挂了 6 个 PDF、各类海报 png）整封拉下来要传好几 MB。
    正文永远排在附件前面，所以取前 300KB 足够还原全部正文，又不用把附件搬一遍。
    这条路径只在批量取信缺封时才走。
    """
    typ, d = M.uid("FETCH", str(uid), "(BODY.PEEK[]<0.%d>)" % limit)
    for part in d:
        if isinstance(part, tuple):
            return part[1]
    return None


def fetch_messages(M, uids, limit=BODY_LIMIT, one_by_one=False):
    """一条命令取回全部正文，返回 {uid: bytes}。

    **不分批。** 实测这条链路每条 IMAP 命令固定约 10.2 秒，与数据量无关——
    取 1 封和取 22 封都是 10.5 秒，取 50KB 和取 300KB 也一样。所以按 25 封
    一批的唯一效果，是让超过 25 封的日子每多一批多花 10 秒。把全部 UID 用
    逗号拼进同一条 FETCH，无论多少封都只花一条命令的时间。

    整条命令失败、或响应里缺某一封时，退回逐封 fetch_message 补齐——
    本 skill 的失败方向一律选「重复」不选「丢失」，宁可最坏慢，也不静默缺封。
    """
    got = {}
    want = set(uids)
    if not want:
        return got

    # 163：单条 FETCH 的字节数有上限，多条拼一起会被服务器直接掐断连接
    # （ConnectionResetError），所以这条通道一律逐封取。
    if one_by_one:
        for u in uids:
            r = fetch_message(M, u, limit)
            if r is not None:
                got[u] = r
        return got

    # 注意是 <0.N>（从第 0 字节起取 N 字节），不是 <N>（从第 N 字节起取到末尾）
    fields = "(BODY.PEEK[]<0.%d>)" % limit
    try:
        typ, d = M.uid("FETCH", ",".join(str(u) for u in uids), fields)
    except Exception:
        typ, d = "NO", []
    if typ != "OK":
        d = []
    for item in d:
        if not isinstance(item, tuple):
            continue
        mu = re.search(r"UID (\d+)", item[0].decode("utf-8", errors="replace"))
        if not mu:
            continue
        uid = int(mu.group(1))
        # 只接受非空字面量：空的说明这封没取到，留给下面的回退去补
        if uid in want and item[1]:
            got[uid] = item[1]

    missing = [u for u in uids if u not in got]
    if missing:
        out("（%d 封没随批量取回，逐封重取中…）" % len(missing))
        for u in missing:
            r = fetch_message(M, u, limit)
            if r is not None:
                got[u] = r
    return got


def extract(msg):
    """从 MIME 里取出 正文(优先 text/plain)、附件名、收件人"""
    text = html = None
    for part in msg.walk():
        if part.is_multipart():
            continue
        ct = part.get_content_type()
        if ct not in ("text/plain", "text/html"):
            continue
        try:
            payload = part.get_payload(decode=True) or b""
            charset = part.get_content_charset() or "utf-8"
            s = payload.decode(charset, errors="replace")
        except Exception:
            continue
        if ct == "text/plain" and text is None:
            text = s
        elif ct == "text/html" and html is None:
            html = s
    if text and text.strip():
        body = clean_body(text)
    elif html:
        body = clean_body(html_to_text(html))
    else:
        body = "(无法读取正文)"

    atts = []
    for part in msg.walk():
        fn = part.get_filename()
        if fn:
            atts.append(decode_hdr(fn))
    return body, atts


# --------------------------------------------------------------------------
# 日程库（日程库.db 的 emails 表）：已读邮件的存量库
# --------------------------------------------------------------------------
# 默认「增量模式」靠它做两件事：
#   1) 读：emails 表里已有的 UID 全部跳过，库里没有的才是新邮件；
#   2) 写：本次取到正文的邮件按 INSERT OR IGNORE 写进去，下次对比就不会重复读。
# 这些邮件也会直接显示在「日程控制台」的邮件页里（它读同一张表）。
#
# 基线（floor）：库是 2026-12-13 才建的，里面最早只有 uid 1185 那批；
# 收件箱更早的历史邮件不该被当成「新邮件」反复抓。所以 meta 表里存一个
# mail_uid_floor:<account>，只把 uid >= floor 且不在库里的当作新邮件。
# floor 第一次使用时取库里该账号的最小 UID，之后不再变。

DB_DEFAULT = ""  # 运行时取 config.db_path()

# ---- 本地规则摘要（与 日程控制台.pyw 的 rule_digest 同一套，写库时填 summary/category）----
RE_D_DATE = re.compile(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})日?")
RE_MD = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日")
RE_EN_DMY = re.compile(
    r"(?<!\d)(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?,?\s+(20\d{2})",
    re.I)
RE_EN_MDY = re.compile(
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2}),?\s+(20\d{2})",
    re.I)
RE_HHMM = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
EN_MON = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}

DEADLINE_WORDS = ("deadline", "due", "截止", "close", "closes", "before", "前完成",
                  "前提交", "前报名", "报名截止", "apply by", "submit by", "no later than")
EVENT_WORDS = ("date", "time", "日期", "时间", "举行", "workshop", "seminar", "talk",
               "session", "on-campus", "venue", "location", "地点")

CAT_WORDS = [
    ("报名失败", ("waitlist", "quota full", "is full", "now full", "fully booked",
                  "名额已满", "no longer accept", "已满")),
    ("报名确认", ("confirmation", "confirmed", "报名成功", "registered successfully",
                  "successfully registered", "名额已保留", "registration is successful")),
    ("测评/笔试", ("assessment", "online test", "aptitude", "笔试", "测评", "shl",
                  "hirevue", "北森", "智鼎", "gba", "ot invitation")),
    ("可报名", ("register", "registration", "报名", "sign up", "call for applications",
                "apply now", "open for registration", "enrol", "enroll")),
]


def _clip(text, n):
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[:n - 1] + "…"


def _hit_words(low, words):
    for w in words:
        if re.fullmatch(r"[a-z0-9 ]+", w):
            if re.search(r"\b" + re.escape(w) + r"\b", low):
                return True
        elif w in low:
            return True
    return False


def _date_variants(text):
    found = []
    for y, m, d in RE_D_DATE.findall(text):
        try:
            found.append(datetime.date(int(y), int(m), int(d)))
        except ValueError:
            pass
    for m, d in RE_MD.findall(text):
        try:
            found.append(datetime.date(datetime.date.today().year, int(m), int(d)))
        except ValueError:
            pass
    for d, mon, y in RE_EN_DMY.findall(text):
        try:
            found.append(datetime.date(int(y), EN_MON[mon[:3].lower()], int(d)))
        except (ValueError, KeyError):
            pass
    for mon, d, y in RE_EN_MDY.findall(text):
        try:
            found.append(datetime.date(int(y), EN_MON[mon[:3].lower()], int(d)))
        except (ValueError, KeyError):
            pass
    return found


def _find_date_with_words(text, words):
    today = datetime.date.today()
    low = text.lower()
    found = []
    for m in re.finditer(r"20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}日?|"
                         r"(?<!\d)\d{1,2}\s*月\s*\d{1,2}\s*日|"
                         r"(?<!\d)\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+20\d{2}|"
                         r"[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+20\d{2}", text):
        ctx = low[max(0, m.start() - 90): m.end() + 90]
        if not any(w in ctx for w in words):
            continue
        for d in _date_variants(m.group(0)):
            if d >= today:
                t = RE_HHMM.search(text[max(0, m.start() - 10): m.end() + 30])
                found.append((d, t))
    if not found:
        return ""
    d, t = min(found, key=lambda x: x[0])
    if t:
        return "%s %02d:%02d" % (d.isoformat(), int(t.group(1)), int(t.group(2)))
    return d.isoformat()


def rule_digest(subject, body):
    text = (subject or "") + "\n" + (body or "")
    low = text.lower()
    cat = "行政通知"
    for name, words in CAT_WORDS:
        if _hit_words(low, words):
            cat = name
            break
    deadline = _find_date_with_words(text, DEADLINE_WORDS)
    event_time = ""
    if cat in ("可报名", "报名确认", "测评/笔试"):
        event_time = _find_date_with_words(text, EVENT_WORDS)
        if event_time and event_time == deadline:
            event_time = ""
    subj = re.sub(r"^\s*(\[[^\]]+\]\s*)+", "", subject or "").strip()
    sentences = []
    for line in (body or "").split("\n"):
        line = re.sub(r"https?://\S+", "", line).strip(" -•*\t")
        if len(line) < 12:
            continue
        if re.match(r"(?i)^(dear|hi|hello|亲爱的|你好|unsubscribe|copyright|this email)", line):
            continue
        sentences.append(line)
        if len(" ".join(sentences)) > 120:
            break
    lead = _clip(" ".join(sentences), 120) or "（正文为空）"
    bits = ["〔%s〕%s" % (cat, subj or "（无主题）")]
    if deadline:
        bits.append("截止 %s" % deadline)
    elif event_time:
        bits.append("时间 %s" % event_time)
    summary = "；".join(bits) + "。" + lead
    action = ""
    if cat in ("报名确认", "可报名", "测评/笔试") or deadline:
        action = "查看邮件正文并处理"
    return summary, cat, action, deadline, event_time


def db_state(db_path, account):
    """读日程库：返回 {'known': set(uid), 'floor': int|None, 'last_dt': str|None}。

    库或 emails 表不存在时返回 None；emails 表为空时 floor=None。
    """
    if not db_path or not os.path.exists(db_path):
        return None
    try:
        conn = sqlite3.connect(db_path, timeout=10)
    except Exception:
        return None
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='emails'").fetchone()
        if not has:
            return None
        known = set()
        # summary_kind='watch' / 'pending' 是后台监听（mail_watch.py）自动入库、
        # 还没被 AI 流水线处理完的行：不算「已读」，读邮件时仍要捞出来。
        for (u,) in conn.execute(
                "SELECT uid FROM emails WHERE account=?"
                " AND COALESCE(summary_kind,'') NOT IN ('watch','pending')", (account,)):
            try:
                known.add(int(u))
            except (TypeError, ValueError):
                pass
        floor = None
        try:
            row = conn.execute("SELECT value FROM meta WHERE key=?",
                               ("mail_uid_floor:" + account,)).fetchone()
            if row and str(row[0]).strip().isdigit():
                floor = int(str(row[0]).strip())
        except Exception:
            pass
        if floor is None:
            try:
                r = conn.execute("SELECT MIN(uid) FROM emails WHERE account=?",
                                 (account,)).fetchone()
                if r and r[0] is not None:
                    floor = int(r[0])
            except Exception:
                pass
            if floor is not None:
                try:
                    conn.execute(
                        "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
                    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                                 ("mail_uid_floor:" + account, str(floor)))
                    conn.commit()
                except Exception:
                    pass
        last_dt = None
        try:
            last_dt = conn.execute(
                "SELECT MAX(dt) FROM emails WHERE account=?", (account,)).fetchone()[0]
        except Exception:
            pass
        return {"known": known, "floor": floor, "last_dt": last_dt}
    except Exception:
        return None
    finally:
        conn.close()


def db_save(db_path, account, items, summary_kind="rule"):
    """把本次取到正文的邮件写进 emails 表。返回新增条数；失败返回 -1。

    冲突处理：已存在的行默认不动（等价于旧的 INSERT OR IGNORE）；唯一例外是
    后台监听写的 summary_kind='watch' 预览行——正式读邮件碰到它时升级成 rule
    （或 ai），从此算「已读」。mail_watch.py 自己写 watch 行。
    """
    if not items:
        return 0
    if not db_path or not os.path.exists(db_path):
        return -1
    try:
        conn = sqlite3.connect(db_path, timeout=10)
    except Exception:
        return -1
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    added = 0
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS emails("
            "uid INTEGER PRIMARY KEY, account TEXT DEFAULT 'gmail',"
            "dt TEXT, day TEXT, frm TEXT, to_addr TEXT, subj TEXT,"
            "body TEXT, atts TEXT, summary TEXT, summary_kind TEXT,"
            "category TEXT, action TEXT, deadline TEXT, event_time TEXT,"
            "fetched_at TEXT, summary_at TEXT)")
        for it in items:
            summary, cat, action, deadline, event_time = rule_digest(
                it["subj"] or "", it["body"] or "")
            cur = conn.execute(
                "INSERT INTO emails(uid,account,dt,day,frm,to_addr,subj,"
                "body,atts,summary,summary_kind,category,action,deadline,event_time,"
                "fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(uid) DO UPDATE SET"
                " summary=excluded.summary, summary_kind=excluded.summary_kind,"
                " category=excluded.category, action=excluded.action,"
                " deadline=excluded.deadline, event_time=excluded.event_time,"
                " fetched_at=excluded.fetched_at"
                " WHERE emails.summary_kind IN ('watch','pending')",
                (it["uid"], account, it["dt"], it["day"], it["frm"], it["to_addr"],
                 it["subj"], it["body"], it["atts"], summary, summary_kind, cat,
                 action, deadline, event_time, stamp))
            if cur.rowcount and cur.rowcount > 0:
                added += 1
        conn.commit()
        return added
    except Exception as e:
        out("（写日程库失败，不影响本次摘要: %s: %s）" % (type(e).__name__, e))
        return -1
    finally:
        conn.close()


def main():
    args = sys.argv[1:]

    def opt(name, default=None):
        if name in args:
            i = args.index(name)
            if i + 1 < len(args):
                return args[i + 1]
        return default

    def flag(name):
        return name in args

    # ---- 模式一：dump 切片 ----
    dump_from = opt("--from")
    if dump_from:
        slice_from_dump(dump_from, opt("--only", ""), opt("--outdir", ""))
        return

    db_path = opt("--db") or _appcfg.db_path()
    max_per_day = int(opt("--max", 0))     # 0 = 不限流（默认）
    preview_chars = int(opt("--preview-chars", 300))
    body_chars = int(opt("--body-chars", 3000))
    dumpdir = opt("--dumpdir") or _appcfg.dumps_dir()
    outdir = opt("--outdir", "")
    full = flag("--full")
    no_filter = flag("--no-filter")
    label_override = opt("--label")

    account = (opt("--account") or DEFAULT_ACCOUNT).lower()
    if account not in ACCOUNTS:
        die("未知通道 --account %s。可选: %s" % (account, " / ".join(sorted(ACCOUNTS))))
    A = ACCOUNTS[account]

    addr, pw, domains, conf_label, no_filter_default = load_conf(account)
    label = label_override if label_override is not None else conf_label

    # ---- 定读取范围 ----
    # 默认 = 增量模式：对比 日程库.db 的 emails 表，只读库里没有的新邮件
    # （不再按「从某天 0 点起到现在」的日期窗读——那种读法会漏掉延迟到达/漏跑几天的信）。
    # 显式 --date / --since 仍然是重读某一段的逃生口。
    run_at = datetime.datetime.now()
    date_arg = opt("--date")
    since_arg = opt("--since")
    days = int(opt("--days", 1))
    db_mode = False
    fallback_window = False

    if date_arg and since_arg:
        die("--date 和 --since 不能同时给，二选一。")

    if not date_arg and not since_arg:
        db_mode = True
        range_label = "对比日程库 · 新邮件"
        file_label = "新邮件-" + run_at.strftime("%Y-%m-%d")
        start = end = None
    elif date_arg:
        start = parse_when(date_arg)
        if start is None:
            die("--date 格式不正确，应为 YYYY-MM-DD，实际收到: %s" % date_arg)
        if days < 1:
            days = 1
        end = start + datetime.timedelta(days=days)
        if days == 1:
            range_label = "%s（%s）" % (start.strftime("%Y-%m-%d"), DOW[start.weekday()])
            file_label = start.strftime("%Y-%m-%d")
        else:
            range_label = "%s（%s）起 %d 天" % (start.strftime("%Y-%m-%d"), DOW[start.weekday()], days)
            last = start + datetime.timedelta(days=days - 1)
            file_label = "%s至%s" % (start.strftime("%Y-%m-%d"), last.strftime("%Y-%m-%d"))
    else:
        start = parse_when(since_arg)
        if start is None:
            die("--since 格式不正确，应为 'YYYY-MM-DD' 或 'YYYY-MM-DD HH:mm'")
        end = run_at
        range_label = "%s → %s" % (start.strftime("%Y-%m-%d %H:%M"), end.strftime("%Y-%m-%d %H:%M"))
        file_label = end.strftime("%Y-%m-%d")

    # 非默认通道的 dump / 切片文件加前缀，免得和同一天的 Gmail dump 互相覆盖
    if account != "gmail":
        file_label = "%s-%s" % (account, file_label)

    # ---- 连服务器（默认 Gmail；163 只在 --account 163 时走）----
    try:
        M = imaplib.IMAP4_SSL(A["host"], A["port"])
    except Exception as e:
        die("连不上 %s IMAP（%s: %s）。\n"
            "      如果挂着代理，确认它开着。" % (account, type(e).__name__, e))
    try:
        M.login(addr, pw)
        if A.get("need_id"):
            id_command(M)
    except imaplib.IMAP4.error as e:
        if account == "163":
            die("163 登录被拒: %s\n"
                "       - 密码要用「客户端授权码」，不是登录密码\n"
                "       - 163 设置 → POP3/SMTP/IMAP → 开启 IMAP 服务" % e)
        die("Gmail 登录被拒: %s\n"
            "       - 必须是 16 位「应用专用密码」，不是 Google 账号密码\n"
            "       - Gmail 设置里要启用 IMAP\n"
            "       - 两步验证必须开着，应用专用密码才存在" % e)

    box = select_mailbox(M, label)

    # ---- 一条命令取回全部头部（`1:*` 同时枚举了全部 UID）----
    #
    # 这里**不能**改成 `SEARCH SINCE <起点>` 来省候选：SINCE 比的是 INTERNALDATE
    # （Gmail 收到的时间），本脚本要的是 Date 头（原始发出时间）。两者通常只差
    # 一段转发延迟，看着可以"往前留几天余量"来对齐——但那是假的：收件箱里真有
    # Date 头**晚于**到达时间的邮件（2026-09-17 实测到 UID 73，Date 头落在 9/16，
    # 到达却远在那之前）。这类邮件会被任何 SINCE 预筛直接切掉，留多少天余量都
    # 救不回来。而全量取头部本身就是一条命令 10 秒、封数不影响耗时，所以"预筛"
    # 既省不到时间，又是拿丢信换的，不做。
    rows = list_headers(M)

    if not rows:
        out("=== 邮件清单 · %s · 共 0 封 ===" % range_label)
        out("")
        out("收件箱是空的。")
        close_quietly(M)
        return

    # ---- 选出要读的邮件 ----
    # 增量模式：库里已有的 UID 全部跳过，只留 UID ≥ 基线 且不在 emails 表里的。
    # 显式 --date/--since：仍按 Date 头的时间窗筛。
    tz = datetime.datetime.now().astimezone().tzinfo
    db_acct = account if not label else "%s:%s" % (account, label)
    db_known_n = None
    if db_mode:
        st = db_state(db_path, db_acct)
        if st is None or st["floor"] is None:
            # 没有可对比的存量基线（库不存在 / emails 表为空）：退回按「昨天 + 今天」读一轮，
            # 这一轮读到的邮件会写进日程库，成为下次对比的起点。
            fallback_window = True
            out("（日程库暂无可对比的存量，退回按「昨天 + 今天」读取。）")
            start = (run_at - datetime.timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0)
            end = start + datetime.timedelta(days=2)
            s_aw = start.replace(tzinfo=tz)
            e_aw = end.replace(tzinfo=tz)
            kept = [r for r in rows if r["dt"] is not None and s_aw <= r["dt"] < e_aw]
        else:
            known, floor = st["known"], st["floor"]
            db_known_n = len(known)
            kept = [r for r in rows
                    if r["uid"] not in known and r["uid"] >= floor and r["dt"] is not None]
    else:
        s_aw = start.replace(tzinfo=tz)
        e_aw = end.replace(tzinfo=tz)
        kept = [r for r in rows if r["dt"] is not None and s_aw <= r["dt"] < e_aw]

    # ---- 域名过滤 ----
    # 跳过了哪些**发件域名**要报出来：这个名单是唯一能让某一路信静默消失的地方
    # （转发人换了邮箱、企业改成直投），只报个数字的话看不出来有没有误伤。
    before_filter = len(kept)
    skipped_domains = []
    if not no_filter and not no_filter_default and not label:
        kept_only, skipped = [], []
        for r in kept:
            (kept_only if domain_ok(r, domains) else skipped).append(r)
        kept = kept_only
        skipped_domains = sorted({short_from(r["frm"]) for r in skipped})
    dropped_by_filter = before_filter - len(kept)

    kept.sort(key=lambda r: r["dt"] or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc),
              reverse=True)

    # 按天限流
    total = len(kept)
    shown = []
    seen_per_day = {}
    dropped_days = []
    for r in kept:
        d = r["dt"].strftime("%Y-%m-%d") if r["dt"] else "?"
        seen_per_day[d] = seen_per_day.get(d, 0) + 1
        if max_per_day <= 0 or seen_per_day[d] <= max_per_day:
            shown.append(r)
        elif d not in dropped_days:
            dropped_days.append(d)

    dropped_count = total - len(shown)
    drop_note = ""
    if dropped_count > 0:
        drop_note = ("（共 %d 封；每天最多显示 %d 封，已省略 %d 封，涉及 %s；"
                     "需要更多请调大 --max，或设 --max 0 不限）"
                     % (total, max_per_day, dropped_count, "、".join(dropped_days)))

    # ---- 批量取正文（往返次数才是瓶颈，见 fetch_messages）----
    raw_map = fetch_messages(M, [r["uid"] for r in shown],
                             one_by_one=A.get("one_by_one", False))

    # ---- 逐封渲染 ----
    full_blocks = []
    index_lines = []
    save_items = []
    for i, r in enumerate(shown, 1):
        raw = raw_map.get(r["uid"])
        if raw is None:
            continue
        msg = email.message_from_bytes(raw)
        body, atts = extract(msg)
        raw_len = len(body)
        ts = r["dt"].strftime("%Y-%m-%d %H:%M") if r["dt"] else ""
        save_items.append({
            "uid": r["uid"], "dt": ts, "day": r["dt"].strftime("%Y-%m-%d") if r["dt"] else "",
            "frm": r["frm"], "to_addr": r["to"], "subj": r["subj"],
            "body": body, "atts": " | ".join(atts)})

        blk = ["--- [%d] ---" % i]
        if ts:
            blk.append("时间:   %s" % ts)
        blk.append("发件人: %s" % r["frm"])
        if r["to"]:
            blk.append("收件人: %s" % r["to"])
        blk.append("附件:   %s" % (" | ".join(atts) if atts else "无"))
        blk.append("主题:   %s" % r["subj"])
        blk.append("正文:")
        blk.extend("  " + ln for ln in body.split("\n"))
        full_blocks.append(blk)

        index_lines.append("[%d] %s | %s" % (i, ts, r["frm"]))
        index_lines.append("    主题: %s" % r["subj"])
        if atts:
            index_lines.append("    附件: %s" % " | ".join(atts))
        if raw_len > body_chars and not full:
            index_lines.append("    正文长度: %d 字符" % raw_len)
        prev = re.sub(r"<https?://[^>]*>", " ", body)
        prev = re.sub(r"https?://\S+", " ", prev)
        prev = re.sub(r"\s+", " ", prev).strip()
        if len(prev) > preview_chars:
            prev = prev[:preview_chars] + "…"
        index_lines.append("    预览: %s" % prev)
        index_lines.append("")

    # ---- 写回日程库（emails 表）：已读过的就不再算「新邮件」----
    saved_n = db_save(db_path, db_acct, save_items)

    header = "=== 邮件清单 · %s · 共 %d 封 ===" % (range_label, total)
    empty_msg = "对比日程库后没有新邮件。" if (db_mode and not fallback_window) else "该日期范围内没有收到邮件。"

    # ---- dump 落盘 ----
    dump = [header, ""]
    for b in full_blocks:
        dump.extend(b)
        dump.append("")
    if total == 0:
        dump.append(empty_msg)
    elif dropped_count > 0 and drop_note:
        dump.append(drop_note)

    dump_path = ""
    try:
        if not os.path.isdir(dumpdir):
            os.makedirs(dumpdir, exist_ok=True)
        dump_path = os.path.join(dumpdir, "dump-%s.md" % file_label)
        with open(dump_path, "w", encoding="utf-8", newline="") as f:
            f.write("\r\n".join(dump) + "\r\n")
    except Exception:
        dump_path = ""

    # ---- 终端输出 ----
    out(header)
    out("")
    if total == 0:
        out(empty_msg)
    elif full:
        for b in full_blocks:
            for ln in b:
                out(ln)
            out("")
    else:
        if dump_path:
            out("全文已落盘: %s" % dump_path)
            out("")
        for ln in index_lines:
            out(ln)
    if dropped_count > 0 and drop_note:
        out(drop_note)
        out("")
    if dump_path and not full:
        out('取指定几封的原文: --from "%s" --only 2,3,5' % dump_path)

    if dropped_by_filter > 0:
        out("")
        out("（另有 %d 封因不属于 %s 被跳过——那是你的私人邮件，不进摘要。"
            % (dropped_by_filter, "/".join(domains)))
        shown_domains = skipped_domains[:12]
        more = len(skipped_domains) - len(shown_domains)
        out("  被跳过的发件方: %s%s"
            % ("、".join(shown_domains), ("…（另有 %d 个）" % more) if more > 0 else ""))
        out("  这里面若出现该读的那一路，说明 include_domains 要加域名。）")
    if db_known_n is not None:
        out("")
        out("（对比日程库：已有 %d 封，本次新邮件 %d 封%s）"
            % (db_known_n, total, ("，已写入日程库 %d 封" % saved_n) if saved_n > 0 else ""))
    elif saved_n > 0:
        out("")
        out("（已写入日程库 emails 表：%d 封）" % saved_n)
    out("")
    out("（通道: %s / %s）" % (account, box))

    if outdir:
        if not os.path.isdir(outdir):
            os.makedirs(outdir, exist_ok=True)
        p = os.path.join(outdir, "邮件-%s.md" % file_label)
        with open(p, "w", encoding="utf-8-sig", newline="") as f:
            f.write("\r\n".join(dump) + "\r\n")
        out("（已保存: %s）" % p)

    close_quietly(M)


if __name__ == "__main__":
    main()
