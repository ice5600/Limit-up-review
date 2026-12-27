# -*- coding: utf-8 -*-
"""同花顺金融数据 API（fuyao.aicubes.cn）客户端。

文档：https://fuyao.aicubes.cn/llms-full.txt
鉴权：请求头 X-api-key: <同花顺密钥>（在 App「投资日历」窗口填写，存 config.ths_key）。
统一响应信封：{code, message, data}；code=0 成功。本模块把常用接口包成简单函数，
带内存缓存，未配置密钥时全部返回 ok=False（调用方自行回退到网页接口）。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = "https://fuyao.aicubes.cn"
UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Mobile Safari/537.36")
CST = timezone(timedelta(hours=8))

_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
LAST_ERROR = ""


def _key() -> str:
    try:
        from . import config
        return str(config.load().get("ths_key") or "").strip()
    except Exception:
        return ""


def configured() -> bool:
    return bool(_key())


def _thscode(code6: str) -> str:
    """6 位代码 → 同花顺带后缀代码（股票 .SH/.SZ/.BJ，板块 .TI）。"""
    c = str(code6 or "").strip().upper()
    if "." in c:
        return c
    c = "".join(ch for ch in c if ch.isdigit())[:6]
    if not c:
        return ""
    if c.startswith(("886", "881", "885", "884", "880")):
        return c + ".TI"
    if c.startswith(("4", "8", "92")):
        return c + ".BJ"
    if c.startswith(("5", "6")):
        return c + ".SH"          # 沪市股票 + 沪市 ETF/LOF（510300 等）
    return c + ".SZ"


def _ms(dt: datetime) -> int:
    return int(dt.replace(tzinfo=CST).timestamp() * 1000)


def _date_of(ms) -> str:
    try:
        return datetime.fromtimestamp(float(ms) / 1000.0, CST).strftime("%Y-%m-%d")
    except Exception:
        return ""


def _call(path: str, params: dict | None = None, timeout: float = 15.0,
          ttl: float = 0.0) -> dict:
    """GET fuyao REST → 统一 {ok, data, code, error}。"""
    global LAST_ERROR
    key = _key()
    if not key:
        return {"ok": False, "code": 2001, "error": "还没填同花顺密钥（在投资日历窗口里填）"}
    q = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
    url = BASE + path + ("?" + q if q else "")
    ck = url
    now = time.time()
    if ttl > 0:
        with _CACHE_LOCK:
            hit = _CACHE.get(ck)
            if hit and now - hit[0] < ttl:
                return hit[1]
    req = urllib.request.Request(url, headers={"X-api-key": key, "User-Agent": UA,
                                               "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        env = json.loads(raw.decode("utf-8", "replace")) or {}
    except Exception as exc:
        code = getattr(exc, "code", None)
        if code == 429:
            out = {"ok": False, "code": 4001, "error": "同花顺接口限流（429），稍后再试"}
        else:
            out = {"ok": False, "code": -1, "error": "同花顺接口请求失败：%s" % str(exc)[:80]}
        LAST_ERROR = out["error"]
        return out
    code = env.get("code")
    if code is None:
        # 兼容直接返回业务对象的极少数接口
        out = {"ok": True, "code": 0, "data": env}
    elif code == 0:
        out = {"ok": True, "code": 0, "data": env.get("data")}
    else:
        msg = str(env.get("message") or "")
        out = {"ok": False, "code": code, "error": msg or ("同花顺接口错误码 %s" % code)}
        LAST_ERROR = out["error"]
    if ttl > 0 and out.get("ok"):
        with _CACHE_LOCK:
            _CACHE[ck] = (now, out)
    return out


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


# ── 个股 ────────────────────────────────────────────────────────────
def stock_snapshot(codes, ttl: float = 8.0) -> dict:
    """{code6: {price, pct, prev, open, high, low, volume, amount}}（最多 100 个/次）。"""
    codes = list(dict.fromkeys(str(c).zfill(6) for c in codes if c))[:100]
    if not codes:
        return {}
    items = []
    for i in range(0, len(codes), 100):
        r = _call("/api/a-share/prices/snapshot",
                  {"thscodes": ",".join(_thscode(c) for c in codes[i:i + 100])}, ttl=ttl)
        if r.get("ok"):
            items.extend((r.get("data") or {}).get("item") or [])
    out = {}
    for it in items:
        c = str(it.get("ticker") or "")
        if c:
            out[c] = {
                "price": it.get("last_price"), "pct": it.get("price_change_ratio_pct"),
                "prev": it.get("prev_price"), "open": it.get("open_price"),
                "high": it.get("high_price"), "low": it.get("low_price"),
                "volume": it.get("volume"), "amount": it.get("turnover"),
            }
    return out


def stock_kline(code6: str, days: int = 300, adjust: str = "forward",
                ttl: float = 300.0) -> list[dict]:
    """个股日 K → [{d,o,h,l,c,v}]；北交所（.BJ）也能取。"""
    end = datetime.now(CST).replace(hour=23, minute=59, second=59, microsecond=0)
    start = (end - timedelta(days=int(days * 1.6) + 20)).replace(hour=0, minute=0, second=0, microsecond=0)
    r = _call("/api/a-share/prices/historical",
              {"thscode": _thscode(code6), "interval": "1d",
               "start": _ms(start), "end": _ms(end), "adjust": adjust}, ttl=ttl)
    if not r.get("ok"):
        return []
    rows = []
    for it in (r.get("data") or {}).get("item") or []:
        try:
            rows.append({"d": _date_of(it.get("date_ms")),
                         "o": round(float(it.get("open_price")), 2),
                         "h": round(float(it.get("high_price")), 2),
                         "l": round(float(it.get("low_price")), 2),
                         "c": round(float(it.get("close_price")), 2),
                         "v": float(it.get("volume") or 0)})
        except Exception:
            continue
    return rows[-days:]


def stock_search(q: str, limit: int = 10, ttl: float = 600.0) -> list[dict]:
    r = _call("/api/meta/tickers/search",
              {"q": q, "asset_type": "a-share", "limit": limit}, ttl=ttl)
    if not r.get("ok"):
        return []
    out = []
    for it in (r.get("data") or {}).get("item") or []:
        if it.get("asset_type") == "a-share":
            out.append({"code": str(it.get("ticker") or ""), "name": it.get("name") or "",
                        "thscode": it.get("thscode") or ""})
    return out


# ── 板块 / 指数（886xxx.TI 概念、881xxx.TI 行业）────────────────────
def index_list(tag: str = "cn_concept", ttl: float = 3600.0) -> list[dict]:
    r = _call("/api/a-share-index/catalog/ths-index-list", {"tag": tag}, ttl=ttl)
    if not r.get("ok"):
        return []
    return [{"code": str(it.get("thscode") or "").split(".")[0],
             "name": it.get("name") or "",
             "thscode": it.get("thscode") or ""}
            for it in (r.get("data") or {}).get("item") or []]


def index_kline(code6: str, days: int = 300, ttl: float = 300.0) -> list[dict]:
    end = datetime.now(CST).replace(hour=23, minute=59, second=59, microsecond=0)
    start = (end - timedelta(days=int(days * 1.6) + 20)).replace(hour=0, minute=0, second=0, microsecond=0)
    r = _call("/api/a-share-index/prices/historical",
              {"thscode": _thscode(code6), "interval": "1d",
               "start": _ms(start), "end": _ms(end)}, ttl=ttl)
    if not r.get("ok"):
        return []
    rows = []
    for it in (r.get("data") or {}).get("item") or []:
        try:
            rows.append({"d": _date_of(it.get("date_ms")),
                         "o": round(float(it.get("open_price")), 2),
                         "h": round(float(it.get("high_price")), 2),
                         "l": round(float(it.get("low_price")), 2),
                         "c": round(float(it.get("close_price")), 2),
                         "v": float(it.get("volume") or 0)})
        except Exception:
            continue
    return rows[-days:]


def index_snapshot(codes, ttl: float = 8.0) -> dict:
    codes = list(dict.fromkeys(str(c) for c in codes if c))[:100]
    if not codes:
        return {}
    r = _call("/api/a-share-index/prices/snapshot",
              {"thscodes": ",".join(_thscode(c) for c in codes)}, ttl=ttl)
    out = {}
    if not r.get("ok"):
        return out
    for it in (r.get("data") or {}).get("item") or []:
        c = str(it.get("thscode") or "").split(".")[0]
        out[c] = {"price": it.get("last_price"), "pct": it.get("price_change_ratio_pct"),
                  "prev": it.get("prev_price")}
    return out


def index_members(code6: str, ttl: float = 3600.0) -> list[dict]:
    r = _call("/api/a-share-index/constituents/ths-stock-list",
              {"thscode": _thscode(code6)}, ttl=ttl)
    if not r.get("ok"):
        return []
    return [{"code": str(it.get("ticker") or ""), "name": it.get("name") or ""}
            for it in (r.get("data") or {}).get("item") or []]


# ── 基金 ────────────────────────────────────────────────────────────
def _fund_ts(code: str) -> str:
    c = str(code or "").strip().upper()
    if "." in c:
        return c
    d = "".join(ch for ch in c if ch.isdigit())[:6]
    if not d:
        return ""
    if d.startswith(("51", "52", "56", "58", "50", "16", "15", "18")):
        # 场内：沪 5 开头，深 1 开头
        return d + (".SH" if d.startswith(("5", "6")) else ".SZ")
    return d + ".OF"


def fund_profile(code: str, ttl: float = 3600.0) -> dict:
    r = _call("/api/fund/profile/detail", {"thscode": _fund_ts(code)}, ttl=ttl)
    if not r.get("ok"):
        return {}
    items = (r.get("data") or {}).get("item") or []
    return items[0] if items else {}


def fund_nav(code: str, rng: str = "year", ttl: float = 600.0) -> list[dict]:
    r = _call("/api/fund/performance/nav",
              {"thscode": _fund_ts(code), "range": rng, "nav_type": "unit"},
              ttl=ttl)
    if not r.get("ok"):
        return []
    out = []
    for it in (r.get("data") or {}).get("item") or []:
        out.append({"date": _date_of(it.get("nav_date")),
                    "nav": it.get("unit_nav"), "adj": it.get("adj_nav")})
    return out


def fund_nav_snapshot(codes, ttl: float = 120.0) -> dict:
    codes = list(dict.fromkeys(str(c) for c in codes if c))[:20]
    if not codes:
        return {}
    r = _call("/api/fund/performance/nav-snapshot",
              {"thscodes": ",".join(_fund_ts(c) for c in codes)}, ttl=ttl)
    out = {}
    if not r.get("ok"):
        return out
    for it in (r.get("data") or {}).get("item") or []:
        c = str(it.get("thscode") or "").split(".")[0]
        out[c] = {"nav": it.get("unit_nav"), "adj": it.get("adj_nav"),
                  "nav_date": _date_of(it.get("nav_date")),
                  "pct": it.get("chg_pct")}
    return out


def fund_market_snapshot(codes, ttl: float = 8.0) -> dict:
    """场内 ETF/LOF 实时行情 {code: {price, pct, prev, ...}}。"""
    codes = list(dict.fromkeys(str(c) for c in codes if c))[:100]
    if not codes:
        return {}
    r = _call("/api/fund/market/snapshot",
              {"thscode": ",".join(_fund_ts(c) for c in codes)}, ttl=ttl)
    out = {}
    if not r.get("ok"):
        return out
    for it in (r.get("data") or {}).get("item") or []:
        c = str(it.get("thscode") or "").split(".")[0]
        out[c] = {"price": it.get("last_price"), "pct": it.get("price_change_ratio_pct"),
                  "prev": it.get("prev_price"), "open": it.get("open_price"),
                  "high": it.get("high_price"), "low": it.get("low_price")}
    return out


def fund_kline(code: str, days: int = 300, ttl: float = 600.0) -> list[dict]:
    """场内 ETF 前复权日 K。"""
    end = datetime.now(CST).replace(hour=23, minute=59, second=59, microsecond=0)
    start = (end - timedelta(days=int(days * 1.6) + 20)).replace(hour=0, minute=0, second=0, microsecond=0)
    r = _call("/api/fund/market/historical",
              {"thscode": _fund_ts(code), "interval": "1d",
               "start": _ms(start), "end": _ms(end)}, ttl=ttl)
    if not r.get("ok"):
        return []
    rows = []
    for it in (r.get("data") or {}).get("item") or []:
        try:
            rows.append({"d": _date_of(it.get("date_ms")),
                         "o": round(float(it.get("open_price")), 3),
                         "h": round(float(it.get("high_price")), 3),
                         "l": round(float(it.get("low_price")), 3),
                         "c": round(float(it.get("close_price")), 3)})
        except Exception:
            continue
    return rows[-days:]


def fund_returns(code: str, ttl: float = 600.0) -> dict:
    r = _call("/api/fund/performance/returns",
              {"thscodes": _fund_ts(code)}, ttl=ttl)
    if not r.get("ok"):
        return {}
    items = (r.get("data") or {}).get("item") or []
    return items[0] if items else {}


def fund_diagnostics(code: str, ttl: float = 3600.0) -> dict:
    r = _call("/api/fund/diagnostics/detail", {"thscode": _fund_ts(code)}, ttl=ttl)
    if not r.get("ok"):
        return {}
    items = (r.get("data") or {}).get("item") or []
    return items[0] if items else {}


def fund_manager(mid: str, what: str, ttl: float = 3600.0) -> dict:
    """what: investment-style / performance / experience / detail"""
    if not mid:
        return {}
    params = {"manager_id": mid}
    if what == "performance":
        params["range"] = "year"
    r = _call("/api/fund/managers/" + what, params, ttl=ttl)
    if not r.get("ok"):
        return {}
    return r.get("data") or {}
