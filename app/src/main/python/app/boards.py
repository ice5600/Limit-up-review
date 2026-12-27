# -*- coding: utf-8 -*-
"""同花顺板块（概念 / 行业）索引 + 日 K 线。

板块行情页已经按板块聚合个股，但只有当日涨幅；这里补两块能力：
  - 按名字搜板块（概念 885/886 开头、行业 881 开头），代码或名字都能搜；
  - 板块指数日线，同样给「一周 / 一月 / 三月 / 半年 / 一年」。

数据源（全部走同花顺，和个股同一个 K 线接口）：
  索引：https://q.10jqka.com.cn/gn/      概念，页面里 gnSection 就是 platecode→platename
        https://q.10jqka.com.cn/thshy/  行业，链接里 /thshy/detail/code/88xxxx/
  日线：https://d.10jqka.com.cn/v6/line/48_<code>/01/<年>.js
  实时：https://d.10jqka.com.cn/v6/realhead/48_<code>/last.js

索引一天一刷（落盘 data/board_index.json），取不到就用磁盘上一份，绝不抛给调用方。
"""
from __future__ import annotations

import gzip
import json
import re
import threading
import time
import urllib.request
from datetime import datetime

from . import config, quotes

GN_URL = "https://q.10jqka.com.cn/gn/"
HY_URL = "https://q.10jqka.com.cn/thshy/"
LINE_URL = "https://d.10jqka.com.cn/v6/line/48_%s/01/%s.js"
HEAD_URL = "https://d.10jqka.com.cn/v6/realhead/48_%s/last.js"
REF = "https://q.10jqka.com.cn/"
UA = quotes.UA
DAYS = quotes.DAYS
KEEP_BARS = quotes.KEEP_BARS

_TTL = 43200.0          # 板块名单 12 小时一刷
_KL_TTL = 300.0         # 板块日线 5 分钟
_LOCK = threading.Lock()
_INDEX: dict = {"rows": [], "ts": 0.0}
_CACHE: dict[str, tuple[float, dict]] = {}
LAST_ERROR = ""


# ---------------------------------------------------------------- 取数
def _fetch(url: str, timeout: float = 12.0) -> str:
    """浏览器伪装 + 限流（q.10jqka 有反爬，速率已压到 0.8/s）。"""
    try:
        from . import netlimit as _nl
        return _nl.get_text(url, encoding="gbk", referer=REF, retries=1, timeout=timeout)
    except Exception:
        pass
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Referer": REF, "Accept-Encoding": "gzip", "Accept": "*/*",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
    for enc in ("gbk", "gb18030", "utf-8"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "replace")


def _concept_rows() -> list[dict]:
    """概念：gn/ 页里的 gnSection（platecode / platename）。"""
    text = _fetch(GN_URL)
    m = re.search(r'id="gnSection"\s+value=\'(.*?)\'', text, re.S)
    if not m:
        return []
    try:
        raw = json.loads(m.group(1))
    except Exception:
        return []
    out = []
    for item in (raw.values() if isinstance(raw, dict) else raw):
        if not isinstance(item, dict):
            continue
        code = str(item.get("platecode") or "").strip()
        name = str(item.get("platename") or "").strip()
        if re.fullmatch(r"88\d{4}", code) and name:
            out.append({"code": code, "name": name, "kind": "概念"})
    return out


def _industry_rows() -> list[dict]:
    """行业：thshy/ 页里 /thshy/detail/code/88xxxx/ 的链接文字。"""
    text = _fetch(HY_URL)
    out, seen = [], set()
    for code, name in re.findall(r'/thshy/detail/code/(\d{6})/"[^>]*>([^<]{2,14})</a>', text):
        name = re.sub(r"\s+", "", name)
        if not name or code in seen or not re.fullmatch(r"88\d{4}", code):
            continue
        seen.add(code)
        out.append({"code": code, "name": name, "kind": "行业"})
    return out


def _disk_path():
    try:
        return config.DATA_DIR / "board_index.json"
    except Exception:
        return None


def _load_disk() -> list[dict]:
    path = _disk_path()
    if not path:
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    rows = raw.get("rows") if isinstance(raw, dict) else None
    ts = float(raw.get("ts") or 0) if isinstance(raw, dict) else 0.0
    if rows:
        _INDEX["rows"] = rows
        _INDEX["ts"] = ts
    return rows or []


def _save_disk(rows: list[dict], ts: float) -> None:
    path = _disk_path()
    if not path:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"ts": ts, "rows": rows}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def index(force: bool = False) -> list[dict]:
    """概念 + 行业板块名单（代码、名字、类型）。"""
    global LAST_ERROR
    now = time.time()
    with _LOCK:
        rows = _INDEX["rows"]
        if rows and not force and now - _INDEX["ts"] < _TTL:
            return rows
    if not rows:
        rows = _load_disk()
        if rows and not force and now - _INDEX["ts"] < _TTL:
            return rows
    parts: list[dict] = []
    try:
        parts.extend(_concept_rows())
    except Exception as exc:
        LAST_ERROR = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    try:
        parts.extend(_industry_rows())
    except Exception as exc:
        LAST_ERROR = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    merged: dict[str, dict] = {}
    for r in parts:
        merged.setdefault(r["code"], r)
    if len(merged) >= 30:
        rows = sorted(merged.values(), key=lambda r: (r["kind"], r["name"]))
        with _LOCK:
            _INDEX["rows"] = rows
            _INDEX["ts"] = now
        _save_disk(rows, now)
        LAST_ERROR = ""
        return rows
    with _LOCK:
        old = _INDEX["rows"]
    return old


def search(kw: str, limit: int = 12) -> list[dict]:
    """按名字或板块代码搜；名字支持前缀 / 包含，代码支持前缀。"""
    q = str(kw or "").strip()
    if not q:
        return []
    rows = index()
    if not rows:
        return []
    ql, digits = q.lower(), re.sub(r"\D", "", q)
    hits = []
    for r in rows:
        code, name = r["code"], r["name"]
        nl = name.lower()
        if digits and code.startswith(digits):
            score = 0 if code == digits else 1
        elif ql == nl:
            score = 0
        elif nl.startswith(ql):
            score = 2
        elif ql in nl:
            score = 3
        else:
            continue
        hits.append((score, len(name), code, r))
    hits.sort(key=lambda x: (x[0], x[1], x[2]))
    return [{"code": h[3]["code"], "name": h[3]["name"], "kind": h[3]["kind"],
             "type": "board"} for h in hits[:limit]]


def _name_of(code: str) -> dict:
    for r in index():
        if r["code"] == code:
            return r
    return {}


# ---------------------------------------------------------------- 板块日线
def bars(code: str, force: bool = False) -> list[dict]:
    c = re.sub(r"\D", "", str(code or ""))[:6]
    if not re.fullmatch(r"88\d{4}", c):
        return []
    key = "bars:" + c
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and not force and now - hit[0] < _KL_TTL:
            return hit[1]
    # 配了同花顺密钥就先走 fuyao（886xxx.TI / 881xxx.TI 板块日线，北交所概念也通）
    try:
        from . import fuyao
        if fuyao.configured():
            rows = fuyao.index_kline(c, days=KEEP_BARS + 5)
            if len(rows) >= 2:
                with _LOCK:
                    _CACHE[key] = (now, rows)
                return rows
    except Exception:
        pass
    raw: list[dict] = []
    year = datetime.now().year
    for yy in (year, year - 1):
        try:
            text = _fetch(LINE_URL % (c, yy), timeout=10.0)
        except Exception:
            continue
        raw.extend(quotes._parse_ths_line(text))
        if len(raw) >= KEEP_BARS + 10:
            break
    merged: dict[str, dict] = {}
    for b in raw:
        merged[b["d"]] = b
    rows = [merged[k] for k in sorted(merged)]
    if len(rows) < 2:
        return []
    rows = rows[-(KEEP_BARS + 5):]
    with _LOCK:
        _CACHE[key] = (now, rows)
    return rows


def realhead(code: str) -> dict:
    c = re.sub(r"\D", "", str(code or ""))[:6]
    if not re.fullmatch(r"88\d{4}", c):
        return {}
    try:
        from . import fuyao
        if fuyao.configured():
            snap = (fuyao.index_snapshot([c]) or {}).get(c) or {}
            if snap and snap.get("price") is not None:
                return {"name": "", "price": snap.get("price"),
                        "pct": snap.get("pct"), "at": ""}
    except Exception:
        pass
    try:
        items = quotes._jsonp(_fetch(HEAD_URL % c, timeout=8.0)).get("items") or {}
    except Exception:
        return {}
    def num(v):
        try:
            return round(float(v), 2)
        except Exception:
            return None
    return {"name": str(items.get("name") or ""), "price": num(items.get("10")),
            "pct": num(items.get("199112")), "at": str(items.get("updateTime") or "")}


def history(code: str, force: bool = False) -> dict:
    """板块指数：五个区间涨幅 + 日线。"""
    c = re.sub(r"\D", "", str(code or ""))[:6]
    if not re.fullmatch(r"88\d{4}", c):
        return {"ok": False, "error": "板块代码不对", "code": c}
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(c)
        if hit and not force and now - hit[0] < _KL_TTL:
            return hit[1]
    meta = _name_of(c)
    rows = bars(c, force)
    head = realhead(c)
    out = {"ok": False, "code": c, "name": head.get("name") or meta.get("name") or "",
           "kind": meta.get("kind") or "板块", "price": None, "pct": None, "src": "同花顺",
           "periods": {"w1": None, "m1": None, "m3": None, "m6": None, "y1": None},
           "bars": [], "error": ""}
    closes = [b["c"] for b in rows]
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
        out["bars"] = rows[-KEEP_BARS:]
        out["bars_from"] = out["bars"][0]["d"] if out["bars"] else ""
    else:
        out["error"] = "同花顺没给这个板块的日线，换个板块试试"
    if out["ok"]:
        with _LOCK:
            _CACHE[c] = (now, out)
    return out

# ---------------------------------------------------------------- 板块成分股（同花顺）
GN_DETAIL = "https://q.10jqka.com.cn/gn/detail/code/%s/"
HY_DETAIL = "https://q.10jqka.com.cn/thshy/detail/code/%s/"

# 注意域名是 stockpage.10jqka.com.CN（漏掉 .cn 就一条都解析不出来）
_MEM_CACHE: dict = {}
_MEM_TTL = 3600.0        # 板块成分 1 小时内复用：只有首次慢，之后秒出
_ROW_CODE = re.compile(r'stockpage\.10jqka\.com\.cn/(\d{6})/?["\']')
_ROW_NAME = re.compile(r'stockpage\.10jqka\.com\.cn/(\d{6})["\'][^>]*>([^<]{2,12})<')


def _fast_fetch(url: str, timeout: float = 6.0) -> str:
    """一次请求，不重试不等待退避（用于可放弃的补抓）。"""
    from . import netlimit
    return netlimit.get_text(url, referer=REF, retries=0, timeout=timeout)


def board_members(code: str, top: int = 3, fast: bool = False) -> list[dict]:
    """同花顺板块成分股：概念走 gn/、行业走 thshy/，一次请求拿全表。

    返回按涨幅降序的前 top 只，字段 {code, name, pct}。
    东财 push2 整段被墙时，这条链路依然能给出「领涨股」。
    """
    c = str(code or "").strip()
    if not re.fullmatch(r"88\d{4}", c):
        return []
    # 命中缓存直接返回（q.10jqka 限流 0.8/s，30 个板块每块重抓要 35 秒以上）
    _ck = "mem:" + c
    _hit = _MEM_CACHE.get(_ck)
    if _hit and time.time() - _hit[0] < _MEM_TTL:
        return _hit[1]
    text = ""
    # thshy 详情页对概念/行业都有效；gn 详情页基本都返回「暂无成份股数据」，不用试
    for tpl in (HY_DETAIL, GN_DETAIL):
        try:
            # fast=True：被 403 限流时快速失败（默认那条路会重试 + 退避，单块要 15 秒）
            got = _fetch(tpl % c, timeout=6.0) if not fast else _fast_fetch(tpl % c)
        except Exception:
            continue
        if got and "暂无成份股数据" not in got and _ROW_CODE.search(got):
            text = got
            break
    if not text:
        return []
    names = {m.group(1): m.group(2).strip() for m in _ROW_NAME.finditer(text)}
    out: list[dict] = []
    seen = set()
    for row in re.findall(r"<tr>(.*?)</tr>", text, re.S):
        m = _ROW_CODE.search(row)
        if not m:
            continue
        scode = m.group(1)
        if scode in seen or not scode.startswith(("60", "00", "30", "68")):
            continue
        seen.add(scode)
        # 列序固定：0 序号 / 1 代码 / 2 名称 / 3 现价 / 4 涨跌幅(%) / 5 涨跌 / 6 涨速 ...
        # 必须按列号取，不能「取第一个 ±20 内的数」—— 现价常落在 ±20 之间会被误当成涨跌幅。
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        pct = None
        if len(cells) > 4:
            raw_v = re.sub(r"<[^>]+>", "", cells[4]).strip()
            if raw_v in ("--", "", "-"):
                raw_v = ""
            try:
                pct = float(raw_v) if raw_v else None
            except Exception:
                pct = None
        out.append({"code": scode, "name": names.get(scode, ""), "pct": pct})
    out.sort(key=lambda r: -(r["pct"] if isinstance(r["pct"], (int, float)) else -999))
    result = out[:max(1, top)]
    if result:
        _MEM_CACHE[_ck] = (time.time(), result)
    return result
