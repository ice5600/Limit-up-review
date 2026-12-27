# -*- coding: utf-8 -*-
"""全球数据：经济指标、日韩港指数、全球产业板块（美股口径，24 小时盘前中后）。

全部走新浪行情（hf_ 期货 / gb_ 美股 / int_ 国际指数），一个请求批量拿。
"""
from __future__ import annotations

import json
import re
import threading
import time

import urllib.request
from concurrent.futures import ThreadPoolExecutor as _TP

UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122 Mobile Safari/537.36")
SINA = "https://hq.sinajs.cn/list="
REF = "https://finance.sina.com.cn/"

# 经济指标：8 项，期货用 hf_，美股 ETF 代理用 gb_
ECON = [
    ("布伦特原油", "hf_OIL", "美元/桶"),
    ("恐慌指数", "gb_vixy", "VIXY"),
    ("美元强弱", "gb_uup", "UUP"),
    ("美元长债", "gb_tlt", "TLT"),
    ("黄金", "hf_GC", "美元/盎司"),
    ("白银", "hf_SI", "美元/盎司"),
    ("铜", "hf_HG", "美元/磅"),
    ("天然气", "hf_NG", "美元"),
]

# 亚太指数：sina = 新浪 hq 接口；em = 东方财富全球指数（新浪没有 KOSPI/KOSDAQ/SENSEX/越南）
# 元组：(显示名, 代码, 来源, 是否新增液态玻璃)
# 全部走新浪 b_ 前缀：原来 KOSPI/KOSDAQ 走韩国 Naver（单次要 14 秒、经常超时），
# 孟买/越南走东财 push2（全系被阻断，永远是空值）。新浪 b_ 一次批量全能拿到。
ASIA = [
    ("日经225", "int_nikkei", "sina", False),
    ("恒生指数", "int_hangseng", "sina", False),
    ("KOSPI", "b_KOSPI", "sina", True),
    ("KOSDAQ", "b_KOSDAQ", "sina", True),
    ("孟买SENSEX", "b_SENSEX", "sina", True),
    ("越南胡志明", "b_VNINDEX", "sina", True),
]

# 东方财富全球指数：批量 ulist 一次取多个，失败自动换备用域名
EM_HOSTS = ("push2.eastmoney.com", "push2delay.eastmoney.com", "82.push2.eastmoney.com")
_GD_WARM = {"running": False}


def _disk_load():
    """读上一次存盘的快照，只在本次抓取全部失败时兜底。
    不写回 _CACHE —— 否则下一轮会把它当「内存旧数据」一直返回，页面永远停在旧值。
    """
    try:
        from . import snap as _snap
        d = _snap.load("globaldata")
        if isinstance(d, dict) and d.get("ok"):
            return d
    except Exception:
        pass
    return None


def _warm_async():
    """后台重新烘一轮，不阻塞调用方。"""
    with _LOCK:
        if _GD_WARM["running"]:
            return
        _GD_WARM["running"] = True

    def _work():
        try:
            snapshot(force=True)
        except Exception:
            pass
        finally:
            with _LOCK:
                _GD_WARM["running"] = False

    threading.Thread(target=_work, name="gd-warm", daemon=True).start()


_EM_TTL = 60.0
_EM_CACHE: dict[str, dict] = {}       # secid -> {price, pct, ts}（记住上一次好数据）

# 全球产业（美股口径）：板块 -> 代表标的（取平均值涨幅）
SECTORS = [
    ("AI算力", ["nvda", "amd", "avgo", "tsm", "arm", "mrvl", "smci", "anet",
                "vrt", "crdo", "alab", "dell", "hpe"]),
    ("CPO", ["cohr", "lite", "aaoi", "fn", "cien", "ipgp", "poet", "glw",
             "crdo", "alab", "avgo"]),
    ("半导体", ["tsm", "asml", "amat", "lrcx", "klac", "intc", "mu", "avgo", "qcom",
                "txn", "adi", "nxpi", "on", "mchp", "arm", "mrvl", "gfs", "umc",
                "stm", "ter", "entg"]),
    ("存储", ["mu", "wdc", "stx", "sndk", "ntap"]),
    ("数据中心", ["eqix", "dlr", "irm", "amt", "cci", "sbac", "vrt", "anet",
                  "smci", "dell", "hpe"]),
    ("云计算", ["msft", "amzn", "googl", "orcl", "crm", "now", "snow", "ddog",
                "net", "mdb", "adbe", "ibm"]),
    ("商业航天", ["rklb", "asts", "lunr", "rdw", "pl", "fly", "bksy"]),
    ("卫星", ["irdm", "vsat", "gsat", "asts"]),
    ("机器人", ["isrg", "ter", "rok", "sym", "path"]),
    ("自动驾驶", ["tsla", "mbly", "aur", "pony", "hsai"]),
    ("核电", ["ceg", "vst", "oklo", "smr", "bwxt", "ccj", "leu", "uec"]),
    ("电网", ["etn", "pwr", "gev", "vrt", "hubb", "emr", "nvt", "ame"]),
    ("军工", ["lmt", "rtx", "noc", "gd", "lhx", "ba", "hii", "ktos", "avav"]),
    ("新能源", ["fslr", "enph", "run", "nee", "plug", "be", "sedg", "arry",
                "flnc"]),
    ("光伏", ["fslr", "enph", "sedg", "arry", "run"]),
    ("锂电池", ["alb", "sqm", "qs"]),
    ("石油", ["xom", "cvx", "cop", "eog", "oxy", "slb", "hal", "fang", "dvn",
              "vlo", "mpc", "psx"]),
    ("天然气", ["lng", "eqt", "ar", "rrc", "exe", "trgp"]),
    ("铜/有色", ["fcx", "scco", "aa", "cenx", "teck", "rio", "bhp"]),
    ("黄金", ["nem", "b", "aem", "kgc", "au", "gfi", "hmy", "rgld", "fnv"]),
    ("银行金融", ["jpm", "bac", "gs", "ms", "c", "wfc", "schw", "blk", "axp",
                  "v", "ma", "pnc", "tfc", "usb"]),
    ("生物医药", ["lly", "unh", "amgn", "mrk", "pfe", "abbv", "jnj", "bmy", "gild",
                  "vrtx", "regn", "mrna", "biib", "azn"]),
    ("消费", ["wmt", "cost", "pg", "ko", "pep", "mcd", "dis", "nke", "sbux",
              "tgt", "hd", "low", "orly"]),
    ("稀土", ["mp", "uuuu", "usar", "tmc"]),
]

# 参与板块平均的最小市值（美元）。太小的微盘股（几千万美元）单日动辄 ±50%，
# 会把平均值拉偏；退市/停牌/无报价的旧代码也一并剔除。
_MIN_MCAP = 5e8


def _us_ok(body) -> bool:
    """这条美股报价是否可用：有价格、有市值、不是退市/停牌的旧代码。"""
    if not body or len(body) < 13:
        return False
    try:
        price = float(body[1])
        mcap = float(body[12] or 0)
    except Exception:
        return False
    return price > 0 and mcap >= _MIN_MCAP

# 同一批产业板块的 A 股口径：板块 -> A 股代表标的（新浪代码，取平均涨幅）
# 卡片的「大A / 美股」切换就是拿这两套代表股平均涨幅对照，不是切个股
A_SECTORS = [
    ("AI算力", ["sh601138", "sz000977", "sh603019"]),
    ("CPO", ["sz300308", "sz300502", "sz000988"]),
    ("半导体", ["sz002371", "sh603501", "sh688981"]),
    ("存储", ["sh603986", "sh688008", "sz000021"]),
    ("数据中心", ["sz300383", "sh603881", "sz300738"]),
    ("云计算", ["sh600588", "sz000938", "sh688111"]),
    ("商业航天", ["sh600879", "sz300762", "sh688568"]),
    ("卫星", ["sh601698", "sz002151", "sz300627"]),
    ("机器人", ["sz002747", "sz300124", "sz300607"]),
    ("自动驾驶", ["sz002920", "sh600699", "sh603596"]),
    ("核电", ["sh601985", "sz003816", "sz002366"]),
    ("电网", ["sh600406", "sz000400", "sh600312"]),
    ("军工", ["sh600760", "sz002179", "sh600893"]),
    ("新能源", ["sz300274", "sh601012", "sh600438"]),
    ("光伏", ["sh601012", "sz002459", "sz002129"]),
    ("锂电池", ["sz300750", "sz300014", "sz002460"]),
    ("石油", ["sh601857", "sh600028", "sh600938"]),
    ("天然气", ["sh600803", "sh600256", "sh601139"]),
    ("铜/有色", ["sh601899", "sh600362", "sh603993"]),
    ("黄金", ["sh600547", "sh600489", "sh601899"]),
    ("银行金融", ["sh600036", "sh601398", "sh600030"]),
    ("生物医药", ["sh600276", "sh603259", "sz300760"]),
    ("消费", ["sh600519", "sz000858", "sh600887"]),
    ("稀土", ["sh600111", "sz000831", "sh600392"]),
]

# 大A口径：直接用同花顺官方板块涨幅（板块行情窗口同一口径，d 域 realhead 199112）。
# 每个产业板块映射 1 个或多个现成板块（多个则取官方涨幅的平均）；
# 产业板块里有、同花顺没有同名板块的（如 数据中心/云计算/卫星/无人驾驶/核电/稀土）
# 用相近的概念板块代码（885xxx / 886xxx）。
A_BOARDS = {
    "AI算力": ["886050"],            # 算力租赁
    "CPO": ["886033"],               # 共封装光学
    "半导体": ["881121"],            # 半导体
    "存储": ["886042"],              # 存储芯片
    "数据中心": ["885887"],          # 数据中心
    "云计算": ["885362"],            # 云计算
    "商业航天": ["886078"],          # 商业航天
    "卫星": ["885574"],              # 卫星导航
    "机器人": ["886069"],            # 人形机器人
    "自动驾驶": ["885736"],          # 无人驾驶
    "核电": ["885571"],              # 核电
    "电网": ["881278"],              # 电网设备
    "军工": ["881166", "881276"],    # 军工装备 + 军工电子
    "新能源": ["881279", "881280", "881281"],   # 光伏设备 + 风电设备 + 电池
    "光伏": ["881279"],              # 光伏设备
    "锂电池": ["881281"],            # 电池
    "石油": ["881180", "881107"],    # 石油加工贸易 + 油气开采及服务
    "天然气": ["881146"],            # 燃气
    "铜/有色": ["881168"],           # 工业金属
    "黄金": ["881169"],              # 贵金属
    "银行金融": ["881155", "881157", "881156"],  # 银行 + 证券 + 保险
    "生物医药": ["881140", "881142", "881141", "881144"],  # 化学制药+生物制品+中药+医疗器械
    "消费": ["881134", "881133", "881273", "881158", "881131"],  # 食品+饮料+白酒+零售+白色家电
    "稀土": ["885343"],              # 稀土永磁
}

_A_TTL = 30.0                # A 股口径（同花顺官方板块）缓存 30 秒
_A_TS = 0.0
_A_CACHE: dict = {}

_TTL = 25.0
_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, dict]] = {}
LAST_ERROR = ""


def _fetch(codes: list[str], timeout: float = 8.0) -> str:
    """新浪批量行情：浏览器伪装 + 限流；一次最多 50 只，分批并行拿全。"""
    codes = list(dict.fromkeys(codes))
    if not codes:
        return ""

    def one(chunk: list[str]) -> str:
        url = SINA + ",".join(chunk)
        try:
            from . import netlimit as _nl
            return _nl.get_text(url, encoding="gbk", referer=REF, retries=1, timeout=timeout)
        except Exception:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": REF})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("gbk", "replace")

    chunks = [codes[i:i + 50] for i in range(0, len(codes), 50)]
    if len(chunks) == 1:
        return one(chunks[0])
    try:
        from . import parallel as _pl
        parts = _pl.run_all(one, chunks, workers=4, budget=12.0, timeout=timeout + 2)
        return "\n".join(p for p in parts if p)
    except Exception:
        return ""


def _parse(raw: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in raw.splitlines():
        m = re.search(r'hq_str_([^=]+)="(.*)"', line)
        if not m:
            continue
        key, body = m.group(1), m.group(2)
        if not body.strip():
            continue
        out[key] = body.split(",")
    return out


def _pct(a: str, b: str):
    try:
        cur, base = float(a), float(b)
    except Exception:
        return None, None
    if not base:
        return None, None
    return cur, round((cur - base) / base * 100, 2)


NAVER_URL = "https://polling.finance.naver.com/api/realtime/domestic/index/%s"
_NAVER_CACHE: dict[str, dict] = {}


def _naver_index(code: str) -> dict:
    """韩国 Naver 财经：KOSPI / KOSDAQ 实时点位与涨跌幅。失败用上次好数据兜底。"""
    try:
        req = urllib.request.Request(NAVER_URL % code, headers={
            "User-Agent": UA, "Referer": "https://finance.naver.com/"})
        raw = urllib.request.urlopen(req, timeout=8.0).read().decode("utf-8", "replace")
        datas = (json.loads(raw) or {}).get("datas") or []
        if datas:
            d = datas[0]
            price = _num(d.get("closePrice"))
            pct = _num(d.get("fluctuationsRatio"))
            if price is not None:
                _NAVER_CACHE[code] = {"price": price, "pct": pct, "ts": time.time()}
                return {"price": price, "pct": pct}
    except Exception:
        pass
    old = _NAVER_CACHE.get(code)
    if old and time.time() - old.get("ts", 0) < 1800:
        return {"price": old["price"], "pct": old.get("pct")}
    return {"price": None, "pct": None}


def _num(v):
    try:
        return round(float(str(v).replace(",", "").strip()), 2)
    except Exception:
        return None


def _em_indices(secids: list[str]) -> dict:
    """东方财富全球指数实时：批量取一次，失败换域名，再失败用上次好数据兜底。

    返回 {secid: {"price": float|None, "pct": float|None}}，永远不抛异常。
    """
    out: dict[str, dict] = {}
    if not secids:
        return out
    qs = "secids=%s&fields=f12,f13,f14,f2,f3,f4&fltt=2&invt=2" % ",".join(secids)
    for host in EM_HOSTS:
        try:
            url = "https://%s/api/qt/ulist.np/get?%s" % (host, qs)
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Referer": "https://quote.eastmoney.com/"})
            raw = urllib.request.urlopen(req, timeout=8.0).read().decode("utf-8", "replace")
            diff = (json.loads(raw).get("data") or {}).get("diff") or []
            for x in diff:
                if not isinstance(x, dict):
                    continue
                sid = "%s.%s" % (x.get("f13"), x.get("f12"))
                price = x.get("f2")
                pct = x.get("f3")
                out[sid] = {
                    "price": round(float(price), 2) if isinstance(price, (int, float)) else None,
                    "pct": round(float(pct), 2) if isinstance(pct, (int, float)) else None,
                }
            if out:
                break
        except Exception:
            continue
    # 记好数据 / 用旧数据兜底
    now = time.time()
    for sid in secids:
        got = out.get(sid)
        if got and got.get("price") is not None:
            _EM_CACHE[sid] = {"price": got["price"], "pct": got.get("pct"), "ts": now}
        else:
            old = _EM_CACHE.get(sid)
            if old and now - old.get("ts", 0) < 1800:      # 半小时内的旧值可以顶一下
                out[sid] = {"price": old["price"], "pct": old.get("pct")}
    return out


def _one(name: str, code: str, unit: str, rows: dict) -> dict:
    body = rows.get(code)
    item = {"name": name, "code": code, "unit": unit, "price": None, "pct": None}
    if not body:
        return item
    if code.startswith("hf_"):
        if len(body) > 8:
            price, pct = _pct(body[0], body[7])
            item.update(price=price, pct=pct)
        return item
    if code.startswith("b_"):
        # 新浪国际指数：名称,现价,涨跌额,涨跌幅,时间...
        if len(body) > 3:
            item.update(price=_num(body[1]), pct=_num(body[3]))
        return item
    if code.startswith("gb_"):
        if len(body) > 2:
            try:
                item["price"] = float(body[1])
                item["pct"] = round(float(body[2]), 2)
            except Exception:
                pass
        return item
    if code.startswith("int_"):
        if len(body) > 3:
            try:
                item["price"] = float(body[1])
                item["pct"] = round(float(body[3]), 2)
            except Exception:
                pass
        return item
    return item


# ---------------- 美股时段（盘前 / 盘中 / 盘后 / 暗盘） ----------------
def _eastern_now() -> "datetime":
    """现在的美东时间（自动处理 EST/EDT 夏令时）。"""
    from datetime import datetime, timedelta, timezone
    utc = datetime.now(timezone.utc)
    # 3 月第二个周日 02:00 到 11 月第一个周日 02:00 为 EDT(UTC-4)，其余 EST(UTC-5)
    y = utc.year
    mar1 = datetime(y, 3, 1, tzinfo=timezone.utc)
    mar_first_sun = mar1 + timedelta(days=(6 - mar1.weekday()) % 7)
    dst_start = mar_first_sun + timedelta(days=7, hours=7)      # 第二个周日 02:00 EST = 07:00 UTC
    nov1 = datetime(y, 11, 1, tzinfo=timezone.utc)
    nov_first_sun = nov1 + timedelta(days=(6 - nov1.weekday()) % 7)
    dst_end = nov_first_sun + timedelta(hours=6)                # 第一个周日 02:00 EDT = 06:00 UTC
    off = -4 if (dst_start <= utc < dst_end) else -5
    return utc.astimezone(timezone(timedelta(hours=off)))


def us_session() -> dict:
    """返回 {state, label, et, closed}。state: pre/open/after/night/closed。"""
    et = _eastern_now()
    hm = et.hour * 60 + et.minute
    weekend = et.weekday() >= 5
    if weekend:
        # 周末也有夜盘（Blue Ocean 20:00-04:00 ET、扩展时段），按暗盘处理，别直接判死
        state, label = "night", "暗盘"
    elif 240 <= hm < 570:
        state, label = "pre", "盘前"
    elif 570 <= hm < 960:
        state, label = "open", "盘中"
    elif 960 <= hm < 1200:
        state, label = "after", "盘后"
    else:
        state, label = "night", "暗盘"
    from datetime import timezone as _tz, timedelta as _td
    bj = et.astimezone(_tz(_td(hours=8)))
    return {"state": state, "label": label,
            "et": et.strftime("%m-%d %H:%M") + (" EDT" if et.utcoffset().total_seconds() == -4 * 3600 else " EST"),
            "bj": bj.strftime("%m-%d %H:%M"),
            "closed": weekend}


def _us_pct(body: list, state: str):
    """按当前时段取这一只美股的涨跌幅。

    新浪 gb_ 字段口径（实测校准）：[1]=上一收盘价 [2]=上一交易日涨跌幅%
    [21]=盘前/盘后最新价 [22]=盘前/盘后涨跌幅% [26]=前一日收盘。
    所以盘中用 [2]；盘前/盘后/暗盘用 [22]（之前误取 [23] 的涨跌额，
    出现过 -9.99% 这种假数）。
    """
    if not body or len(body) < 3:
        return None
    try:
        if state == "open":
            return float(body[2])
        if len(body) > 22:
            try:
                return float(body[22])
            except Exception:
                pass
        return float(body[2])
    except Exception:
        return None


# ---------------- 产业板块（美股）分时段：盘前 / 盘中 / 盘后 / 夜盘 ----------------
# 新浪 gb_ 只有两个涨跌幅字段：[2] 常规时段、[22] 盘外（盘前/盘后/夜盘共用）。
# 盘中值在任何时段都能从 [2] 拿到（收盘后是当日收盘涨幅）；盘外值只算"盘外真有成交"的股票
# （没成交的新浪给的是昨收价 + 0.00%，算进去会把平均拉回 0），并在盘前/盘后/夜盘时段
# 分别存一份快照，页面按当前时段显示，并把四时段全摆出来。
# 按"交易日"存盘：美东 04:00 换日，夜盘 20:00-04:00 算前一个交易日，只留当天。
_SESS_LOCK = threading.Lock()
_SESSIONS = {"day": "", "data": {}}


def _session_day() -> str:
    from datetime import timedelta as _td
    et = _eastern_now()
    if et.hour < 4:
        et = et - _td(days=1)
    return et.date().isoformat()


def _load_sessions(day: str) -> dict:
    global _SESSIONS
    if _SESSIONS.get("day") == day:
        return _SESSIONS["data"]
    raw = None
    try:
        from . import snap
        raw = snap.load("us_sector_sessions")
    except Exception:
        raw = None
    if isinstance(raw, dict) and raw.get("day") == day and isinstance(raw.get("data"), dict):
        _SESSIONS = {"day": day, "data": raw["data"]}
    else:
        _SESSIONS = {"day": day, "data": {}}
    return _SESSIONS["data"]


def _save_sessions(day: str, data: dict) -> None:
    try:
        from . import snap
        snap.save("us_sector_sessions", {"day": day, "data": data})
    except Exception:
        pass


def _sess_mark(data: dict, slot: str, name: str, val) -> None:
    if val is None:
        return
    with _SESS_LOCK:
        data.setdefault(slot, {})[name] = val


def _us_ext_pct(body) -> float | None:
    """盘外（盘前/盘后/夜盘）涨跌幅：没有盘外成交的不算（新浪给 0.00%，不拖平均）。"""
    if not _us_ok(body) or len(body) < 23:
        return None
    try:
        last = float(body[1])
        ext_price = float(body[21])
        pct = float(body[22])
    except Exception:
        return None
    if ext_price <= 0:
        return None
    if abs(ext_price - last) < 1e-4 and abs(pct) < 1e-9:
        return None
    return pct



def _a_sector_pcts(force: bool = False) -> dict:
    """A 股口径：直接取同花顺官方板块涨幅（和「板块行情」窗口同源），多个板块取平均。

    每个产业板块对应 A_BOARDS 里的 1~多个板块代码；全部拿不到才退回旧的代表股平均。
    """
    global _A_TS
    now = time.time()
    if not force and _A_CACHE and now - _A_TS < _A_TTL:
        return dict(_A_CACHE)
    codes: list[str] = []
    for _theme, cs in A_BOARDS.items():
        codes.extend(cs)
    codes = list(dict.fromkeys(codes))
    quotes: dict = {}
    if codes:
        try:
            from . import tdx as _tdx
            quotes = _tdx.board_quotes(codes) or {}
        except Exception:
            quotes = {}
    out: dict[str, float | None] = {}
    for theme, cs in A_BOARDS.items():
        vals = []
        for code in cs:
            got = quotes.get(code)
            if not got:
                continue
            try:
                pct = got[0] if isinstance(got, (tuple, list)) else got
                if pct is not None:
                    vals.append(float(pct))
            except Exception:
                continue
        out[theme] = round(sum(vals) / len(vals), 2) if vals else None
    if any(v is not None for v in out.values()):
        # 部分主题的官方板块涨幅拿不到（如 d 域被封时 885xxx/886xxx 概念代码没有兜底，
        # 只有 881xxx 行业能取到）：缺的那些用 A_SECTORS 代表股平均补齐，
        # 别在「大A」口径里留下 None 变成 --。
        missing = [k for k, v in out.items() if v is None]
        if missing:
            try:
                legacy = _a_sector_pcts_legacy(force=True)
            except Exception:
                legacy = {}
            for k in missing:
                v = legacy.get(k)
                if v is not None:
                    out[k] = v
        _A_CACHE.clear()
        _A_CACHE.update(out)
        _A_TS = now
        return out
    return _a_sector_pcts_legacy(force)


def _a_sector_pcts_legacy(force: bool = False) -> dict:
    """A 股口径兜底：每条产业板块取代表股平均涨幅（官方板块取不到时才用）。

    A_SECTORS 里的代码本来就是新浪格式（sh601138 / sz000977），
    所以直接走一次新浪批量报价（0.2 秒），不再逐只打同花顺 realhead（要 3.8 秒）。
    """
    global _A_TS
    now = time.time()
    if not force and _A_CACHE and now - _A_TS < _A_TTL:
        return dict(_A_CACHE)
    codes: list[str] = []
    for _n, syms in A_SECTORS:
        codes.extend(syms)
    if not codes:
        return {}
    try:
        rows = _parse(_fetch(list(dict.fromkeys(codes))))
    except Exception:
        rows = {}
    out: dict[str, float | None] = {}
    for name, syms in A_SECTORS:
        vals = []
        for s_ in syms:
            body = rows.get(s_)
            if not body or len(body) < 4:
                continue
            try:
                prev, cur = float(body[2]), float(body[3])
                if prev:
                    vals.append((cur - prev) / prev * 100)
            except Exception:
                continue
        out[name] = round(sum(vals) / len(vals), 2) if vals else None
    if any(v is not None for v in out.values()):
        _A_CACHE.clear()
        _A_CACHE.update(out)
        _A_TS = now
    return out


def snapshot(force: bool = False) -> dict:
    """经济指标 + 日韩港 + 全球产业板块。"""
    global LAST_ERROR
    now = time.time()
    with _LOCK:
        hit = _CACHE.get("snap")
        if hit and not force and now - hit[0] < _TTL:
            return hit[1]
    # 只有「内存里的旧数据」才可以先给旧的（最多旧 25 秒）；后台线程去刷新。
    # 磁盘上的可能是几小时前的，不能糊弄用户，宁可等这一轮 4 秒。
    if not force and hit and isinstance(hit[1], dict):
        _warm_async()
        out = dict(hit[1])
        out["stale"] = True
        return out

    codes = [c for _n, c, _u in ECON] + [c for _n, c, _src, _new in ASIA if _src == "sina"]
    for _name, syms in SECTORS:
        codes += ["gb_" + s for s in syms]
    em_ids = [c for _n, c, _src, _new in ASIA if _src == "em"]
    naver_ids = [c for _n, c, _src, _new in ASIA if _src == "naver"]

    # 四路并行：新浪批量(3s) / 东财全球指数 / 韩国 naver(可能超时) / A 股口径(3s)
    rows = {}
    em_rows = {}
    naver_rows = {}
    a_pcts = {}
    try:
        with _TP(max_workers=5) as ex:
            f_rows = ex.submit(_fetch, codes)
            f_em = ex.submit(_em_indices, em_ids) if em_ids else None
            f_nv = {c: ex.submit(_naver_index, c) for c in naver_ids}
            f_a = ex.submit(_a_sector_pcts)
            try:
                rows = _parse(f_rows.result(timeout=25))
            except Exception as exc:
                LAST_ERROR = "%s: %s" % (type(exc).__name__, str(exc)[:120])
                rows = {}
            if f_em is not None:
                try:
                    em_rows = f_em.result(timeout=10)
                except Exception:
                    em_rows = {}
            for c, f in f_nv.items():
                try:
                    naver_rows[c] = f.result(timeout=25)
                except Exception:
                    naver_rows[c] = {}
            try:
                a_pcts = f_a.result(timeout=30) or {}
            except Exception:
                a_pcts = {}
    except Exception:
        pass

    econ = [_one(n, c, u, rows) for n, c, u in ECON]

    # 亚太：sina 用原解析，em 用东方财富批量接口
    asia = []
    for _n, _c, _src, _new in ASIA:
        if _src == "em":
            d = em_rows.get(_c) or {}
            asia.append({"name": _n, "code": _c, "unit": "", "src": "em", "fresh": bool(_new),
                         "price": d.get("price"), "pct": d.get("pct")})
        elif _src == "naver":
            d = naver_rows.get(_c) or {}
            asia.append({"name": _n, "code": _c, "unit": "", "src": "naver", "fresh": bool(_new),
                         "price": d.get("price"), "pct": d.get("pct")})
        else:
            it = _one(_n, _c, "", rows)
            it["src"] = "sina"
            it["fresh"] = bool(_new)
            asia.append(it)

    sess = us_session()
    sectors = []
    day = _session_day()
    sess_data = _load_sessions(day)
    state = sess["state"]
    for name, syms in SECTORS:
        pcts = []          # 盘中（常规时段）涨跌幅 [2]
        exts = []          # 盘外涨跌幅 [22]，只算真有盘外成交的
        for s in syms:
            body = rows.get("gb_" + s)
            if not _us_ok(body):
                continue
            v = _us_pct(body, "open")      # [2]
            if v is not None:
                pcts.append(v)
            ev = _us_ext_pct(body)
            if ev is not None:
                exts.append(ev)
        qtime = ""
        for s_ in syms:
            b_ = rows.get("gb_" + s_)
            if b_ and len(b_) > 25 and str(b_[25] or "").strip():
                qtime = str(b_[25]).strip()
                break
        us_open = round(sum(pcts) / len(pcts), 2) if pcts else None
        us_ext = round(sum(exts) / len(exts), 2) if exts else None
        # 盘前时段 [2] 还是上一交易日的，不能覆盖今天的盘中值
        if state != "pre" and us_open is not None:
            _sess_mark(sess_data, "open", name, us_open)
        if state in ("pre", "after", "night") and us_ext is not None:
            _sess_mark(sess_data, state, name, us_ext)
        us = us_open if state == "open" else us_ext
        if us is None:
            us = us_open if us_open is not None else us_ext
        sectors.append({
            "name": name, "pct": us, "n": len(pcts), "qtime": qtime,
            "sessions": {
                "pre": (sess_data.get("pre") or {}).get(name),
                "open": (sess_data.get("open") or {}).get(name),
                "after": (sess_data.get("after") or {}).get(name),
                "night": (sess_data.get("night") or {}).get(name),
            },
        })
    if any(sess_data.get(k) for k in ("pre", "open", "after", "night")):
        _save_sessions(day, sess_data)

    # A 股口径：同一批产业板块的 A 股代表股平均涨幅（给「大A / 美股」切换用）
    for item in sectors:
        item["a"] = a_pcts.get(item["name"])

    data = {
        "ok": bool(econ or sectors or any(x.get("price") is not None for x in asia)),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "econ": econ,
        "asia": asia,
        "sectors": sectors,
        "session": sess,
        "error": LAST_ERROR,
    }
    if len([x for x in econ if x["pct"] is not None]) >= 3 or sectors:
        with _LOCK:
            _CACHE["snap"] = (now, data)
        try:
            from . import snap as _snap
            _snap.save("globaldata", data)
        except Exception:
            pass
    else:
        # 全部源都失败：拿上次存盘的一版兜底，别让页面空白
        old = _disk_load()
        if isinstance(old, dict):
            out = dict(old)
            out["stale"] = True
            out["error"] = LAST_ERROR or "本次取数失败，显示上一份"
            return out
    return data
