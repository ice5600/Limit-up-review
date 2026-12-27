# -*- coding: utf-8 -*-
"""股票筛选：按算法因子规则筛选全市场 A 股，输出今日涨幅快照。

规则基于 daily_stock_analysis 的量化策略判据（布林收口、动量低波、均线金叉、
放量突破、海龟唐奇安、均值回归）与核心交易理念（严进、多头排列、量能确认、
回踩买点、量价配合），用日线 + 实时快照计算，结果做 15 秒缓存。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime

from . import quotes, store

_LOCK = threading.Lock()
_CACHE: dict = {"ts": 0.0, "rules": None}

RULES = [
    {"id": "strong", "name": "强势多头", "desc": "MA5>MA10>MA20 多头排列 + 站上 MA5 + 涨幅 3~7% + 量比≥1 + 换手 3~15%"},
    {"id": "pullback", "name": "缩量回踩", "desc": "多头排列 + 回踩 MA5/MA10 附近（±2%）+ 量能缩到 5 日均量 70% 以下"},
    {"id": "breakout", "name": "放量突破", "desc": "收盘站上前 20 日最高 + 量比≥2 + 乖离率<5% + 收盘在当日振幅上方 30%"},
    {"id": "golden", "name": "均线金叉", "desc": "MA5 近 3 日上穿 MA10 + 金叉日量能放大（量比>1.2）+ 乖离率<5%"},
    {"id": "momentum", "name": "动量低波", "desc": "20 日涨幅>0 + 60 日涨幅>0 + 20 日年化波动≤45% + 最大回撤≥-15%"},
    {"id": "reversal", "name": "超跌反转", "desc": "20 日跌幅>15% + 当日量比>2 + 当日收阳 + 守住近 20 日低点"},
]


def _ratio(a: float, b: float) -> float:
    return round(a / b, 2) if b else 0.0


def _mean(a, n=1):
    if not a:
        return 0.0
    a = a[-n:] if n else a
    return sum(a) / len(a)


def _pctile(a, b):
    return round((a / b - 1.0) * 100.0, 2) if b else 0.0


def _pass(rule: str, b: dict) -> bool:
    """单个规则判定。b 为预计算指标 dict。"""
    pct = b["pct"]
    if rule == "strong":
        return (b["ma5"] > b["ma10"] > b["ma20"] and b["price"] > b["ma5"]
                and 3.0 <= pct <= 7.0 and b["liangbi"] >= 1.0
                and 3.0 <= b["turnover"] <= 15.0)
    if rule == "pullback":
        return (b["ma5"] > b["ma10"] > b["ma20"]
                and (abs(b["price"] / b["ma5"] - 1) <= 0.02 or abs(b["price"] / b["ma10"] - 1) <= 0.02)
                and b["vol5_ratio"] <= 0.70)
    if rule == "breakout":
        return (b["price"] > b["high20"] and b["liangbi"] >= 2.0
                and abs(b["price"] / b["ma5"] - 1) <= 0.05
                and b["close_pos"] >= 0.7)
    if rule == "golden":
        return (b["golden3"] and b["liangbi"] >= 1.2
                and abs(b["price"] / b["ma5"] - 1) <= 0.05)
    if rule == "momentum":
        return (b["roc20"] > 0 and b["roc60"] > 0 and b["vol20"] <= 45.0
                and b["maxdd60"] >= -15.0)
    if rule == "reversal":
        return (b["roc20"] <= -15.0 and b["liangbi"] >= 2.0
                and b["price"] > b["open"] and b["price"] >= b["low20"] * 0.98)
    return False


def _metrics(code: str, snap: dict, hist: dict) -> dict | None:
    """用历史日线 + 今日快照算因子，返回 None 表示数据不足。"""
    try:
        bars = hist.get("bars") or []
        if len(bars) < 21:
            return None
        closes = [float(x["c"]) for x in bars]
        highs = [float(x["h"]) for x in bars]
        lows = [float(x["l"]) for x in bars]
        vols = [float(x.get("v") or 0) for x in bars]
        price = snap.get("price")
        pct = snap.get("pct")
        if price is None or pct is None:
            return None
        price = float(price)
        pct = float(pct)
        ma5 = _mean(closes, 5)
        ma10 = _mean(closes, 10)
        ma20 = _mean(closes, 20)
        high20 = max(highs[-21:-1]) if len(highs) >= 21 else max(highs)
        low20 = min(lows[-20:])
        base5 = _mean(vols, 5)
        liangbi = snap.get("liangbi")
        if liangbi is None:
            liangbi = _ratio(snap.get("volume") or 0, base5) if base5 else 0.0
        liangbi = float(liangbi or 0.0)
        try:
            turnover = float(snap.get("turnover") or 0.0)
        except Exception:
            turnover = 0.0
        close_pos = 0.0
        try:
            h, l = float(snap.get("high") or price), float(snap.get("low") or price)
            close_pos = (price - l) / (h - l) if h > l else 0.5
        except Exception:
            close_pos = 0.5
        roc20 = _pctile(price, closes[-21]) if len(closes) >= 21 else 0.0
        roc60 = _pctile(price, closes[-61]) if len(closes) >= 61 else 0.0
        rets = [(closes[i] / closes[i - 1] - 1.0) for i in range(max(1, len(closes) - 20), len(closes))]
        vol20 = 0.0
        if len(rets) > 2:
            import math
            m = sum(rets) / len(rets)
            var = sum((x - m) ** 2 for x in rets) / (len(rets) - 1)
            vol20 = round(math.sqrt(var) * math.sqrt(250.0) * 100.0, 1)
        maxdd60 = 0.0
        if len(closes) >= 21:
            seg = closes[-61:] if len(closes) >= 61 else closes
            peak = seg[0]
            for v in seg:
                if v > peak:
                    peak = v
                dd = (v / peak - 1.0) * 100.0
                if dd < maxdd60:
                    maxdd60 = dd
        # 近 3 日 MA5 上穿 MA10
        golden3 = False
        for i in range(max(1, len(closes) - 3), len(closes)):
            def ma_at(arr, k):
                return sum(arr[i - k + 1:i + 1]) / k if i - k + 1 >= 0 else 0.0
            prev5, prev10 = ma_at(closes, 5), ma_at(closes, 10)
            cur5, cur10 = ma_at(closes + [price], 5), ma_at(closes + [price], 10)
            if cur5 > cur10 and prev5 <= prev10:
                golden3 = True
                break
        return {
            "code": code, "name": snap.get("name") or hist.get("name") or "",
            "price": round(price, 2), "pct": round(pct, 2),
            "ma5": round(ma5, 2), "ma10": round(ma10, 2), "ma20": round(ma20, 2),
            "high20": round(high20, 2), "low20": round(low20, 2),
            "liangbi": round(liangbi, 2), "turnover": round(turnover, 2),
            "vol5_ratio": round(liangbi, 2),
            "close_pos": round(close_pos, 2), "roc20": roc20, "roc60": roc60,
            "vol20": vol20, "maxdd60": round(maxdd60, 1), "golden3": golden3,
            "open": snap.get("open"), "high": snap.get("high"), "low": snap.get("low"),
        }
    except Exception:
        return None


def rules() -> list[dict]:
    return list(RULES)


_SNAP = {"ts": 0.0, "data": {}}
_SNAP_TTL = 20.0


def market_snapshot(force: bool = False) -> dict:
    """全市场 A 股实时快照：新浪 hs_a 分页（100/页，并发 8），约 5600 只。

    字段：name/price/pct/open/high/low/prev/volume(股)/amount/turnover(%)/pe/pb/nmc(亿)/mktcap(亿)。
    （东财 clist 在本机网络下会被 RemoteDisconnected，改用新浪分页，稳定可用）
    """
    now = time.time()
    if not force and _SNAP["data"] and now - _SNAP["ts"] < _SNAP_TTL:
        return _SNAP["data"]
    import json as _j
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor
    base = ("http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            "Market_Center.getHQNodeData?page=%d&num=100&sort=symbol&asc=1&node=hs_a&symbol=&_s_r_a=page")
    headers = {"User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 Chrome/122.0 Mobile Safari/537.36",
               "Referer": "https://finance.sina.com.cn/"}
    def one(p):
        try:
            req = urllib.request.Request(base % p, headers=headers)
            raw = urllib.request.urlopen(req, timeout=15).read().decode("gbk", "ignore")
            return _j.loads(raw or "[]") or []
        except Exception:
            return []
    rows = []
    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for part in ex.map(one, range(1, 60)):
                rows.extend(part or [])
    except Exception:
        pass
    out = {}
    for x in rows:
        c = str(x.get("code") or "")
        if len(c) != 6:
            continue
        def num(k):
            v = x.get(k)
            try:
                return float(v)
            except Exception:
                return None
        nmc = num("nmc"); mktcap = num("mktcap")
        out[c] = {
            "name": str(x.get("name") or ""), "price": num("trade"), "pct": num("changepercent"),
            "open": num("open"), "high": num("high"), "low": num("low"), "prev": num("settlement"),
            "volume": num("volume"), "amount": num("amount"),
            "turnover": num("turnoverratio"), "pe": num("per"), "pb": num("pb"),
            "nmc": (nmc / 1e4) if nmc else None, "mktcap": (mktcap / 1e4) if mktcap else None,
            "liangbi": None,
        }
    if out:
        _SNAP["data"] = out
        _SNAP["ts"] = now
    return out


def _pre_candidates(rule: str, snaps: dict, cap: int = 90) -> list:
    """快照层先粗筛（pct / 换手率），控制每个规则要拉日线的候选数量。"""
    out = []
    for c, s in snaps.items():
        nm = str(s.get("name") or "")
        if "ST" in nm.upper() or "退" in nm:
            continue
        pct = s.get("pct")
        to = s.get("turnover") or 0.0
        if pct is None:
            continue
        pct = float(pct)
        ok = False
        if rule == "strong":
            ok = 3.0 <= pct <= 7.0 and 3.0 <= to <= 15.0
        elif rule == "pullback":
            ok = -3.0 <= pct <= 5.0 and 1.0 <= to <= 15.0
        elif rule == "breakout":
            ok = 2.0 <= pct <= 9.5 and 2.0 <= to <= 20.0
        elif rule == "golden":
            ok = -2.0 <= pct <= 8.0 and 1.0 <= to <= 20.0
        elif rule == "momentum":
            ok = -2.0 <= pct <= 9.0 and 1.0 <= to <= 20.0
        elif rule == "reversal":
            ok = -9.5 <= pct <= 5.0 and 1.0 <= to <= 20.0
        if ok:
            out.append((c, s))
    out.sort(key=lambda x: -abs(float(x[1].get("pct") or 0)))
    return out[:cap]


_RULE_CACHE: dict = {}
_RUN = {"busy": False}
_RULES_TTL = 40.0
_RULES_LOCK = threading.RLock()


def _compute_all() -> None:
    """后台一次算全部规则：所有规则候选并集 → 拉一次日线 → 算因子 → 各规则各自评分。

    前端切规则时只读缓存（秒切），不再为每个规则各拉一遍日线（之前切一次卡 20 秒）。
    """
    try:
        snaps = market_snapshot(force=False) or {}
        cand = {}
        for r in RULES:
            for c, s in _pre_candidates(r["id"], snaps):
                if c not in cand:
                    cand[c] = s
        metrics = []

        def one(item):
            c, s = item
            try:
                bars = None
                try:
                    from . import fuyao
                    if fuyao.configured():
                        bars = fuyao.stock_kline(c, days=75)
                except Exception:
                    bars = None
                if not bars:
                    bars = quotes.history(c, force=False).get("bars") or []
                return _metrics(c, s, {"bars": bars, "name": s.get("name")})
            except Exception:
                return None

        if cand:
            try:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=8) as ex:
                    for m in ex.map(one, list(cand.items())):
                        if m:
                            metrics.append(m)
            except Exception:
                pass
        at = datetime.now().strftime("%H:%M:%S")
        ts = time.time()
        with _RULES_LOCK:
            for r in RULES:
                rid = r["id"]
                items = [m for m in metrics if _pass(rid, m)]
                # 按当日涨幅（pct）从低到高排
                items.sort(key=lambda x: (x.get("pct") if isinstance(x.get("pct"), (int, float)) else 0.0,
                                          -(x.get("roc20") if isinstance(x.get("roc20"), (int, float)) else 0.0)))
                _RULE_CACHE[rid] = {"ts": ts, "at": at, "items": items[:500]}
    finally:
        with _RULES_LOCK:
            _RUN["busy"] = False


def run(rule: str = "strong", limit: int = 20, force: bool = False) -> dict:
    """按规则取筛选结果：有缓存直接给（pending=False）；缓存过期/没有就启动后台重算，
    先返回旧值（pending=True），前端隔 1.6 秒来问一次，直到 ready。"""
    rule = str(rule or "strong")
    if rule not in {r["id"] for r in RULES}:
        rule = "strong"
    now = time.time()
    with _RULES_LOCK:
        hit = _RULE_CACHE.get(rule)
        fresh = bool(hit and not force and now - hit["ts"] < _RULES_TTL)
        old = dict(hit) if hit else None
        started = False
        if not fresh and not _RUN["busy"]:
            _RUN["busy"] = True
            started = True
    if started:
        threading.Thread(target=_compute_all, name="zt-screener", daemon=True).start()
    if fresh and old:
        return {"ok": True, "rule": rule, "items": old["items"][:limit],
                "updated_at": old["at"], "cached": True, "pending": False, "rules": RULES}
    if old:
        return {"ok": True, "rule": rule, "items": old["items"][:limit],
                "updated_at": old["at"], "cached": True, "pending": True, "rules": RULES}
    return {"ok": True, "rule": rule, "items": [], "updated_at": "",
            "cached": False, "pending": True, "rules": RULES}


_STATS: dict = {"data": {}, "ts": 0.0}
_STATS_TTL = 300.0


def stock_stats(codes) -> dict:
    """给领涨股补 {liangbi, turnover, ma20}（与股票筛选同一口径：量比=今日量/前5日均量、
    换手率取新浪全市场快照、MA20 取日线收盘均值）。结果按代码缓存 5 分钟。"""
    codes = [str(c) for c in dict.fromkeys(codes or []) if c]
    if not codes:
        return {}
    now = time.time()
    with _LOCK:
        hit = _STATS.get("data") or {}
        if now - float(_STATS.get("ts") or 0.0) < _STATS_TTL:
            got = {c: hit[c] for c in codes if c in hit}
            if len(got) >= len(codes) * 0.8:
                return got
    snaps = market_snapshot(force=False) or {}
    out = {}
    need = []
    for c in codes:
        s = snaps.get(c) or {}
        to = s.get("turnover")
        out[c] = {"liangbi": None,
                  "turnover": round(float(to), 2) if isinstance(to, (int, float)) else None,
                  "ma20": None}
        if s.get("volume") is not None:
            need.append(c)

    def one(c):
        try:
            bars = None
            try:
                from . import fuyao
                if fuyao.configured():
                    bars = fuyao.stock_kline(c, days=40)
            except Exception:
                bars = None
            if not bars:
                bars = quotes.history(c, force=False).get("bars") or []
            if len(bars) < 21:
                return c, None
            closes = [float(x["c"]) for x in bars]
            vols = [float(x.get("v") or 0) for x in bars]
            ma20 = sum(closes[-20:]) / 20.0
            base5 = sum(vols[-6:-1]) / 5.0 if len(vols) >= 6 else 0.0
            vol_today = (snaps.get(c) or {}).get("volume")
            liangbi = round(float(vol_today) / base5, 2) if (base5 and vol_today) else None
            return c, {"liangbi": liangbi, "ma20": round(ma20, 2)}
        except Exception:
            return c, None

    if need:
        try:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=8) as ex:
                for c, got in ex.map(one, need):
                    if got:
                        out.setdefault(c, {}).update(got)
        except Exception:
            pass
    with _LOCK:
        merged = dict(_STATS.get("data") or {})
        merged.update(out)
        if len(merged) > 3000:
            merged = {k: merged[k] for k in list(merged)[-2000:]}
        _STATS["data"] = merged
        _STATS["ts"] = now
    return out
