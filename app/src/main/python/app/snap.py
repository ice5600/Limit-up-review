# -*- coding: utf-8 -*-
"""静态数据快照：01 日历 / 03 涨停分析 / 04 板块行情 / 05 基金 各留一份最新的。

规则（按需求）：
  - 每次抓取成功就「覆盖保存」，磁盘上永远只有最新一份，旧的原样丢掉；
  - 抓取失败时把上一份原样给前端并标 stale，页面不至于白屏 / 空表；
  - 只有 02 资讯是「只增不减」，它进 SQLite（store.news），保留 3 天，这里不掺和。
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from .config import DATA_DIR

_LOCK = threading.Lock()
_DIR = DATA_DIR / "cache"


def _path(key: str) -> Path:
    safe = re.sub(r"[^0-9A-Za-z_.\-]", "_", str(key or "x"))[:60] or "x"
    return _DIR / (safe + ".json")


def save(key: str, payload) -> bool:
    """原子覆盖写：先写 .tmp 再 replace，避免半截 JSON。"""
    try:
        _DIR.mkdir(parents=True, exist_ok=True)
        path = _path(key)
        tmp = path.with_suffix(".tmp")
        with _LOCK:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        return True
    except Exception:
        return False


def load(key: str):
    try:
        path = _path(key)
        if not path.is_file():
            return None
        with _LOCK:
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def info(key: str) -> dict:
    try:
        st = _path(key).stat()
        return {"at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                "size": st.st_size}
    except Exception:
        return {}


def cached(key: str, producer):
    """抓新的：成功就覆盖快照并返回；失败就把旧快照当兜底（带 stale 标记）。"""
    try:
        data = producer()
        if data is not None:
            save(key, data)
        return data
    except Exception as exc:
        old = load(key)
        if isinstance(old, dict):
            out = dict(old)
            out["stale"] = True
            out["stale_reason"] = "%s: %s" % (type(exc).__name__, str(exc)[:140])
            return out
        raise


def stale_of(key: str, reason: str = ""):
    """只取旧快照（给 /api/review 这种自己管成功的接口用）。"""
    old = load(key)
    if not isinstance(old, dict):
        return None
    out = dict(old)
    out["stale"] = True
    if reason:
        out["stale_reason"] = reason[:140]
    return out
