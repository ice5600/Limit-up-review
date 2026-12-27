"""全球行情：A股指数/行业板块、美股指数与板块（含盘前盘中盘后）、北交所涨停。

数据源以新浪为主（快、稳），东财只做兜底。取数失败一律吞掉，返回缓存或空结构，
面板不会因为某个接口被墙就白屏。
"""

from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from . import ths

SINA_REF = "https://finance.sina.com.cn"
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"
TTL = 40.0
_CACHE: dict[str, tuple[float, object]] = {}


def _fetch(url: str, ref: str = SINA_REF, timeout: float = 10.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": ref})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    for enc in ("utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "replace")


def _cached(key: str, fn, ttl: float | None = None):
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < (TTL if ttl is None else ttl):
        return hit[1]
    try:
        value = fn()
    except Exception:
        value = hit[1] if hit else None
    if value is not None:
        _CACHE[key] = (now, value)
    return value


def _num(text, default=0.0) -> float:
    try:
        return round(float(str(text).strip()), 2)
    except Exception:
        return default


def _sina_lines(url: str) -> dict[str, list[str]]:
    """解析 hq.sinajs.cn 的 var hq_str_x="a,b,c" 结构。"""
    out: dict[str, list[str]] = {}
    try:
        text = _fetch(url)
    except Exception:
        return out
    for line in text.splitlines():
        if '="' not in line:
            continue
        head, _, tail = line.partition('="')
        key = head.split("hq_str_")[-1].strip()
        if key:
            out[key] = tail.rstrip('";').split(",")
    return out


# ---------------------------------------------------------------- A 股

A_INDEX = [
    ("s_sh000001", "上证指数"),
    ("s_sz399001", "深证成指"),
    ("s_sz399006", "创业板指"),
    ("s_sh000688", "科创50"),
    ("s_bj899050", "北证50"),
]


def a_index() -> list[dict]:
    def run():
        rows = _sina_lines("https://hq.sinajs.cn/list=" + ",".join(k for k, _ in A_INDEX))
        out = []
        for key, label in A_INDEX:
            f = rows.get(key) or []
            if len(f) < 4:
                continue
            out.append({"name": label, "price": _num(f[1]), "pct": _num(f[3])})
        return out
    return _cached("a_idx", run) or []


def a_sectors(limit: int = 16) -> list[dict]:
    """新浪行业板块：涨跌幅排序，用来判断今天钱在哪个板块。"""

    def run():
        text = _fetch("http://money.finance.sina.com.cn/q/view/newSinaHy.php")
        body = text[text.index("{"): text.rindex("}") + 1]
        table = json.loads(body)
        rows = []
        for value in table.values():
            f = str(value).split(",")
            if len(f) < 8:
                continue
            rows.append({
                "name": f[1],
                "count": int(f[2] or 0),
                "pct": _num(f[5]),
                "leader": f[12] if len(f) > 12 else "",
            })
        rows.sort(key=lambda x: -x["pct"])
        # 两边都要有货：强势日领跌可能只有一两个，弱势日领涨也一样，所以按排序切片
        up = rows[:limit]
        down = list(reversed(rows[-8:]))
        return {"up": up, "down": down, "total": len(rows)}
    return _cached("a_sec", run) or {"up": [], "down": [], "total": 0}


# ---------------------------------------------------------------- 亚太（日韩港）

ASIA_INDEX = [("100.N225", "日经225"), ("100.KS11", "韩国KOSPI"), ("100.HSI", "恒生指数")]
ASIA_SINA = [("int_nikkei", "日经225"), ("int_hangseng", "恒生指数")]


def asia_index() -> list[dict]:
    """日韩港：东财优先（韩国只有它有），挂了退回新浪的日经/恒生。"""

    def run():
        out = []
        try:
            ids = ",".join(code for code, _ in ASIA_INDEX)
            raw = _fetch("https://push2.eastmoney.com/api/qt/ulist.np/get?secids=" + ids + "&fields=f12,f14,f2,f3",
                         ref="https://quote.eastmoney.com/")
            rows = (json.loads(raw).get("data") or {}).get("diff") or []
            by = {str(r.get("f12")): r for r in rows}
            for code, label in ASIA_INDEX:
                row = by.get(code.split(".")[1])
                if not row:
                    continue
                out.append({
                    "name": label,
                    "price": round(float(row.get("f2") or 0) / 100, 2),
                    "pct": round(float(row.get("f3") or 0) / 100, 2),
                })
        except Exception:
            out = []
        if not out:
            lines = _sina_lines("https://hq.sinajs.cn/list=" + ",".join(k for k, _ in ASIA_SINA))
            for key, label in ASIA_SINA:
                f = lines.get(key) or []
                if len(f) >= 4:
                    out.append({"name": label, "price": _num(f[1]), "pct": _num(f[3])})
        return out
    return _cached("asia", run) or []


# ---------------------------------------------------------------- 美股

US_INDEX = [("int_dji", "道琼斯"), ("int_nasdaq", "纳斯达克"), ("int_sp500", "标普500")]

US_SECTORS = [
    ("AI芯片", ["nvda", "amd", "avgo", "mu", "asml", "intc"]),
    ("科技巨头", ["aapl", "msft", "googl", "amzn", "meta"]),
    ("中概互联", ["baba", "pdd", "jd", "bidu", "ntes"]),
    ("新能源车", ["tsla", "rivn", "nio", "li", "xpev"]),
    ("科技ETF", ["xlk"]),
    ("半导体ETF", ["smh"]),
    ("医药ETF", ["xlv"]),
    ("金融ETF", ["xlf"]),
    ("能源ETF", ["xle"]),
    ("工业ETF", ["xli"]),
    ("消费ETF", ["xly"]),
    ("小盘IWM", ["iwm"]),
]


def _et_now() -> datetime:
    return datetime.now(timezone(timedelta(hours=-5)))


def us_session() -> dict:
    now = _et_now()
    hm = now.hour * 60 + now.minute
    if now.weekday() >= 5:
        state, label = "closed", "周末休市"
    elif 240 <= hm < 570:
        state, label = "pre", "盘前"
    elif 570 <= hm < 960:
        state, label = "open", "盘中"
    elif 960 <= hm < 1200:
        state, label = "after", "盘后"
    else:
        state, label = "closed", "休市"
    return {"state": state, "label": label, "et": now.strftime("%m-%d %H:%M")}


def us_market() -> dict:
    def run():
        syms = [s for _, group in US_SECTORS for s in group]
        keys = [k for k, _ in US_INDEX] + ["gb_" + s for s in syms]
        rows = _sina_lines("https://hq.sinajs.cn/list=" + ",".join(keys))
        session = us_session()

        index = []
        for key, label in US_INDEX:
            f = rows.get(key) or []
            if len(f) < 4:
                continue
            index.append({"name": label, "price": _num(f[1]), "pct": _num(f[3])})

        sectors = []
        for name, group in US_SECTORS:
            stocks = []
            for sym in group:
                f = rows.get("gb_" + sym) or []
                if len(f) < 4:
                    continue
                item = {
                    "code": sym.upper(),
                    "name": f[0],
                    "price": _num(f[1]),
                    "pct": _num(f[2]),
                }
                if len(f) >= 23 and _num(f[21]) > 0:
                    item["ext_price"] = _num(f[21])
                    item["ext_pct"] = _num(f[22])
                    item["ext_label"] = {"after": "盘后", "pre": "盘前"}.get(session["state"], "盘后")
                stocks.append(item)
            if not stocks:
                continue
            stocks.sort(key=lambda x: -x["pct"])
            item = {
                "name": name,
                "pct": round(sum(s["pct"] for s in stocks) / len(stocks), 2),
                "stocks": stocks,
            }
            # 盘前 / 盘后价：让美股板块 24 小时都有最新估值
            ext = [s["ext_pct"] for s in stocks if s.get("ext_pct") is not None]
            if ext:
                item["ext_pct"] = round(sum(ext) / len(ext), 2)
                item["ext_label"] = stocks[0].get("ext_label") or "盘后"
            sectors.append(item)
        sectors.sort(key=lambda x: -x["pct"])
        return {"index": index, "sectors": sectors, "session": session}
    return _cached("us", run, ttl=20.0) or {"index": [], "sectors": [], "session": us_session()}


# ---------------------------------------------------------------- 北交所涨停

def bj_limit(date: str) -> dict:
    """涨停池里筛 8/4/92 开头的代码；池子不含北交所时返回 0，不编数据。"""

    def run():
        stamp = (date or "").replace("-", "")
        url = ("https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
               f"&dpt=wz.ztzt&Pageindex=0&pagesize=320&sort=fbt%3Aasc&date={stamp}")
        payload = json.loads(_fetch(url, ref="https://quote.eastmoney.com/")).get("data") or {}
        rows = []
        for row in payload.get("pool") or []:
            code = str(row.get("c") or "")
            if code.startswith(("8", "4", "92")):
                rows.append({
                    "code": code,
                    "name": str(row.get("n") or ""),
                    "price": round(float(row.get("p") or 0), 2),
                    "pct": round(float(row.get("zdp") or 0), 2),
                    "first_seal": str(row.get("fbt") or ""),
                    "streak": int(row.get("lbc") or 1),
                })
        return {"count": len(rows), "rows": rows, "total": int(payload.get("tc") or 0)}
    return _cached("bj" + date, run) or {"count": 0, "rows": [], "total": 0}


def build_global(date: str) -> dict:
    pan = ths.panorama(32)
    return {
        "ok": True,
        "sources": {"a_boards": "同花顺", "us": "新浪/ETF"},
        "ths": {"rows": len(pan), "err": ths.LAST_ERROR, "trading": ths.in_trading()},
        "at": datetime.now(timezone(timedelta(hours=8))).strftime("%m-%d %H:%M:%S"),
        "date": date,
        "a": {"index": a_index(), "sectors": a_sectors(),
              "boards": ths.boards(12), "panorama": pan},
        "asia": asia_index(),
        "us": us_market(),
        "bj": bj_limit(date),
    }
