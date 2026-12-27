# -*- coding: utf-8 -*-
"""基金：T+0 / T+1 场内 ETF、股票型 / 混合型场外基金，各取涨幅前 30。

T+0/T+1 用新浪批量行情（跨境、债券、黄金、货币 -> T+0；A股 ETF -> T+1）；
股票型/混合型走天天基金排行接口（日涨幅降序）。
"""
from __future__ import annotations

import json
import re
import threading
import time

import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122 Mobile Safari/537.36")
SINA = "https://hq.sinajs.cn/list="
SINA_REF = "https://finance.sina.com.cn/"
RANK = ("https://fund.eastmoney.com/data/rankhandler.aspx?op=ph&dt=kf&ft=%s&rs=&gs=0"
        "&sc=rzdf&st=desc&pi=1&pn=%d&dx=1")
RANK_REF = "https://fund.eastmoney.com/data/fundranking.html"

# 场内 ETF：T+0（跨境/债券/黄金/货币，当日可回转）
ETF_T0 = [
    "sh513050", "sh513100", "sh513500", "sh513180", "sh513330", "sh513060",
    "sh513520", "sh513030", "sh513080", "sz159920", "sz159941", "sz164824",
    "sz161125", "sz160416", "sz162411", "sh513880", "sh511010", "sh511260",
    "sh511380", "sh518880", "sh518800", "sz159934", "sh511990", "sh511660",
    "sz159001", "sh513230", "sh513660", "sz159740", "sh513690", "sh513200",
]
# 场内 ETF：T+1（A股宽基/行业/主题）
ETF_T1 = [
    "sh510300", "sh510500", "sh510050", "sh588000", "sz159915", "sh512880",
    "sh512480", "sh515790", "sh512690", "sh512170", "sh515030", "sh516160",
    "sh512660", "sh512800", "sh512400", "sh512580", "sz159949", "sz159919",
    "sh510880", "sh515180", "sh512010", "sz159928", "sh512980", "sh515050",
    "sz159995", "sh512760", "sh516010", "sz159869", "sh512720", "sh515000",
]

_TTL = 60.0
_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, dict]] = {}
LAST_ERROR = ""


def _get(url: str, ref: str, timeout: float = 10.0) -> bytes:
    """浏览器伪装 + 限流。"""
    try:
        from . import netlimit as _nl
        return _nl.call(lambda: _get_raw(url, ref, timeout), url,
                        retries=1, timeout=timeout + 4)
    except Exception:
        return _get_raw(url, ref, timeout)


def _get_raw(url: str, ref: str, timeout: float = 10.0) -> bytes:
    try:
        from . import netlimit as _nl
        hdrs = _nl.headers(url, referer=ref)
    except Exception:
        hdrs = {"User-Agent": UA, "Referer": ref}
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


def _etf_rows(codes: list[str]) -> list[dict]:
    try:
        raw = _get(SINA + ",".join(codes), SINA_REF).decode("gbk", "replace")
    except Exception as exc:
        global LAST_ERROR
        LAST_ERROR = "%s: %s" % (type(exc).__name__, str(exc)[:120])
        return []
    rows = []
    for line in raw.splitlines():
        m = re.search(r'hq_str_((?:sh|sz)\d+)="(.*)"', line)
        if not m:
            continue
        code, body = m.group(1), m.group(2)
        if not body.strip():
            continue
        f = body.split(",")
        if len(f) < 5:
            continue
        try:
            prev = float(f[2])
            cur = float(f[3])
        except Exception:
            continue
        if not prev:
            continue
        rows.append({
            "code": code[2:],
            "market": code[:2],
            "name": f[0],
            "price": round(cur, 3),
            "pct": round((cur - prev) / prev * 100, 2),
        })
    rows.sort(key=lambda r: -(r["pct"] if r["pct"] is not None else -99))
    return rows


def _rank(ft: str, n: int = 30) -> list[dict]:
    try:
        raw = _get(RANK % (ft, n), RANK_REF).decode("utf-8", "replace")
    except Exception as exc:
        global LAST_ERROR
        LAST_ERROR = "%s: %s" % (type(exc).__name__, str(exc)[:120])
        return []
    m = re.search(r"datas:\[(.*?)\]", raw, re.S)
    if not m:
        return []
    out = []
    for chunk in re.findall(r'"([^"]+)"', m.group(1)):
        f = chunk.split(",")
        if len(f) < 12:
            continue
        try:
            out.append({
                "code": f[0],
                "name": f[1],
                "nav": f[4],
                "day": float(f[6]) if f[6] not in ("", "--") else None,
                "w1": f[7], "m1": f[8], "m3": f[9], "m6": f[10], "y1": f[11],
            })
        except Exception:
            continue
    return out[:n]


def snapshot(force: bool = False) -> dict:
    now = time.time()
    with _LOCK:
        hit = _CACHE.get("funds")
        if hit and not force and now - hit[0] < _TTL:
            return hit[1]
    # 场内 ETF 一次批量 + 场外三张榜并行拉：打开基金窗口不用串行等 5 秒多
    from . import parallel as _pl
    t0_codes = {c[2:] for c in ETF_T0}
    t1_codes = {c[2:] for c in ETF_T1}
    jobs = [
        lambda: _etf_rows(ETF_T0 + ETF_T1),
        lambda: _rank("gp", 30),
        lambda: _rank("hh", 30),
        lambda: _rank("zs", 30),
    ]
    parts = _pl.run_all(lambda f: f(), jobs, workers=4, budget=30.0, timeout=20.0)
    etf = parts[0] or []
    t0 = [r for r in etf if str(r.get("code")) in t0_codes][:30]
    t1 = [r for r in etf if str(r.get("code")) in t1_codes][:30]
    for r in t0 + t1:
        r["sector"] = sector_of(r.get("name"))
    seen = set()
    merged = []
    for r in (parts[1] or []) + (parts[2] or []):
        code = r.get("code")
        if code in seen:
            continue
        seen.add(code)
        merged.append(r)
    merged.sort(key=lambda r: -(r["day"] if r["day"] is not None else -999))
    active = merged[:30]
    for r in active:
        r["sector"] = sector_of(r.get("name"))
    index_funds = parts[3] or []
    for r in index_funds:
        r["sector"] = sector_of(r.get("name"))
    global _ETF_NAMES
    if etf:
        _ETF_NAMES = {str(r.get("code")): str(r.get("name")) for r in etf if r.get("code")}
    data = {
        "ok": bool(t0 or t1 or active or index_funds),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "t0": t0,
        "t1": t1,
        "active": active,
        "index": index_funds,
        "error": LAST_ERROR,
    }
    if t0 or t1 or active:
        with _LOCK:
            _CACHE["funds"] = (now, data)
    return data


# ---------------------------------------------------------------- 板块标签
SECTOR_RULES = [
    (("半导体", "芯片", "集成电路", "电子", "存储", "光刻"), "半导体"),
    (("医药", "医疗", "生物", "健康", "创新药", "疫苗", "CXO"), "医药"),
    (("军工", "国防", "航天", "航空"), "军工"),
    (("新能源", "光伏", "锂电", "储能", "风电", "电池"), "新能源"),
    (("消费", "白酒", "食品", "饮料", "家电", "零售"), "消费"),
    (("人工智能", "AI", "算力", "软件", "云计算", "数据", "通信", "5G", "信息", "科技", "计算机", "互联网"), "科技"),
    (("有色", "黄金", "稀土", "铜", "资源", "矿业"), "资源"),
    (("银行", "金融", "证券", "保险", "券商"), "金融"),
    (("地产", "房地产", "基建", "建筑"), "地产基建"),
    (("汽车", "智能车", "车"), "汽车"),
    (("农业", "养殖", "种植", "food"), "农业"),
    (("传媒", "游戏", "文化", "影视"), "传媒"),
    (("化工", "材料", "化学"), "化工"),
    (("煤炭", "石油", "能源", "油气"), "能源"),
    (("电力", "电网", "公用"), "电力"),
    (("港股", "恒生", "中概"), "港股"),
    (("纳指", "标普", "美股", "道琼斯", "日经", "德国", "法国", "印度"), "海外"),
    (("债", "国债", "信用"), "债券"),
    (("黄金", "贵金属"), "黄金"),
    (("货币", "添益", "保证金", "理财"), "货币"),
]


def sector_of(name: str) -> str:
    text = str(name or "")
    for keys, label in SECTOR_RULES:
        for k in keys:
            if k and k in text:
                return label
    return "宽基"


def _merge_rank(n: int = 30) -> list[dict]:
    """股票型 + 混合型合并，只按当日涨幅排序取前 n。"""
    rows = _rank("gp", 30) + _rank("hh", 30)
    seen = set()
    merged = []
    for r in rows:
        if r["code"] in seen:
            continue
        seen.add(r["code"])
        merged.append(r)
    merged.sort(key=lambda r: -(r["day"] if r["day"] is not None else -999))
    return merged[:n]


# ---------------------------------------------------------------- 搜索与周期涨幅
SUGGEST = ("https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx"
           "?m=1&key=%s&_=%d")
SUGGEST_REF = "https://fund.eastmoney.com/"
LSJZ = ("https://api.fund.eastmoney.com/f10/lsjz?callback=cb&fundCode=%s"
        "&pageIndex=%d&pageSize=60&_=%d")

_ETF_NAMES: dict[str, str] = {}


def etf_names() -> dict[str, str]:
    """场内 ETF 代码 -> 名称（顺带缓存，搜索用）。"""
    global _ETF_NAMES
    if _ETF_NAMES:
        return _ETF_NAMES
    rows = _etf_rows(ETF_T0 + ETF_T1)
    _ETF_NAMES = {str(r.get("code")): str(r.get("name")) for r in rows if r.get("code")}
    return _ETF_NAMES


def _nav_from_js(code: str, limit: int = 320) -> list[tuple[str, float]]:
    """一次请求拿到全部历史净值（东财 pingzhongdata，约 1 秒，替代翻 16 页）。"""
    url = ("https://fund.eastmoney.com/pingzhongdata/%s.js?v=%d"
           % (code, int(time.time() * 1000)))
    try:
        text = _get(url, "https://fund.eastmoney.com/%s.html" % code).decode("utf-8", "replace")
    except Exception:
        return []
    m = re.search(r"Data_netWorthTrend\s*=\s*(\[.*?\])\s*;", text, re.S)
    if not m:
        return []
    try:
        arr = json.loads(m.group(1))
    except Exception:
        return []
    try:
        from datetime import datetime, timezone, timedelta
        cst = timezone(timedelta(hours=8))
    except Exception:
        cst = None
    out: list[tuple[str, float]] = []
    seen = set()
    for it in reversed(arr):
        try:
            ms = float(it.get("x") or 0)
            v = float(it.get("y"))
        except Exception:
            continue
        if ms <= 0:
            continue
        try:
            if cst is not None:
                d = datetime.fromtimestamp(ms / 1000.0, cst).strftime("%Y-%m-%d")
            else:
                d = time.strftime("%Y-%m-%d", time.localtime(ms / 1000.0))
        except Exception:
            continue
        if d in seen:
            continue
        seen.add(d)
        out.append((d, round(v, 4)))
        if len(out) >= limit:
            break
    return out


def _nav_series(code: str, pages: int = 14) -> list[tuple[str, float]]:
    """场外基金净值序列（最新在前）。先走单请求全量，失败再翻页兜底。"""
    fast = _nav_from_js(code)
    if len(fast) >= 6:
        return fast
    vals: list[tuple[str, float]] = []
    for i in range(1, pages + 1):
        try:
            raw = _get(LSJZ % (code, i, int(time.time() * 1000)),
                       "https://fundf10.eastmoney.com/jjjz_%s.html" % code).decode("utf-8", "replace")
        except Exception:
            break
        m = re.search(r'"LSJZList":\[(.*?)\]', raw, re.S)
        if not m:
            break
        got = 0
        for chunk in re.findall(r'\{[^{}]*\}', m.group(1)):
            d = re.search(r'"FSRQ":"([^"]+)"', chunk)
            v = re.search(r'"DWJZ":"([^"]+)"', chunk)
            if not d or not v:
                continue
            try:
                vals.append((d.group(1), float(v.group(1))))
                got += 1
            except Exception:
                continue
        if got == 0 or len(vals) >= 540:
            break
    return vals


def _pct_n(vals: list[tuple[str, float]], n: int):
    if len(vals) <= n:
        return None
    cur, base = vals[0][1], vals[n][1]
    if not base:
        return None
    return round((cur - base) / base * 100, 2)


def search(kw: str, limit: int = 10) -> list[dict]:
    """搜基金：场外（代码/名称）+ 场内 T+0 / T+1（代码/名称）。"""
    q = re.sub(r"\s+", "", str(kw or ""))[:24]
    if not q:
        return []
    out: list[dict] = []
    up = q.upper()
    # 场内 ETF 先匹配（代码或名称）
    names = etf_names()
    t0 = {c[2:] for c in ETF_T0}
    t1 = {c[2:] for c in ETF_T1}
    for code, name in names.items():
        if q in code or up in str(name).upper():
            kind = "T+0" if code in t0 else ("T+1" if code in t1 else "场内")
            out.append({"code": code, "name": name, "kind": kind,
                        "market": "etf", "sector": sector_of(name)})
            if len(out) >= limit:
                break
    if len(out) >= limit:
        return out[:limit]
    # 场外基金
    try:
        raw = _get(SUGGEST % (urllib.parse.quote(q), int(time.time() * 1000)), SUGGEST_REF)
        data = json.loads(raw.decode("utf-8", "replace"))
        for it in (data.get("Datas") or []):
            base = it.get("FundBaseInfo") or {}
            code = str(it.get("CODE") or "")
            name = str(it.get("NAME") or base.get("SHORTNAME") or "")
            if not code or not name:
                continue
            if any(x["code"] == code for x in out):
                continue
            out.append({"code": code, "name": name, "kind": str(base.get("FTYPE") or "场外"),
                        "market": "fund", "sector": sector_of(name)})
            if len(out) >= limit:
                break
    except Exception:
        pass
    return out[:limit]


_DETAIL_CACHE: dict[str, tuple[float, dict]] = {}
_DETAIL_TTL = 300.0


def detail(code: str, market: str = "") -> dict:
    """单只基金/ETF：近一周 / 一月 / 三月 / 半年 / 一年 + K线或净值走势。

    场内 ETF 走同花顺日线（有开高低收，前端画蜡烛）；场外基金没有 K 线，
    给净值序列（date, nav），前端画折线，时间轴一样。
    """
    c = re.sub(r"\D", "", str(code or ""))[:6]
    if not c:
        return {"ok": False, "error": "代码不对"}
    key = c + "|" + str(market or "")
    now = time.time()
    with _LOCK:
        hit = _DETAIL_CACHE.get(key)
        if hit and now - hit[0] < _DETAIL_TTL:
            return hit[1]
    etf_codes = {x[2:] for x in ETF_T0 + ETF_T1}
    if market == "etf" or c in etf_codes:
        from . import quotes
        h = quotes.history(c, force=False)
        out = {"ok": bool(h.get("ok")), "kind": "场内", "code": c,
               "name": h.get("name"), "price": h.get("price"), "pct": h.get("pct"),
               "periods": h.get("periods"), "bars": h.get("bars") or [],
               "sector": sector_of(h.get("name")),
               "manager": _manager_block(c),
               "error": h.get("error") or ""}
        if out.get("ok"):
            with _LOCK:
                _DETAIL_CACHE[key] = (now, out)
        return out
    vals = _nav_series(c)
    if len(vals) < 6:
        return {"ok": False, "kind": "场外", "code": c, "error": "净值没取到",
                "periods": {"w1": None, "m1": None, "m3": None, "m6": None, "y1": None}}
    # 净值序列最新在前，画图要正序
    nav = [{"d": d, "c": v} for d, v in reversed(vals[:260])]
    out = {"ok": True, "kind": "场外", "code": c,
           "name": etf_names().get(c) or "",
           "price": vals[0][1], "pct": None,
           "periods": {"w1": _pct_n(vals, 5), "m1": _pct_n(vals, 21),
                       "m3": _pct_n(vals, 63), "m6": _pct_n(vals, 125),
                       "y1": _pct_n(vals, 250)},
           "nav": nav, "manager": _manager_block(c), "error": ""}
    with _LOCK:
        _DETAIL_CACHE[key] = (now, out)
    return out


# ── 自选基金（收藏）＋实时估值＋今日/累计盈亏 ───────────────────────
_WATCH_LOCK = threading.RLock()          # 可重入：watch_change 持锁里还会调 watch_list
_WATCH_TTL = 10.0
_WATCH_CACHE: dict = {"ts": 0.0, "items": []}


def _watch_path():
    try:
        from . import config
        return config.DATA_DIR / "fund_watch.json"
    except Exception:
        return None


def _watch_read() -> list:
    p = _watch_path()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        items = raw.get("items") if isinstance(raw, dict) else raw
        return [dict(x) for x in (items or []) if isinstance(x, dict) and x.get("code")]
    except Exception:
        return []


def _watch_write(items) -> None:
    p = _watch_path()
    if not p:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def _today_cst() -> str:
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


def _watch_quotes(items) -> None:
    """给每条自选基金填上最新价/净值与当日涨跌幅（pct）。

    场内 ETF/LOF：新浪批量行情（实时）；场外基金：最新两条净值算日涨幅。
    配了同花顺密钥时优先走 fuyao（场内快照 + 场外净值快照）。
    """
    etf_set = {x[2:] for x in ETF_T0 + ETF_T1}
    quotes = {}
    for it in items:
        c = re.sub(r"\D", "", str(it.get("code") or ""))[:6]
        if it.get("market") == "etf" or c in etf_set:
            quotes[c] = True
    # 场内
    etf_codes = [c for c in quotes if quotes[c]]
    if etf_codes:
        got = {}
        try:
            from . import fuyao
            if fuyao.configured():
                got = fuyao.fund_market_snapshot(etf_codes) or {}
        except Exception:
            got = {}
        if not got:
            # 新浪批量行情要带市场前缀（sh510300 / sz159915）
            syms = [("sh" if c.startswith(("5", "6")) else "sz") + c for c in etf_codes]
            for r in _etf_rows(syms):
                got[r["code"]] = {"price": r.get("price"), "pct": r.get("pct"), "name": r.get("name")}
        for it in items:
            c = re.sub(r"\D", "", str(it.get("code") or ""))[:6]
            if it.get("market") == "etf" or c in etf_set:
                q = got.get(c) or {}
                it["price"] = q.get("price")
                it["pct"] = q.get("pct")
                it["quote_src"] = "场内实时"
                if q.get("name") and not it.get("name"):
                    it["name"] = q.get("name")
    # 场外
    for it in items:
        c = re.sub(r"\D", "", str(it.get("code") or ""))[:6]
        if it.get("market") == "etf" or c in etf_set:
            continue
        pct = None
        nav = it.get("nav")
        try:
            from . import fuyao
            if fuyao.configured():
                snap = (fuyao.fund_nav_snapshot([c]) or {}).get(c) or {}
                if snap:
                    nav = snap.get("nav")
                    pct = snap.get("pct")
                    it["nav_date"] = snap.get("nav_date") or ""
        except Exception:
            pass
        if pct is None or nav is None:
            try:
                vals = _nav_series(c)
                if len(vals) >= 2:
                    nav = vals[0][1]
                    prev = vals[1][1]
                    if prev:
                        pct = round((nav - prev) / prev * 100.0, 2)
                    it["nav_date"] = vals[0][0]
            except Exception:
                pass
        it["nav"] = nav
        it["pct"] = pct
        it["price"] = nav
        it["quote_src"] = "净值"


def watch_list(force: bool = False) -> dict:
    """自选基金列表 + 实时估值 + 今日盈亏 + 累计盈亏（日期换了自动结转到第二天）。"""
    now = time.time()
    with _WATCH_LOCK:
        if not force and _WATCH_CACHE["items"] and now - _WATCH_CACHE["ts"] < _WATCH_TTL:
            return {"ok": True, "items": _WATCH_CACHE["items"], "today": _today_cst()}
        items = _watch_read()
        if not items:
            _WATCH_CACHE["ts"] = now
            _WATCH_CACHE["items"] = []
            return {"ok": True, "items": [], "today": _today_cst()}
        today = _today_cst()
        # 上一个交易日收益 → 累计（acc_pct），再算今天
        for it in items:
            if it.get("last_day") and it.get("last_day") != today:
                lp = it.get("last_pct")
                if isinstance(lp, (int, float)):
                    it["acc_pct"] = round(float(it.get("acc_pct") or 0.0) + float(lp), 3)
                it["last_pct"] = None
                it["last_day"] = today
        _watch_quotes(items)
        for it in items:
            pct = it.get("pct")
            if isinstance(pct, (int, float)):
                it["last_pct"] = pct
                it["last_day"] = today
            amt = float(it.get("amount") or 0.0)
            pct_v = float(pct) if isinstance(pct, (int, float)) else None
            acc = float(it.get("acc_pct") or 0.0)
            it["today_pnl"] = round(amt * pct_v / 100.0, 2) if pct_v is not None else None
            it["total_pct"] = round(acc + pct_v, 3) if pct_v is not None else round(acc, 3)
            it["total_pnl"] = round(amt * (it["total_pct"]) / 100.0, 2)
            it["value"] = round(amt * (1 + (it["total_pct"]) / 100.0), 2) if amt else 0.0
        _watch_write(items)
        _WATCH_CACHE["ts"] = now
        _WATCH_CACHE["items"] = items
        return {"ok": True, "items": items, "today": today}


def watch_change(payload: dict) -> dict:
    """add / remove / amount（自选基金持久化在 data/fund_watch.json）。"""
    payload = payload or {}
    action = str(payload.get("action") or "").strip().lower()
    code = re.sub(r"\D", "", str(payload.get("code") or ""))[:6]
    if not code:
        return {"ok": False, "error": "缺基金代码"}
    with _WATCH_LOCK:
        items = _watch_read()
        cur = None
        for it in items:
            if str(it.get("code")) == code:
                cur = it
                break
        if action == "remove":
            items = [it for it in items if str(it.get("code")) != code]
            _watch_write(items)
            _WATCH_CACHE["ts"] = 0.0
            return {"ok": True, "items": watch_list(force=True).get("items") or []}
        if action == "add":
            amount = payload.get("amount")
            try:
                amount = float(amount) if amount not in (None, "") else 0.0
            except Exception:
                amount = 0.0
            market = str(payload.get("market") or "").strip()
            if market not in ("etf", "fund"):
                market = "etf" if code in {x[2:] for x in ETF_T0 + ETF_T1} else "fund"
            if cur is None:
                cur = {"code": code, "name": str(payload.get("name") or ""),
                       "market": market, "amount": amount, "acc_pct": 0.0,
                       "last_day": _today_cst(), "last_pct": None, "added": _today_cst()}
                items.append(cur)
            else:
                if payload.get("name"):
                    cur["name"] = str(payload.get("name"))
                if "amount" in payload:
                    cur["amount"] = amount
            _watch_write(items)
            _WATCH_CACHE["ts"] = 0.0
            return {"ok": True, "items": watch_list(force=True).get("items") or []}
        if action == "amount":
            if cur is None:
                return {"ok": False, "error": "这只基金不在收藏里"}
            try:
                cur["amount"] = float(payload.get("amount"))
            except Exception:
                return {"ok": False, "error": "金额格式不对"}
            _watch_write(items)
            _WATCH_CACHE["ts"] = 0.0
            return {"ok": True, "items": watch_list(force=True).get("items") or []}
    return {"ok": False, "error": "未知操作"}


def _manager_block(code: str) -> dict:
    """基金经理 + 六边形能力值（0~100）。需要同花顺 fuyao 密钥，未配置时给提示。"""
    try:
        from . import fuyao
        if not fuyao.configured():
            return {"ok": False, "note": "填同花顺密钥后（投资日历窗口）可看基金经理能力"}
        prof = fuyao.fund_profile(code) or {}
        mi = prof.get("manager_info") or []
        m0 = mi[0] if mi else {}
        mid = str(m0.get("manager_id") or "")
        if not mid:
            return {"ok": False, "note": "没取到基金经理信息"}
        style = fuyao.fund_manager(mid, "investment-style") or {}
        perf = fuyao.fund_manager(mid, "performance") or {}
        exp = fuyao.fund_manager(mid, "experience") or {}
        import math
        ret, peer = 0.0, 0.0
        try:
            items = perf.get("item") or []
            if items:
                ret = float(items[-1].get("manager_return_pct") or 0.0)
                peer = float(items[-1].get("peer_return_pct") or 0.0)
        except Exception:
            pass
        years = 0.0
        try:
            hist = (exp.get("item") or [{}])[0].get("investment_history") or {}
            starts = [str(v.get("start") or "")[:4] for v in hist.values() if isinstance(v, dict)]
            starts = [x for x in starts if x.isdigit()]
            if starts:
                years = max(0.0, float(_today_cst()[:4]) - float(min(starts)))
        except Exception:
            years = 0.0
        scale = style.get("total_fund_scale") or prof.get("fund_scale") or 0
        try:
            scale_yi = float(scale) / 1e8
        except Exception:
            scale_yi = 0.0
        def clip(v):
            return round(max(0.0, min(100.0, float(v))), 1)
        tenure_ret = m0.get("tenure_return_pct")
        tenure_days = m0.get("tenure_days") or 0
        dims = [
            {"k": "收益能力", "v": clip(50 + ret * 2.5)},
            {"k": "从业经验", "v": clip(years * 8)},
            {"k": "管理规模", "v": clip(math.log10(max(scale_yi, 1.0) + 1.0) * 28)},
            {"k": "任职回报", "v": clip(50 + float(tenure_ret or 0) * 1.2)},
            {"k": "任职年限", "v": clip(float(tenure_days) / 365.0 * 10)},
            {"k": "超越同类", "v": clip(50 + (ret - peer) * 3)},
        ]
        return {"ok": True, "name": m0.get("manager_name") or prof.get("manager_name") or "",
                "id": mid, "dims": dims,
                "note": "能力值按同花顺经理数据归一化（0-100），仅作参考"}
    except Exception as exc:
        return {"ok": False, "note": "经理数据没取到：%s" % str(exc)[:60]}
