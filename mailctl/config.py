# -*- coding: utf-8 -*-
"""配置与路径：唯一的事实来源。

- 程序配置固定放在 `%APPDATA%\\MailSchedule\\config.json`（可用环境变量 MAILSCHEDULE_HOME 覆盖）。
- 数据目录默认与配置同目录；也可以在 config.json 的 storage 段指向已有数据目录
  （例如沿用自己的 `日程库.db` / `日程日报.html` / `credentials/` / 台账文件）。
"""

import json
import os
import sys

APP_NAME = "MailSchedule"

DEFAULTS = {
    "ai": {
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "api_key": "",
        "timeout": 180,
    },
    "gmail": {
        "address": "",
        "app_password": "",
        "label": "",
        "no_filter": True,
    },
    "storage": {
        "data_dir": "",
        "db_file": "",
        "report_file": "",
        "ledger_file": "",
        "credentials_dir": "",
    },
    "ui": {
        "lang": "zh",
    },
    "watch": {
        "debounce_seconds": 40,
        "batch_size": 6,
        "idle_ttl_minutes": 15,
    },
    "report": {
        "title": "日程日报",
        "mirror_dir": "",
    },
    "autostart": False,
}


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def app_root():
    if is_frozen():
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def config_home():
    env = os.environ.get("MAILSCHEDULE_HOME")
    if env:
        return os.path.abspath(env)
    base = os.environ.get("APPDATA") or os.path.expanduser("~/.config")
    return os.path.join(base, APP_NAME)


def config_path():
    return os.path.join(config_home(), "config.json")


def _deep_merge(base, extra):
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v


def load_config():
    try:
        os.makedirs(config_home(), exist_ok=True)
    except Exception:
        pass
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        with open(config_path(), "r", encoding="utf-8") as f:
            stored = json.load(f)
        if isinstance(stored, dict):
            _deep_merge(cfg, stored)
    except Exception:
        pass
    return cfg


def save_config(cfg):
    os.makedirs(config_home(), exist_ok=True)
    tmp = config_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, config_path())


def _storage():
    try:
        s = load_config().get("storage") or {}
        return s if isinstance(s, dict) else {}
    except Exception:
        return {}


def data_dir():
    custom = (_storage().get("data_dir") or "").strip()
    if custom:
        return os.path.abspath(custom)
    return config_home()


def ensure_data_dir():
    d = data_dir()
    os.makedirs(d, exist_ok=True)
    if not (_storage().get("data_dir") or "").strip():
        for sub in ("credentials", "ics", "summaries", "dumps"):
            os.makedirs(os.path.join(d, sub), exist_ok=True)
    return d


def db_name():
    return (_storage().get("db_file") or "").strip() or "schedule.db"


def report_name():
    return (_storage().get("report_file") or "").strip() or "report.html"


def db_path():
    return os.path.join(ensure_data_dir(), db_name())


def html_path():
    return os.path.join(ensure_data_dir(), report_name())


def summaries_dir():
    return os.path.join(ensure_data_dir(), "summaries")


def dumps_dir():
    return os.path.join(ensure_data_dir(), "dumps")


def ics_dir():
    return os.path.join(ensure_data_dir(), "ics")


def ledger_path():
    custom = (_storage().get("ledger_file") or "").strip()
    if custom:
        return os.path.abspath(custom)
    return os.path.join(ics_dir(), "events-ledger.json")


def credentials_dir():
    custom = (_storage().get("credentials_dir") or "").strip()
    if custom:
        return os.path.abspath(custom)
    return os.path.join(ensure_data_dir(), "credentials")


def client_secret_path():
    return os.path.join(credentials_dir(), "client_secret.json")


def token_path():
    return os.path.join(credentials_dir(), "token.json")


def gcal_config_path():
    return os.path.join(ensure_data_dir(), "google_calendar.json")


def log_path(name):
    return os.path.join(ensure_data_dir(), name)


def asset_path(*parts):
    if is_frozen():
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        return os.path.join(base, "mailctl", *parts)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), *parts)


def load_gcal_config():
    p = gcal_config_path()
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {"version": 1, "calendars": {}, "notify": {"ntfy": {"server": "https://ntfy.sh", "topic": ""}}}


def config_status(cfg=None):
    cfg = cfg or load_config()
    ai = cfg.get("ai") or {}
    gm = cfg.get("gmail") or {}
    gcal = load_gcal_config()
    calendars = gcal.get("calendars") or {}
    has_token = os.path.exists(token_path())
    ai_ok = bool(ai.get("base_url") and ai.get("model") and ai.get("api_key"))
    gmail_ok = bool(gm.get("address") and gm.get("app_password"))
    google_ok = bool(has_token and calendars.get("main"))
    return {"ai": ai_ok, "gmail": gmail_ok, "google": google_ok,
            "all": ai_ok and gmail_ok and google_ok}
