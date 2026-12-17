# -*- coding: utf-8 -*-
"""AI 接口客户端：任何 OpenAI 兼容的 /chat/completions 服务（DeepSeek / OpenAI / Ollama …）。

配置读 config.json 的 ai 段：base_url / model / api_key / timeout。
每次调用会把 token 用量写进 schedule.db 的 ai_usage 表 + mail_ai.log。
"""

import datetime
import json
import os
import re
import sqlite3
import urllib.error
import urllib.request

from . import config as appcfg

USD_CNY = 7.2

# deepseek-flash 官方价（USD / 百万 tokens）；高峰 = 工作日 UTC 01–04、06–10 点，其余半价。
# 换其它服务商时这里的估算仅供参考。
_PRICE_PEAK = {"hit": 0.006, "miss": 0.30, "out": 1.20}
_PRICE_OFF = {"hit": 0.003, "miss": 0.15, "out": 0.60}


def load_config():
    return appcfg.load_config().get("ai") or {}


def _is_peak(now_utc):
    if now_utc.weekday() >= 5:
        return False
    h = now_utc.hour + now_utc.minute / 60.0
    return (1 <= h < 4) or (6 <= h < 10)


def _record_usage(model, usage):
    """把一次调用的 token 用量记进 schedule.db 的 ai_usage 表 + mail_ai.log。"""
    if not isinstance(usage, dict):
        return
    prompt = int(usage.get("prompt_tokens") or 0)
    comp = int(usage.get("completion_tokens") or 0)
    total = int(usage.get("total_tokens") or (prompt + comp))
    details = usage.get("prompt_tokens_details") or {}
    cached = usage.get("prompt_cache_hit_tokens")
    if cached is None:
        cached = details.get("cached_tokens") or 0
    cached = int(cached or 0)
    miss = max(0, prompt - cached)
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    price = _PRICE_PEAK if _is_peak(now_utc) else _PRICE_OFF
    cost = (cached * price["hit"] + miss * price["miss"] + comp * price["out"]) / 1e6
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        conn = sqlite3.connect(appcfg.db_path(), timeout=10)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS ai_usage("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, model TEXT,"
                " prompt_tokens INTEGER, cached_tokens INTEGER, completion_tokens INTEGER,"
                " total_tokens INTEGER, cost_usd REAL, usd_cny REAL)")
            conn.execute(
                "INSERT INTO ai_usage(ts,model,prompt_tokens,cached_tokens,"
                "completion_tokens,total_tokens,cost_usd,usd_cny) VALUES(?,?,?,?,?,?,?,?)",
                (stamp, model or "", prompt, cached, comp, total, cost, cost * USD_CNY))
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass
    try:
        with open(appcfg.log_path("mail_ai.log"), "a", encoding="utf-8") as f:
            f.write("[%s] [usage] model=%s prompt=%d(cached %d) completion=%d cost=$%.5f\n"
                    % (stamp, model or "", prompt, cached, comp, cost))
    except Exception:
        pass


def parse_json_loose(text):
    """从模型输出里抠出 JSON 对象（容忍 ```json 代码块或前后杂字）。"""
    text = (text or "").strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        return json.loads(text[start:end + 1])
    start, end = text.find("["), text.rfind("]")
    if start >= 0 and end > start:
        return json.loads(text[start:end + 1])
    raise ValueError("AI 输出不是合法 JSON")


def chat(system, user, timeout=None, max_tokens=8000, temperature=0.2):
    """调一次 chat completion，返回 assistant 文本。"""
    cfg = load_config()
    if not cfg.get("base_url") or not cfg.get("api_key"):
        raise RuntimeError("还没配置 AI 接口（base_url / api_key）")
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    body = {
        "model": cfg.get("model") or "deepseek-flash",
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer " + cfg["api_key"],
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout or cfg.get("timeout") or 180) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise RuntimeError("AI 接口 HTTP %s: %s" % (exc.code, detail))
    obj = json.loads(raw)
    try:
        _record_usage(obj.get("model") or cfg.get("model") or "", obj.get("usage"))
    except Exception:
        pass
    return obj["choices"][0]["message"]["content"]


def chat_json(system, user, timeout=None, max_tokens=8000, temperature=0.2):
    """要求模型返回 JSON，返回解析后的 dict / list。"""
    sys_prompt = system + "\n\n请只输出合法 JSON，不要任何解释或 markdown 代码块。"
    text = chat(sys_prompt, user, timeout=timeout, max_tokens=max_tokens,
                temperature=temperature)
    return parse_json_loose(text)
