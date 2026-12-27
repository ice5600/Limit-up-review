"""板块行情：A股指数/行业板块、美股板块（盘前/盘中/盘后）、北交所涨停。

数据源（均为免费公开接口，不需要 token）：
- A股指数：新浪 s_sh000001 等
- A股行业板块：新浪 newSinaHy
- 美股板块/成分股：新浪 gb_ 行情（含盘外时段字段）
- 北交所涨停：复用涨停池并按代码前缀筛

美股盘前 / 盘后是"时点快照"：数据源同一时刻只给一个盘外价，所以服务在盘前时段跑过
就把盘前价存库、在盘后时段跑过就存盘后价，两边都存到就两列都能显示（store.ext_snapshots）。
"""
from __future__ import annotations

import gzip
import json
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from . import global_market as gm
from . import store
from . import ths

CST = timezone(timedelta(hours=8))
try:  # 夏令时由 zoneinfo 处理；取不到就退回固定 -5
    from zoneinfo import ZoneInfo

    ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    ET = timezone(timedelta(hours=-5))

TTL = 45.0
_CACHE: dict[str, tuple[float, object]] = {}

# 板块 -> (显示名, 代表 ETF, 成分股)。ETF 用来代表"板块整体"，成分股给展开看。
US_SECTORS: list[tuple[str, str, str, list[str]]] = [
    ("tech", "科技巨头", "xlk", ["aapl", "msft", "nvda", "orcl", "crm"]),
    ("chip", "半导体·AI", "smh", ["nvda", "amd", "avgo", "mu", "intc"]),
    ("software", "软件云计算", "igv", ["msft", "orcl", "crm", "now", "adbe"]),
    ("china", "中概互联", "kweb", ["baba", "pdd", "jd", "bidu", "ntes"]),
    ("health", "医药医疗", "xlv", ["lly", "unh", "jnj", "mrk", "pfe"]),
    ("finance", "金融银行", "xlf", ["jpm", "bac", "gs", "ms", "wfc"]),
    ("energy", "能源资源", "xle", ["xom", "cvx", "cop", "slb", "oxy"]),
    ("consumer", "可选消费", "xly", ["amzn", "tsla", "hd", "mcd", "nke"]),
    ("industry", "工业军工", "ita", ["ba", "cat", "ge", "lmt", "rtx"]),
    ("gold", "黄金贵金属", "gdx", ["nem", "b", "aem", "kgc", "fnv"]),
]


def _cached(key: str, fn, ttl: float = 0.0):
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < (ttl or TTL):
        return hit[1]
    try:
        value = fn()
    except Exception:
        value = hit[1] if hit else None
    # 空列表不进缓存：一次限流就把低估值窗口冻住整个 TTL，窗口会一直不出现
    if value:
        _CACHE[key] = (now, value)
    elif hit:
        return hit[1]
    return value


def _et_now() -> datetime:
    return datetime.now(ET)


def us_session() -> dict:
    """美股时段：pre 盘前 / regular 盘中 / post 盘后 / closed 休市。"""
    now = _et_now()
    hm = now.hour * 60 + now.minute
    if now.weekday() >= 5:
        state, label = "closed", "美股休市"
    elif 240 <= hm < 570:
        state, label = "pre", "美股盘前"
    elif 570 <= hm < 960:
        state, label = "regular", "美股盘中"
    elif 960 <= hm < 1200:
        state, label = "post", "美股盘后"
    else:
        state, label = "closed", "美股休市"
    return {"state": state, "label": label, "et": now.strftime("%m-%d %H:%M"),
            "bj": datetime.now(CST).strftime("%m-%d %H:%M"), "weekday": now.weekday()}


def _ext_field(f: list[str]) -> tuple[float, float] | None:
    """新浪 gb_ 的盘外字段：21 盘外价、22 盘外涨跌幅。"""
    if len(f) > 22:
        price, pct = gm._num(f[21]), gm._num(f[22])
        if price > 0:
            return price, pct
    return None


def _line_quote(sym: str, f: list[str], session: dict) -> dict:
    quote = {
        "symbol": sym.upper(),
        "name": f[0] if f else "",
        "price": gm._num(f[1]) if len(f) > 1 else 0.0,
        "pct": gm._num(f[2]) if len(f) > 2 else 0.0,
    }
    ext = _ext_field(f)
    today = datetime.now(CST).strftime("%Y-%m-%d")
    state = session.get("state")
    if ext:
        # 当前处于盘前/盘后，就把这个价存成快照，另一时段也能看到
        target = {"pre": "pre", "post": "post"}.get(state)
        if target:
            try:
                store.save_ext_snapshot(sym.upper(), target, today, ext[0], ext[1],
                                        datetime.now(CST).strftime("%Y-%m-%d %H:%M"))
            except Exception:
                pass
    return quote


def _attach_ext(quotes: list[dict], session: dict) -> None:
    """把实时盘外价 + 历史快照合成 pre/post 两列（就地修改）。"""
    state = session.get("state")
    syms = [q["symbol"] for q in quotes]
    try:
        snaps = store.get_ext_snapshots(syms)
    except Exception:
        snaps = {}
    for q in quotes:
        snap = snaps.get(q["symbol"], {}) or {}
        q["pre"] = snap.get("pre")
        q["post"] = snap.get("post")
        live = q.pop("_live_ext", None)
        if not live:
            continue
        slot = {"pre": "pre", "post": "post"}.get(state)
        if slot:
            q[slot] = live
        # 时段不明（休市）时，按时间猜：北京 16:00-21:30 是盘前，5:00-9:00 是盘后
        elif not q.get("pre") and not q.get("post"):
            hour = datetime.now(CST).hour
            q["pre" if 16 <= hour < 22 else "post"] = live


def us_market() -> dict:
    def run():
        session = us_session()
        symbols = [etf for _, _, etf, _ in US_SECTORS]
        for _, _, _, group in US_SECTORS:
            symbols += group
        keys = ["gb_" + s for s in dict.fromkeys(symbols)]
        rows = gm._sina_lines("https://hq.sinajs.cn/list=" + ",".join(keys))

        quotes: dict[str, dict] = {}
        for sym in dict.fromkeys(symbols):
            f = rows.get("gb_" + sym) or []
            if len(f) < 3:
                continue
            q = _line_quote(sym, f, session)
            ext = _ext_field(f)
            if ext:
                q["_live_ext"] = {"price": round(ext[0], 2), "pct": round(ext[1], 2),
                                 "ts": datetime.now(CST).strftime("%Y-%m-%d %H:%M")}
            quotes[sym.upper()] = q

        _attach_ext(list(quotes.values()), session)

        sectors = []
        for key, name, etf, group in US_SECTORS:
            base = quotes.get(etf.upper()) or {}
            if not base:
                continue
            stocks = [dict(quotes[s.upper()]) for s in group if s.upper() in quotes]
            for st in stocks:
                st.pop("_live_ext", None)
            stocks.sort(key=lambda x: -x["pct"])
            sectors.append({
                "key": key,
                "name": name,
                "etf": etf.upper(),
                "price": base.get("price", 0.0),
                "pct": base.get("pct", 0.0),
                "pre": base.get("pre"),
                "post": base.get("post"),
                "stocks": stocks,
            })
        sectors.sort(key=lambda x: -x["pct"])
        return {
            "session": session["state"],
            "session_label": session["label"],
            "et_time": session["et"],
            "bj_time": session.get("bj", ""),
            "note": "盘前/盘后为服务端在对应时段抓到的快照，只在服务运行过该时段后才有值",
            "sectors": sectors,
        }

    return _cached("us_market", run) or {
        "session": us_session()["state"], "session_label": us_session()["label"],
        "et_time": "", "note": "美股行情暂不可用", "sectors": [],
    }


def a_index() -> list[dict]:
    """上证 / 深证 / 创业板 / 科创50 / 北证50。"""
    def run():
        rows = gm._sina_lines("https://hq.sinajs.cn/list=" + ",".join(k for k, _ in gm.A_INDEX))
        out = []
        for key, label in gm.A_INDEX:
            f = rows.get(key) or []
            if len(f) >= 4:
                out.append({
                    "code": f[0].split("_")[-1] if "_" in f[0] else "",
                    "name": label,
                    "price": gm._num(f[1]),
                    "pct": gm._num(f[3]),
                })
        if not out:  # 兜底：腾讯
            keys = "sh000001,sz399001,sz399006,sh000688,bj899050"
            try:
                text = gm._fetch("https://qt.gtimg.cn/q=" + keys, ref="https://gu.qq.com/")
                labels = ["上证指数", "深证成指", "创业板指", "科创50", "北证50"]
                for line, label in zip(text.strip().splitlines(), labels):
                    f = line.split('="')[-1].rstrip('";').split("~")
                    if len(f) > 4:
                        out.append({"code": f[2], "name": label,
                                    "price": gm._num(f[3]), "pct": gm._num(f[32])})
            except Exception:
                pass
        return out

    return _cached("a_index", run) or []


def a_sectors(limit: int = 60) -> list[dict]:
    """新浪行业板块全量，按涨跌幅降序。"""
    def run():
        text = gm._fetch("http://money.finance.sina.com.cn/q/view/newSinaHy.php")
        body = text[text.index("{"): text.rindex("}") + 1]
        table = json.loads(body)
        rows = []
        for value in table.values():
            f = str(value).split(",")
            if len(f) < 6:
                continue
            try:
                count = int(f[2] or 0)
            except Exception:
                count = 0
            rows.append({
                "name": f[1],
                "count": count,
                "pct": round(gm._num(f[5]), 2),
                "leader": f[12] if len(f) > 12 else "",
                "leader_pct": round(gm._num(f[9]), 2) if len(f) > 9 else 0.0,
            })
        rows.sort(key=lambda x: -x["pct"])
        return rows[:limit]

    return _cached("a_sectors", run) or []


# ---------------------------------------------------------------- 概念板块（通达信口径）
# 通达信概念板块在东财是 BK 代码体系（fs=m:90+t:3），带每块涨幅前 3 只个股。
# 面板定版口径：
#   1) 30 个板块，全部是真概念——东财混进来的「昨日涨停 / 昨日首板 / 最近多板 /
#      百元股 / 东方财富热股」这类风格榜单必须剔除；
#   2) 每块 3 只领涨，且只显示沪深 A 股（沪 60/68、深 00/30），北交所 43/83/87/920 不显示；
#   3) 9:15 竞价到 15:05 闭市自动刷新（20 秒），其余时段 180 秒。
EM_LIST = ("https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=200&po=1&np=1"
           "&fltt=2&invt=2&fid=f3&fs=m:90+t:3&fields=f3,f12,f14,f104,f105")
EM_MEMBER = ("https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=60&po=1&np=1"
             "&fltt=2&invt=2&fid=f3&fs=b:%s&fields=f2,f3,f12,f14")
_EM_REF = "https://quote.eastmoney.com/"
_BK_CACHE: dict[str, tuple[float, list]] = {}
SAVE_LIMIT = 30          # 固定 30 个板块
TOP_N = 3                # 每块取前 3 只领涨
BK_TTL_OPEN = 8.0        # 竞价至闭市：前端 15 秒一轮，缓存要更短才看得到跳动
BK_TTL_CLOSED = 180.0

# 只要主板：沪市 600/601/603/605 + 深市 000/001/002/003
# 科创 688/689、创业 300/301、北交所 43/83/87/920 一律不要；ST / 退市也不要
_HS_PREFIX = ("60", "00")
_BAD_NAME_WORDS = ("ST", "退")

# 东财「风格 / 榜单」板块关键词，命中即不算概念板块
_STYLE_WORDS = ("昨日", "今日", "最近", "本月", "首板", "连板", "涨停", "炸板", "跌停",
                "热股", "人气", "百元股", "低价股", "高价股", "次新", "题材股",
                "破净", "融资融券", "转债", "举牌", "股权转让", "业绩", "预盈",
                "预亏", "扭亏", "高送转", "填权", "壳资源", "风险警示", "AH股", "B股",
                "解禁", "增持", "减持", "回购", "股权激励", "质押", "重仓",
                "北向", "沪股通", "深股通")


def is_main_board(code: str, name: str = "") -> bool:
    """主板 A 股且非 ST：代码 60x/000/001/002/003，名称不含 ST/退。

    科创 688/689（20%）、创业 300/301（20%）、北交所 43/83/87/920 与 ST 全部排除。
    """
    code = str(code or "").strip()
    if len(code) != 6 or not code.isdigit() or not code.startswith(_HS_PREFIX):
        return False
    nm = str(name or "").upper()
    return not any(w in nm for w in _BAD_NAME_WORDS)




def is_style_board(name: str) -> bool:
    """东财风格榜单（昨日涨停、最近多板、百元股…）不是概念板块。"""
    name = str(name or "")
    return any(w in name for w in _STYLE_WORDS)


def in_session(now: datetime | None = None) -> bool:
    """A 股 9:15 竞价 → 15:05 闭市，工作日连续覆盖午休。"""
    now = now or ths._bj_now()
    if now.weekday() >= 5:
        return False
    hm = now.hour * 60 + now.minute
    return 555 <= hm <= 905






def clean_stocks(stocks) -> list[dict]:
    """把一份成分股洗成「沪深主板 + 涨幅从高到低前 3」。

    创业板 300/301、科创板 688/689、ST/退 全部剔除；涨幅不设门槛（负涨幅也保留），
    按涨幅从高到低排序取前 3。缓存（内存/磁盘）和回退路径都走这里 —— 以前这里还是
    is_hs_stock 口径（60/68/00/30 都放行），所以旧缓存里的创业板/科创板股票会重新冒出来。
    """
    out = []
    for x in (stocks or []):
        if not isinstance(x, dict):
            continue
        code = str(x.get("code") or "")
        if not is_main_board(code, x.get("name")):
            continue
        pct = x.get("pct")
        if not isinstance(pct, (int, float)):
            continue
        out.append(x)
    out.sort(key=lambda r: -(r.get("pct") if isinstance(r.get("pct"), (int, float)) else -999))
    return out[:TOP_N]


def clean_boards(rows) -> list[dict]:
    """清洗一份板块数据：剔除风格榜单、成分股只留沪深前 3。"""
    out = []
    for r in (rows or []):
        if not isinstance(r, dict) or not r.get("name"):
            continue
        if is_style_board(r.get("name")):
            continue
        r = dict(r)
        r["stocks"] = clean_stocks(r.get("stocks"))
        out.append(r)
    return out


def _bk_ttl() -> float:
    return BK_TTL_OPEN if in_session() else BK_TTL_CLOSED


def _bk_disk_path():
    try:
        from . import config
        return config.DATA_DIR / "markets_bk.json"
    except Exception:
        return None


def _bk_disk_read() -> list[dict]:
    path = _bk_disk_path()
    if not path:
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        rows = raw.get("rows") or []
        ts = float(raw.get("ts") or 0)
        if rows and time.time() - ts < 86400:
            return clean_boards(rows)
    except Exception:
        pass
    return []


def _bk_disk_write(rows: list[dict]) -> None:
    path = _bk_disk_path()
    if not path:
        return
    try:
        path.write_text(json.dumps({"ts": time.time(), "rows": rows}, ensure_ascii=False),
                        encoding="utf-8")
    except Exception:
        pass


# -- 东财限流时的备用源：新浪板块分类（一样给涨幅 + 前 3 只沪深领涨股） ----------
SINA_CLASS = "http://money.finance.sina.com.cn/q/view/newFLJK.php?param=class"
SINA_NODE = ("http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             "Market_Center.getHQNodeData?page=1&num=40&sort=changepercent&asc=0&node=%s&symbol=")
_SINA_REF = "https://finance.sina.com.cn/"
_BK_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/122.0 Mobile Safari/537.36")












# ---------------------------------------------------------------- 低估值板块
# 全部走同花顺行业板块（881xxx）：直接拿板块的市盈率(TTM) 排序，
# 代码本身就是同花顺板块指数，点进去就能看同花顺 K 线，不用再做名字对齐。
LOWVAL_TTL = 12.0         # 低估值窗口也实时刷新（PE 有自己的 30 分钟缓存）
LOWVAL_MAX_PE = 25.0
LOWVAL_POOL = 90          # 行业板块总数（同花顺约 90 个）
LOWVAL_WORKERS = 6        # 12 个板块要各拉一次成分股，并发别太猛
_THS_HEAD = "https://d.10jqka.com.cn/v6/realhead/48_%s/last.js"




# ── 低估值板块：整条链路改走「东财成员 + 新浪批量行情」 ──
# 同花顺板块详情页有反爬，直连和代理都 403，取不到成分股；
# 东财 datacenter 的行业成员接口可达，新浪批量行情一次给 60 只的涨幅与市盈率，
# 两条加起来既能排序又能算出板块 PE。
EM_BOARD_MEMBER = "https://datacenter-web.eastmoney.com/api/data/v1/get"
SINA_NODE = ("http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             "Market_Center.getHQNodeData?page=%d&num=%d&sort=changepercent&asc=0"
             "&node=%s&symbol=&_s_r_a=page")
SINA_BATCH = "https://hq.sinajs.cn/list="
EM_MEMBER_TTL = 3600.0
SINA_NODE_TTL = 600.0
_MEMBER_CACHE: dict[str, tuple[float, list]] = {}
_HS_PREFIX_A = ("60", "00")          # 只要沪深主板

# 新浪行业节点 -> 中文名（只用于核对，不参与匹配）
SINA_NODES = {
    "new_blhy": "玻璃行业", "new_gcjs": "工程建筑", "new_dzxx": "电子信息",
    "new_jrhy": "金融行业", "new_fdc": "房地产", "new_ysjs": "有色金属",
    "new_mt": "煤炭行业", "new_syhy": "石油行业", "new_hg": "化工行业",
    "new_gt": "钢铁行业", "new_jd": "家电行业", "new_spj": "食品行业",
    "new_yl": "医药行业", "new_ly": "旅游酒店", "new_ny": "农林牧渔",
    "new_qc": "汽车制造", "new_jq": "机械行业", "new_zh": "纺织服装",
    "new_jz": "建筑建材", "new_cm": "传媒娱乐", "new_dl": "电力行业",
    "new_wr": "文化传媒", "new_zz": "综合行业", "new_jt": "交通运输",
    "new_sy": "商业百货", "new_cj": "船舶制造", "new_hk": "航空航行业",
}


def _sina_list(node: str, num: int = 200) -> list[dict]:
    """新浪行业节点成分股：一次拿全（含 changepercent 涨跌幅、per 市盈率）。"""
    out: list[dict] = []
    for page in (1, 2, 3):
        try:
            req = urllib.request.Request(
                SINA_NODE % (page, min(num, 100), node),
                headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 7) "
                                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                                       "Chrome/122 Mobile Safari/537.36",
                         "Referer": "https://finance.sina.com.cn/"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read().decode("gbk", "replace")
            rows = json.loads(raw) if raw.strip().startswith("[") else []
        except Exception:
            break
        if not rows:
            break
        for r in rows:
            c = str(r.get("code") or "")
            if len(c) != 6 or not c.startswith(_HS_PREFIX_A):
                continue
            nm = str(r.get("name") or "")
            if "ST" in nm or "退" in nm:
                continue
            try:
                pct = float(r.get("changepercent"))
            except Exception:
                continue
            try:
                per = float(r.get("per"))
            except Exception:
                per = None
            out.append({"code": c, "name": nm, "pct": round(pct, 2), "per": per})
        if len(rows) < min(num, 100):
            break
    return out




BOARD_ALIAS = {
    "IT服务": "IT服务Ⅲ",
    "中药": "中药Ⅱ",
    "保险": "保险Ⅲ",
    "公路铁路运输": "铁路运输",
    "其他电子": "其他电子Ⅲ",
    "其他电源设备": "其他电源设备Ⅱ",
    "其他社会服务": "社会服务",
    "军工电子": "军工电子Ⅱ",
    "军工装备": "航空装备Ⅱ",
    "塑料制品": "塑料",
    "文化传媒": "传媒",
    "旅游及酒店": "酒店",
    "机场航运": "机场",
    "橡胶制品": "橡胶",
    "汽车整车": "汽车",
    "汽车服务及其他": "汽车",
    "油气开采及服务": "油气开采Ⅲ",
    "港口航运": "港口",
    "游戏": "游戏Ⅲ",
    "煤炭开采加工": "煤炭",
    "燃气": "燃气Ⅲ",
    "环保设备": "环保设备Ⅱ",
    "电子化学品": "电子化学品Ⅲ",
    "电机": "电机Ⅱ",
    "白酒": "白酒Ⅲ",
    "石油加工贸易": "贸易Ⅲ",
    "种植业与林业": "林业Ⅱ",
    "证券": "证券Ⅱ",
    "贸易": "贸易Ⅲ",
    "轨交设备": "轨交设备Ⅱ",
    "零售": "一般零售",
    "非金属材料": "非金属材料Ⅲ",
    "食品加工制造": "食品加工",
    "饮料制造": "饮料乳品",
}








_QUOTE_CACHE: dict[str, tuple[float, dict]] = {}
_QUOTE_TTL = 1800.0          # 板块 PE 变化慢，30 分钟一次足够








def lowval_boards(limit: int = 12, force: bool = False, skip_members: bool = False) -> list[dict]:
    """低估值板块：行业板块按市盈率(TTM) 从低到高取前 12。

    PE 和涨幅来自同一次板块报价请求（一次同时返回 199112 涨幅和 1378761 市盈率），
    不再单独打 190 个 PE 请求；成分股批量取一次。整轮 2~4 秒。
    """
    def run():
        try:
            from . import tdx_api
            rows = tdx_api.industry_boards()
        except Exception:
            rows = []
        if not rows:
            return []
        cands = []
        for it in rows:
            pe = it.get("pe")
            if pe is None or pe <= 0 or pe > LOWVAL_MAX_PE:
                continue
            row = dict(it)
            row["pe"] = round(float(pe), 2)
            row["ths"] = row.get("code") or ""
            if row.get("pct") is not None:
                row["pct"] = round(float(row["pct"]), 2)
            cands.append(row)
        cands.sort(key=lambda r: r["pe"])
        out = cands[:limit]
        # 低估值只有 12 个板块，成分页在取 PE 时已经抓过，补领涨股只多一次新浪批量行情，
        # 这里不看 skip_members 都照常填 —— 否则后台「快速版」(skip_members=True) 会把
        # 空领涨股的结果缓存 12 秒，完整版跟着命中，页面就一直显示「领涨股数据暂缓」。
        try:
            from . import tdx as _tdx
            got = _tdx.boards_top_up([str(it.get("code") or "") for it in out], 3)
            for it in out:
                it["stocks"] = (got.get(str(it.get("code") or "")) or ("", []))[1]
        except Exception:
            for it in out:
                it["stocks"] = it.get("stocks") or []
        return out

    return _cached("lowval", run, ttl=LOWVAL_TTL) or []


# 概念板块暂时屏蔽的板块（按名字包含匹配）；删掉条目即可恢复显示
HIDDEN_CONCEPTS = ("IP经济", "谷子经济")


def _hidden_board(name: str) -> bool:
    n = str(name or "")
    return any(k in n for k in HIDDEN_CONCEPTS)


def concept_boards(limit: int = SAVE_LIMIT, force: bool = False, skip_members: bool = False) -> list[dict]:
    """通达信概念板块（block_gn.dat）：板块涨跌幅 + 沪深涨幅前 3 只。

    板块划分和成分股完全来自通达信服务器（269 个板块），板块涨幅取成分等权平均，
    个股报价走批量行情（6 路并发 + 12 秒缓存）。整轮 2 秒内，盘中可以实时刷新。
    """
    limit = SAVE_LIMIT if not limit or limit > SAVE_LIMIT else limit
    hit = _BK_CACHE.get("bk")
    now = time.time()
    if hit and not force and now - hit[0] < _bk_ttl():
        _cached_rows = clean_boards(hit[1])
        _cached_rows = [b for b in _cached_rows if not _hidden_board(b.get("name"))][:limit]
        if _cached_rows and all(b.get("stocks") for b in _cached_rows):
            return _cached_rows

    rows = []
    try:
        from . import tdx_api
        rows = tdx_api.all_boards(limit, top=TOP_N, force=force,
                                      skip_names=HIDDEN_CONCEPTS,
                                      skip_members=skip_members) or []
    except Exception:
        rows = []

    out = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("name"):
            continue
        if _hidden_board(r.get("name")):
            continue
        out.append({
            "code": str(r.get("code") or ""),
            "name": str(r.get("name") or ""),
            "pct": r.get("pct"),
            "count": r.get("count") or 0,
            "up": 0, "down": 0,
            "stocks": clean_stocks(r.get("stocks")),
            "src": "tdx",
        })

    out.sort(key=lambda x: -(x["pct"] if isinstance(x.get("pct"), (int, float)) else -999))
    out = out[:limit]
    if out:
        _BK_CACHE["bk"] = (now, out)
        try:
            _bk_disk_write(out)
        except Exception:
            pass
        return out
    cached = _bk_disk_read()
    if len(cached) >= 6:
        _BK_CACHE["bk"] = (now, cached)
        return cached[:limit]
    return clean_boards(hit[1])[:limit] if hit else []


def kick_open() -> None:
    """开盘时刻（9:15 / 9:25 / 9:30）调用：清掉板块行情的内存缓存，
    让概念板块 + 低估值板块立刻按最新盘口重抓（不等 40 秒轮询 / 12 秒 TTL）。"""
    _CACHE.pop("lowval", None)
    _BK_CACHE.pop("bk", None)
    try:
        from . import tdx
        tdx._FB_CACHE["ts"] = 0.0
        tdx._SINA_CACHE.clear()
    except Exception:
        pass
    try:
        from . import tdx_api
        tdx_api._BOARD.clear()
        tdx_api._PCTS["rows"] = {}
        tdx_api._PCTS["ts"] = 0.0
    except Exception:
        pass


def build_markets(date: str = "", force: bool = False, skip_members: bool = False) -> dict:
    """force=True：用户点「刷新行情」时用，绕过所有内存缓存真去重抓一遍。"""
    if force:
        # 只清「快」的缓存；lowval 要跑 190 个板块 PE + 成分，清掉会拖到 38 秒，
        # 而 PE 本身 30 分钟才变，让它按自己的 TTL 走。
        for key in ("a_index", "us_market", "a_sectors"):
            _CACHE.pop(key, None)
        _BK_CACHE.pop("bk", None)
    # 串行：概念板块和低估值板块都要吃同花顺的限流额度，并发跑会互相饿死
    # （实测并发后低估值从 12 个掉到 0 个）。四块里只有指数和美股很轻，放前面先拿。
    return {
        "ok": True,
        "updated_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
        "date": date,
        "sources": {"concept": "同花顺概念板块", "us": "美股 ETF · 新浪 24 小时"},
        "a": {
            "indices": a_index(),
            "concepts": concept_boards(30, force=force, skip_members=skip_members),
            "lowval": lowval_boards(12, force=False, skip_members=skip_members),
        },
        "us": us_market(),
    }
