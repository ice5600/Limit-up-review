# -*- coding: utf-8 -*-
"""个股：同花顺 K 线（一周/一月/三月/半年/一年）+ 全市场搜索（代码或名称）。

数据源（用户指定走同花顺）：
  - K 线：https://d.10jqka.com.cn/v6/line/hs_<code>/01/<年>.js   日线，前复权
  - 现价 / 涨跌幅 / 名称：https://d.10jqka.com.cn/v6/realhead/hs_<code>/last.js
  - 全市场名单：东财一次拿全（可用时）；拿不到就翻新浪 hs_a 分页，落盘
    data/stock_index.json，24 小时refresh 一次。

对外三个函数：
  - search(kw, limit)            代码或名称都能搜，覆盖全部 A 股（含北交所）
  - history(code, force)         K 线 + 五个区间涨幅
  - resolve(q, hint)             把用户输入（代码或名字）解析成 6 位代码
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from datetime import datetime

THS_LINE = "https://d.10jqka.com.cn/v6/line/%s/01/%s.js"
THS_HEAD = "https://d.10jqka.com.cn/v6/realhead/%s/last.js"
THS_REF = "https://stockpage.10jqka.com.cn/"
SINA_PAGE = ("http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             "Market_Center.getHQNodeData?node=hs_a&sort=symbol&asc=1&symbol=&_s_r_a=page"
             "&page=%d&num=100")
EM_ALL = ("https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=6000&po=0&np=1&fltt=2"
          "&invt=2&fid=f12&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
          "&fields=f12,f13,f14")

UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Mobile Safari/537.36")

DAYS = {"w1": 5, "m1": 21, "m3": 63, "m6": 125, "y1": 250}
KEEP_BARS = 250          # 回给前端的 K 线根数（一年）
_TTL = 300.0
_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, dict]] = {}

_INDEX_TTL = 86400.0
_INDEX: dict = {"rows": [], "ts": 0.0}
_INDEX_LOCK = threading.Lock()

LAST_ERROR = ""


# ---------------------------------------------------------------- 取数工具
def _get(url: str, timeout: float = 12.0, referer: str = THS_REF) -> bytes:
    """浏览器伪装 + 限流（同花顺 q/d 域都走这里）。"""
    try:
        from . import netlimit as _nl
        return _nl.call(lambda: _raw(url, timeout, referer), url,
                        retries=1, timeout=timeout + 4)
    except Exception:
        return _raw(url, timeout, referer)


def _raw(url: str, timeout: float = 12.0, referer: str = THS_REF) -> bytes:
    try:
        from . import netlimit as _nl
        hdrs = _nl.headers(url, referer=referer)
    except Exception:
        hdrs = {"User-Agent": UA, "Referer": referer, "Accept": "*/*"}
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        enc = (resp.headers.get("Content-Encoding") or "").lower()
        if "gzip" in enc or raw[:2] == b"\x1f\x8b":
            try:
                import gzip as _g
                raw = _g.decompress(raw)
            except Exception:
                pass
        return raw


def _jsonp(text: str) -> dict:
    left, right = text.find("("), text.rfind(")")
    if left < 0 or right < 0:
        return {}
    try:
        return json.loads(text[left + 1:right])
    except Exception:
        return {}


def _prefix(code: str) -> str:
    """同花顺代码前缀：沪/深 hs_，北交所 bj_（北交所 K 线接口常 504，取不到就空着）。"""
    c = str(code or "").strip()
    if c.startswith(("4", "8", "92")):
        return "bj_" + c
    return "hs_" + c


def _market_of(code: str) -> str:
    if code.startswith(("60", "68")):
        return "沪A"
    if code.startswith(("00", "30")):
        return "深A"
    if code.startswith(("4", "8", "92")):
        return "北交"
    return "A股"


# ---------------------------------------------------------------- 同花顺 K 线
def _parse_ths_line(text: str) -> list[dict]:
    """数据行：日期,开,高,低,收,成交量,成交额,换手率,..."""
    body = _jsonp(text)
    raw = body.get("data") or ""
    bars = []
    for row in str(raw).split(";"):
        p = str(row).split(",")
        if len(p) < 5:
            continue
        try:
            bars.append({
                "d": p[0],
                "o": round(float(p[1]), 2),
                "h": round(float(p[2]), 2),
                "l": round(float(p[3]), 2),
                "c": round(float(p[4]), 2),
                "v": float(p[5]) if len(p) > 5 else 0.0,
            })
        except Exception:
            continue
    return bars


def _year_bars(pre: str, yy: int) -> list[dict]:
    """取某一年的同花顺日线文件（单次请求，失败返回空）。"""
    try:
        text = _get(THS_LINE % (pre, yy)).decode("utf-8", "replace")
    except Exception:
        return []
    return _parse_ths_line(text)


def ths_bars(code: str, force: bool = False) -> list[dict]:
    """同花顺日线：当前年份文件 + 上一年文件，合并去重，取最近一年。

    两年的文件并行拉，别串行等两轮 RTT（手机网络上差 1 秒多）。
    """
    c = re.sub(r"\D", "", str(code or ""))[:6]
    if len(c) != 6:
        return []
    key = "bars:" + c
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and not force and now - hit[0] < _TTL:
            return hit[1]
    # 同花顺金融数据 API（fuyao）：配了密钥就优先走它；北交所（.BJ）网页接口取不到，也靠它
    try:
        from . import fuyao
        if fuyao.configured():
            rows = fuyao.stock_kline(c, days=KEEP_BARS + 5)
            if len(rows) < 2:
                # 场内外基金（ETF/LOF）：A 股 K 线接口不认，改走同花顺基金日线
                rows = fuyao.fund_kline(c, days=KEEP_BARS + 5)
            if len(rows) >= 2:
                with _LOCK:
                    _CACHE[key] = (now, rows)
                return rows
    except Exception:
        pass
    pre = _prefix(c)
    year = datetime.now().year
    bars: list[dict] = []
    try:
        from . import parallel as _pl
        parts = _pl.run_all(lambda yy: _year_bars(pre, yy), (year, year - 1),
                            workers=2, budget=15.0, timeout=12.0)
    except Exception:
        parts = []
    for part in parts or []:
        if part:
            bars.extend(part)
    merged: dict[str, dict] = {}
    for b in bars:
        merged[b["d"]] = b
    rows = [merged[k] for k in sorted(merged)]
    if len(rows) < 2:
        return []
    rows = rows[-(KEEP_BARS + 5):]
    with _LOCK:
        _CACHE[key] = (now, rows)
    return rows


def realhead(code: str) -> dict:
    """同花顺个股实时头：name / 最新价(10) / 涨跌幅(199112) / 时间。"""
    c = re.sub(r"\D", "", str(code or ""))[:6]
    if len(c) != 6:
        return {}
    # 配了同花顺密钥就先走 fuyao 快照（北交所也能取到；名称用 ticker search 补）
    try:
        from . import fuyao
        if fuyao.configured():
            snap = (fuyao.stock_snapshot([c]) or {}).get(c) or {}
            if snap and snap.get("price") is not None:
                nm = ""
                try:
                    hits = fuyao.stock_search(c, 1)
                    nm = (hits[0].get("name") if hits else "") or ""
                except Exception:
                    nm = ""
                return {"name": nm, "price": snap.get("price"), "pct": snap.get("pct"), "at": ""}
    except Exception:
        pass
    try:
        items = _jsonp(_get(THS_HEAD % _prefix(c)).decode("utf-8", "replace")).get("items") or {}
    except Exception:
        return {}
    def num(v):
        try:
            return round(float(v), 2)
        except Exception:
            return None
    return {
        "name": str(items.get("name") or ""),
        "price": num(items.get("10")),
        "pct": num(items.get("199112")),
        "at": str(items.get("updateTime") or ""),
    }


# ---------------------------------------------------------------- 个股区间
def history(code: str, force: bool = False) -> dict:
    """近一周 / 一月 / 三月 / 半年 / 一年涨幅 + 同花顺日线。"""
    global LAST_ERROR
    c = re.sub(r"\D", "", str(code or ""))[:6]
    if len(c) != 6:
        return {"ok": False, "error": "代码不对"}
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(c)
        if hit and not force and now - hit[0] < _TTL:
            return hit[1]
    # 同一只股票并发点两次（区间涨幅 + K 线）只真正拉一次
    try:
        from . import netlimit as _nl
        return _nl.singleflight("quote:%s:%d" % (c, 1 if force else 0),
                                lambda: _history_build(c, force))
    except Exception:
        return _history_build(c, force)


def _history_build(c: str, force: bool) -> dict:
    """实际取数：日线和实时头并行拉，少等一轮 RTT。"""
    global LAST_ERROR
    now = time.time()
    try:
        from . import parallel as _pl
        parts = _pl.run_all(lambda f: f(), [lambda: ths_bars(c, force),
                                            lambda: realhead(c)],
                            workers=2, budget=20.0, timeout=14.0)
        bars = parts[0] or []
        head = parts[1] or {}
    except Exception:
        bars = ths_bars(c, force)
        head = realhead(c)
    out = {"ok": False, "code": c, "name": head.get("name") or "", "price": None,
           "pct": None, "src": "同花顺",
           "periods": {"w1": None, "m1": None, "m3": None, "m6": None, "y1": None},
           "bars": [], "error": ""}

    closes = [b["c"] for b in bars]
    if len(closes) >= 2:
        last = head.get("price") or closes[-1]
        out.update(ok=True, price=round(float(last), 2))
        pct = head.get("pct")
        if pct is None and closes[-2]:
            pct = round((closes[-1] - closes[-2]) / closes[-2] * 100, 2)
        out["pct"] = pct
        for key, n in DAYS.items():
            if len(closes) > n and closes[-1 - n]:
                base = closes[-1 - n]
                out["periods"][key] = round((closes[-1] - base) / base * 100, 2)
        out["bars"] = bars[-KEEP_BARS:]
        out["bars_from"] = out["bars"][0]["d"] if out["bars"] else ""
    else:
        out["error"] = LAST_ERROR or "同花顺没给这只股票的 K 线（北交所常取不到）"

    if out["ok"]:
        with _LOCK:
            _CACHE[c] = (now, out)
    return out


# ---------------------------------------------------------------- 全市场名单
def _index_path():
    try:
        from . import config
        return config.DATA_DIR / "stock_index.json"
    except Exception:
        return None


def _rows_from_sina(page: int) -> list[dict]:
    try:
        raw = _get(SINA_PAGE % page, timeout=15.0, referer="https://finance.sina.com.cn/")
        rows = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return []
    out = []
    for r in (rows if isinstance(rows, list) else []):
        code = str(r.get("code") or "").strip()
        name = str(r.get("name") or "").strip()
        if len(code) == 6 and code.isdigit() and name:
            out.append({"code": code, "name": name, "market": _market_of(code)})
    return out


def _rows_from_em() -> list[dict]:
    try:
        raw = _get(EM_ALL, timeout=15.0, referer="https://quote.eastmoney.com/")
        diff = (json.loads(raw.decode("utf-8", "replace")).get("data") or {}).get("diff") or []
    except Exception:
        return []
    out = []
    for x in diff:
        code = str(x.get("f12") or "").strip()
        name = str(x.get("f14") or "").strip()
        if len(code) == 6 and code.isdigit() and name:
            out.append({"code": code, "name": name, "market": _market_of(code)})
    return out


def _build_index() -> list[dict]:
    rows = _rows_from_em()
    if len(rows) < 1000:
        rows = []
        try:
            from . import parallel
            pages = list(range(1, 61))
            parts = parallel.run_all(_rows_from_sina, pages, workers=6, budget=90.0, timeout=15.0)
            for part in parts:
                rows.extend(part or [])
        except Exception:
            rows = rows or []
    seen: dict[str, dict] = {}
    for r in rows:
        seen.setdefault(r["code"], r)
    return sorted(seen.values(), key=lambda r: r["code"])


def _index_ready(rows: list[dict]) -> bool:
    return len(rows) >= 1000


def warm() -> int:
    """后台预热全市场名单（启动时调一次，用户搜的时候就不用等）。"""
    rows = _load_index()
    if _index_ready(rows):
        return len(rows)
    with _INDEX_LOCK:
        rows = _build_index()
        if _index_ready(rows):
            _INDEX["rows"] = rows
            _INDEX["ts"] = time.time()
            path = _index_path()
            if path:
                try:
                    path.write_text(json.dumps({"ts": _INDEX["ts"], "rows": rows},
                                               ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass
    return len(rows)


def _load_index() -> list[dict]:
    if _INDEX["rows"] and time.time() - _INDEX["ts"] < _INDEX_TTL:
        return _INDEX["rows"]
    path = _index_path()
    if not path:
        return _INDEX["rows"]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        rows = raw.get("rows") or []
        ts = float(raw.get("ts") or 0)
    except Exception:
        rows, ts = [], 0.0
    if rows and time.time() - ts < _INDEX_TTL:
        _INDEX["rows"] = rows
        _INDEX["ts"] = ts
        return rows
    return _INDEX["rows"]


def search(kw: str, limit: int = 12) -> list[dict]:
    """按代码或名称搜全部 A 股；名字支持前缀 / 包含，代码支持前缀。"""
    q = str(kw or "").strip()
    if not q:
        return []
    rows = _load_index()
    if not _index_ready(rows):
        warm()
        rows = _INDEX["rows"]
    if not rows:
        return []
    ql = q.lower()
    digits = re.sub(r"\D", "", q)
    hits = []
    for r in rows:
        code, name = r["code"], r["name"]
        nl = name.lower()
        if len(digits) >= 3 and code.startswith(digits):
            score = 0 if code == digits else 1
        elif ql == nl:
            score = 0
        elif nl.startswith(ql):
            score = 2
        elif ql in nl:
            score = 3
        elif digits and digits in code:
            score = 4
        else:
            continue
        hits.append((score, len(name), code, r))
    if not hits:
        return []
    hits.sort(key=lambda x: (x[0], x[1], x[2]))
    return [{"code": h[3]["code"], "name": h[3]["name"],
             "market": h[3].get("market") or ""} for h in hits[:limit]]


def resolve(q: str, hint: str = "") -> str:
    """把「600519」或「贵州茅台」解析成 6 位代码。"""
    q = str(q or "").strip()
    if re.fullmatch(r"\d{6}", q):
        return q
    digits = re.sub(r"\D", "", q)
    if len(digits) == 6:
        return digits
    for kw in (q, hint):
        for hit in search(kw, 1):
            return hit["code"]
    return ""
