"""华尔街资讯：RSS 抓取 + 利好/利空归类。走 proxypool（直连失败自动用代理池）。

数据来源全部免费公开 RSS：
  - 华尔街日报 markets        feeds.a.dj.com/rss/RSSMarketsMain.xml
  - 道琼斯 MarketWatch       feeds.content.dowjones.io/public/rss/mw_topstories
  - MarketWatch topstories   www.marketwatch.com/rss/topstories
  - CNBC markets             www.cnbc.com/id/100003114/device/rss/rss.html
  - Yahoo Finance            finance.yahoo.com/news/rssindex
  - Investing.com markets    www.investing.com/rss/news_25.rss
  - Benzinga / FinancialJuice / Seeking Alpha  免费 RSS
  - 彭博 / 美联社             无公开 RSS，用 Google News site: 检索兜底
  - Google News 兜底检索       news.google.com/rss/search?q=...

归类规则（利好 bullish / 利空 bearish / 中性 neutral）用关键词打分：先看方向词，再看强度词，
命中即给 polarity + score；同一标题里多空都有时取绝对值大的那条，并标 conflict。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from . import proxypool

FEEDS = [
    ("华尔街日报", "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    ("MarketWatch", "https://www.marketwatch.com/rss/topstories"),
    ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("Yahoo财经", "https://finance.yahoo.com/news/rssindex"),
    ("金融时报", "https://www.ft.com/rss/home"),
    ("金融时报", "https://www.ft.com/markets?format=rss"),
    ("金融时报", "https://www.ft.com/companies?format=rss"),
    ("路透", "https://www.reuters.com/arc/outboundfeeds/rss/?outputType=xml"),
    ("路透", "https://www.reuters.com/arc/outboundfeeds/rss/category/markets/?outputType=xml"),
    ("路透", "https://www.reuters.com/arc/outboundfeeds/rss/category/business/?outputType=xml"),
    ("路透", "https://news.google.com/rss/search?q=site:reuters.com+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("Investing", "https://www.investing.com/rss/news_25.rss"),
    ("Benzinga", "https://www.benzinga.com/feed"),
    ("FinancialJuice", "https://www.financialjuice.com/feed.ashx?xy=rss"),
    ("Seeking Alpha", "https://seekingalpha.com/market_currents.xml"),
    # 彭博 / 美联社没有公开 RSS，用 Google News 的 site: 检索兜底（同样走代理池）
    ("彭博", "https://news.google.com/rss/search?q=site:bloomberg.com+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("美联社", "https://news.google.com/rss/search?q=site:apnews.com+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("路透", "https://news.google.com/rss/search?q=site:reuters.com+markets+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("GoogleNews", "https://news.google.com/rss/search?q=stock+market+when:1d&hl=en-US&gl=US&ceid=US:en"),
    # ── 扩充：其余主流外媒（有 RSS 直取，没有的走 Google News site: 检索）──
    ("Barron's", "https://news.google.com/rss/search?q=site:barrons.com+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("BusinessInsider", "https://feeds.businessinsider.com/custom/all"),
    ("Fortune", "https://fortune.com/feed/"),
    ("Forbes", "https://www.forbes.com/business/feed/"),
    ("Economist", "https://news.google.com/rss/search?q=site:economist.com+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("CNNBusiness", "http://rss.cnn.com/rss/money_latest.rss"),
    ("FoxBusiness", "https://www.foxbusiness.com/feed"),
    ("YahooFinance", "https://finance.yahoo.com/rss/topstories"),
    ("Nasdaq", "https://www.nasdaq.com/feed/rssoutbound?category=Markets"),
    ("NYTimes", "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml"),
    ("WashingtonPost", "https://feeds.washingtonpost.com/rss/business"),
    ("Guardian", "https://www.theguardian.com/business/rss"),
    ("BBCBusiness", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("NikkeiAsia", "https://news.google.com/rss/search?q=site:asia.nikkei.com+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("SCMP", "https://www.scmp.com/rss/91/feed"),
    ("StraitsTimes", "https://www.straitstimes.com/news/business/rss.xml"),
    ("ZeroHedge", "https://feeds.feedburner.com/zerohedge/feed"),
    ("TheStreet", "https://www.thestreet.com/.rss/full/"),
    ("Investopedia", "https://www.investopedia.com/feedbuilder/feed/getfeed?feedName=rss_headline"),
    ("MNI", "https://news.google.com/rss/search?q=site:mni.com+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("OilPrice", "https://oilprice.com/rss/main"),
    ("Mining", "https://www.mining.com/feed/"),
    ("TechCrunch", "https://techcrunch.com/feed/"),
    ("VentureBeat", "https://venturebeat.com/feed/"),
    # 亚洲本地媒体（原文多为英文 / 日文，一律翻译）
    ("共同社", "https://news.google.com/rss/search?q=site:kyodonews.net+when:1d&hl=ja&gl=JP&ceid=JP:ja"),
    ("日本经济新闻", "https://news.google.com/rss/search?q=site:nikkei.com+when:1d&hl=ja&gl=JP&ceid=JP:ja"),
    ("韩联社", "https://news.google.com/rss/search?q=site:en.yna.co.kr+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("印度经济时报", "https://news.google.com/rss/search?q=site:economictimes.indiatimes.com+when:1d&hl=en-US&gl=US&ceid=US:en"),
]

# 所有外媒源名（给「要不要翻译」用：外媒一律翻中文，不管内容是英文还是别的语种）
FOREIGN_SOURCES = tuple(sorted({name for name, _url in FEEDS}))

# ---------- 方向词表 ----------
BULL_WORDS = {
    "beat": 3, "beats": 3, "surge": 3, "surges": 3, "soar": 3, "soars": 3, "rally": 3, "rallies": 3,
    "jump": 2, "jumps": 2, "gain": 2, "gains": 2, "rise": 2, "rises": 2, "climb": 2, "climbs": 2,
    "record high": 4, "all-time high": 4, "upgrade": 3, "upgraded": 3, "outperform": 3,
    "buyback": 3, "repurchase": 2, "dividend": 2, "raises guidance": 4, "raise guidance": 4,
    "tops estimates": 4, "strong demand": 3, "optimism": 2, "optimistic": 2, "bullish": 3,
    "recovery": 2, "rebound": 3, "rebounds": 3, "expansion": 2, "profit growth": 3,
    "rate cut": 4, "cuts rates": 4, "dovish": 3, "soft landing": 3, "stimulus": 3,
    "deal": 1, "approval": 2, "approved": 2, "wins": 2, "won": 2, "partnership": 2,
    "上调": 3, "超预期": 4, "创新高": 4, "大涨": 3, "反弹": 3, "利好": 4, "增持": 2, "回购": 3,
    "降息": 4, "复苏": 2, "回暖": 2, "扩产": 2, "中标": 2, "扭亏": 3, "预增": 3,
    "涨超": 2, "涨": 1, "上涨": 2, "涨停": 3, "高开": 2, "走强": 2, "新高": 3, "净流入": 2,
    "涨逾": 2, "冲高": 2, "拉升": 2, "领涨": 2, "爆买": 3, "超配": 2, "看多": 3,
}
BEAR_WORDS = {
    "miss": 3, "misses": 3, "plunge": 3, "plunges": 3, "slump": 3, "slumps": 3, "tumble": 3,
    "tumbles": 3, "fall": 2, "falls": 2, "drop": 2, "drops": 2, "sink": 2, "sinks": 2,
    "selloff": 3, "sell-off": 3, "downgrade": 3, "downgraded": 3, "underperform": 3,
    "cuts guidance": 4, "cut guidance": 4, "lowers outlook": 4, "warning": 3, "warns": 3,
    "layoff": 3, "layoffs": 3, "bankruptcy": 4, "default": 4, "recession": 4, "inflation": 2,
    "hawkish": 3, "rate hike": 4, "hikes rates": 4, "tariff": 3, "sanction": 3, "probe": 2,
    "lawsuit": 2, "investigation": 2, "recall": 2, "short seller": 3, "bearish": 3,
    "大跌": 3, "暴跌": 4, "下调": 3, "低于预期": 4, "利空": 4, "减持": 2, "亏损": 3, "预亏": 3,
    "加息": 4, "衰退": 4, "制裁": 3, "关税": 3, "调查": 2, "诉讼": 2, "裁员": 3, "违约": 4,
    "退市": 4, "爆雷": 4, "下调评级": 4, "抛售": 3,
    "跌超": 3, "跌": 1, "下跌": 2, "跌停": 4, "低开": 2, "走弱": 2, "新低": 3, "净流出": 2,
    "跌逾": 3, "跳水": 3, "领跌": 3, "砸盘": 3, "看空": 3, "减仓": 2,
}
# 板块/资产影响标记：命中就挂 chip
IMPACT_TAGS = {
    "半导体": ("chip", "semiconductor", "nvidia", "amd", "intel", "tsmc", "micron", "asml", "芯片", "半导体", "晶圆"),
    "AI算力": ("ai", "artificial intelligence", "openai", "datacenter", "data center", "gpu", "算力", "大模型"),
    "科技": ("tech", "apple", "microsoft", "meta", "google", "amazon", "tesla", "科技"),
    "银行金融": ("bank", "jpmorgan", "goldman", "citigroup", "wells fargo", "银行", "投行"),
    "能源": ("oil", "crude", "opec", "energy", "原油", "石油", "能源"),
    "黄金": ("gold", "silver", "bullion", "黄金", "白银", "金价"),
    "美联储": ("fed", "fomc", "powell", "rate", "inflation", "cpi", "美联储", "通胀", "利率"),
    "中美贸易": ("china", "tariff", "trade war", "中国", "关税", "贸易"),
    "加密货币": ("bitcoin", "crypto", "ethereum", "加密", "比特币"),
    "地产": ("housing", "homebuilder", "mortgage", "地产", "楼市", "房贷"),
    "军工": ("defense", "military", "pentagon", "lockheed", "raytheon", "军工", "国防"),
    "医药": ("pharma", "drugmaker", "fda", "biotech", "vaccine", "医药", "生物医药"),
    "汽车": ("auto", "automaker", "ev ", "electric vehicle", "ford", "gm ", "汽车", "新能源车"),
    "航运物流": ("shipping", "freight", "port ", "container", "航运", "物流", "运价"),
    # ── 补齐 24 个产业板块（资讯「板块 / 概念」标签全覆盖）──
    "CPO": ("cpo", "共封装", "光模块", "co-packaged", "optical transceiver"),
    "存储": ("存储芯片", "闪存", "内存", "hbm", "nand", "dram", "存储"),
    "数据中心": ("数据中心", "idc", "液冷", "datacenter", "data center"),
    "云计算": ("云计算", "云服务", "cloud computing", "aws", "azure", "阿里云"),
    "商业航天": ("商业航天", "火箭", "spacex", "rocket", "卫星互联网"),
    "卫星": ("卫星", "北斗", "satellite", "starlink", "低轨"),
    "机器人": ("机器人", "robot", "人形机器人", "具身智能"),
    "自动驾驶": ("自动驾驶", "无人驾驶", "robotaxi", "智驾", "autonomous driving"),
    "核电": ("核电", "核能", "核聚变", "nuclear power", "uranium"),
    "电网": ("电网", "特高压", "变压器", "power grid", "输变电"),
    "新能源": ("新能源", "储能", "氢能", "风电", "锂电"),
    "光伏": ("光伏", "solar", "硅料", "组件", "逆变器"),
    "锂电池": ("锂电池", "锂电", "固态电池", "battery", "动力电池"),
    "石油": ("石油", "原油", "炼油", "油气", "crude oil"),
    "天然气": ("天然气", "lng", "natural gas", "页岩气"),
    "铜/有色": ("铜", "铝", "有色", "copper", "aluminum", "镍", "锌"),
    "稀土": ("稀土", "rare earth", "永磁", "磁材"),
    "消费": ("消费", "零售", "食品", "白酒", "consumer", "retail"),
    "生物医药": ("生物医药", "创新药", "疫苗", "cxo", "医疗器械", "biotech"),
    "银行": ("银行", "存款", "贷款", "息差", "banking"),
    "保险": ("保险", "保费", "insurance"),
}
_NEGATORS = ("not ", "no ", "n't ", "without ", "并非", "不会", "未")


def impact_boards(text: str) -> list[str]:
    """命中 IMPACT_TAGS 的板块/概念名（利好利空都要落到方向上）。

    短英文词（ai/ev/gm 这类）必须按词边界匹配，否则 "said" 会命中 "ai"、
    "game" 会命中 "gm"，英文资讯会被大面积误标成 AI算力 / 汽车。
    """
    blob = (text or "").lower()
    out = []
    for board, keys in IMPACT_TAGS.items():
        for k in keys:
            if k.isascii() and len(k) <= 3:
                if re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", blob):
                    out.append(board)
                    break
            elif k in blob:
                out.append(board)
                break
    return out[:4]

# 个人理财/生活类软文：MarketWatch top stories 里混着的，不往盯盘面板里塞
DROP_PATTERNS = (
    "i've been married", "my husband", "my wife", "should i ", "i'm 6", "i am 6",
    "here's how", "how to ", "best credit card", "retirement advice", "ask the moneyist",
    "my brother", "my sister", "my mother", "my father", "our money", "my neighbor",
    "personal finance", "moneyist", "wedding", "divorce",
)


def is_relevant(title: str, summary: str = "") -> bool:
    """华尔街盯盘只留市场/公司/宏观类，软文和个人理财问答丢掉。"""
    t = (title or "").lower()
    if any(p in t for p in DROP_PATTERNS):
        return False
    return True


def _text(el) -> str:
    return (el.text or "").strip() if el is not None else ""


def _clean(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = (s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
          .replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " "))
    return re.sub(r"\s+", " ", s).strip()


def classify(title: str, summary: str = "") -> dict:
    """返回 {polarity, score, hits:[...], conflict:bool}。"""
    blob = f"{title} {summary}".lower()
    bull_hits, bear_hits = [], []
    b = w = 0
    for word, weight in BULL_WORDS.items():
        if word in blob:
            # 否定词直接抹掉这条
            idx = blob.find(word)
            head = blob[max(0, idx - 12):idx]
            if any(n in head for n in _NEGATORS):
                continue
            b += weight
            bull_hits.append(word)
    for word, weight in BEAR_WORDS.items():
        if word in blob:
            idx = blob.find(word)
            head = blob[max(0, idx - 12):idx]
            if any(n in head for n in _NEGATORS):
                continue
            w += weight
            bear_hits.append(word)
    if b == w == 0:
        polarity, score = "neutral", 0
    elif b > w:
        polarity, score = "bull", b - w
    elif w > b:
        polarity, score = "bear", w - b
    else:
        polarity, score = "neutral", 0
    return {
        "polarity": polarity,
        "score": min(score, 12),
        "hits": (bull_hits if polarity == "bull" else bear_hits)[:4],
        "conflict": bool(bull_hits and bear_hits),
        "bull": b,
        "bear": w,
    }


def tags_of(title: str, summary: str = "") -> list[str]:
    blob = f"{title} {summary}".lower()
    out = []
    for tag, keys in IMPACT_TAGS.items():
        if any(k in blob for k in keys):
            out.append(tag)
    return out


def _parse_ts(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return ""
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt)
            if dt.tzinfo:
                dt = dt.astimezone()
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            continue
    return s[:19].replace("T", " ")


def parse_rss(raw: bytes, source: str, url: str) -> list[dict]:
    items: list[dict] = []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return items
    nodes = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
    for node in nodes:
        def g(tag: str) -> str:
            el = node.find(tag)
            if el is None:
                el = node.find("{http://www.w3.org/2005/Atom}" + tag)
            return _text(el)
        title = _clean(g("title"))
        if not title or not is_relevant(title):
            continue
        summary = _clean(g("description") or g("summary") or g("content"))[:320]
        link = g("link")
        if not link:
            le = node.find("{http://www.w3.org/2005/Atom}link")
            link = (le.get("href") if le is not None else "") or ""
        ts = _parse_ts(g("pubDate") or g("published") or g("updated") or g("dc:date"))
        cls = classify(title, summary)
        items.append({
            "id": f"ws:{source}:{abs(hash(title)) % (10 ** 12)}",
            "ts": ts,
            "date": ts[:10],
            "title": title,
            "summary": summary if summary != title else "",
            "source": source,
            "url": link,
            "tags": tags_of(title, summary),
            "polarity": cls["polarity"],
            "score": cls["score"],
            "hits": cls["hits"],
            "conflict": cls["conflict"],
            "feed": url,
        })
    return items


def _dedupe(items: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for it in items:
        key = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", (it["title"] or "").lower())[:52]
        if not key:
            continue
        if key in seen:
            # 同一标题多源出现：合并标签，保留更早的时间
            cur = seen[key]
            cur["tags"] = sorted(set(cur["tags"]) | set(it["tags"]))
            continue
        seen[key] = it
    return list(seen.values())


def fetch_source(source: str, timeout: float = 8.0) -> list[dict]:
    """抓单个外媒源（按显示名）——给数据源 provider 层用。"""
    items: list[dict] = []
    for src, url in FEEDS:
        if src != source:
            continue
        res = _fetch_one(src, url, timeout)
        items.extend(res.get("items") or [])
    return _dedupe(items)[:60]


def enabled_feeds() -> list:
    """过滤掉在 设置 → 资讯源 里被取消勾选的外媒源（provider 名 ws_<源名>）。"""
    try:
        from . import config as _cfg
        raw = str(_cfg.load().get("disabled_sources") or "")
        dis = {x.strip() for x in raw.replace("，", ",").split(",") if x.strip()}
    except Exception:
        dis = set()
    return [(s, u) for (s, u) in FEEDS if ("ws_" + s) not in dis]


def _fetch_one(source: str, url: str, timeout: float) -> dict:
    try:
        body, meta = proxypool.get(url, timeout=timeout, retries=1)
    except Exception as exc:
        return {"source": source, "items": [], "error": str(exc)[:90], "via": ""}
    got = parse_rss(body, source, url)
    if not got:
        return {"source": source, "items": [], "error": "返回不是可解析的 RSS", "via": meta.get("via", "")}
    return {"source": source, "items": got, "via": meta.get("via", ""), "proxy": meta.get("proxy", "")}


def fetch_all(limit: int = 60, timeout: float = 8.0, budget: float = 22.0) -> dict:
    """并发抓全部华尔街源。整体有预算上限，抓不到不抛，交给上层降级。"""
    import time as _t

    from . import parallel

    started = _t.time()
    items: list[dict] = []
    errors: list[str] = []
    hit: list[dict] = []
    via = {"direct": 0, "proxy": 0}
    feeds = enabled_feeds()          # 设置里取消勾选的外媒源不抓
    fetched = parallel.run_all(lambda su: _fetch_one(su[0], su[1], timeout),
                               feeds, workers=max(1, len(feeds)), budget=budget,
                               timeout=max(2.0, budget / 2))
    for (src, _url), res in zip(feeds, fetched):
        if not res:
            errors.append(f"{src}: 超时/无响应")
            continue
        if res.get("error"):
            errors.append(f"{src}: {res['error']}")
            continue
        via[res.get("via") or "direct"] = via.get(res.get("via") or "direct", 0) + 1
        hit.append({"source": src, "count": len(res["items"]), "via": res.get("via"), "proxy": res.get("proxy", "")})
        items.extend(res["items"])
    items = _dedupe(items)
    items.sort(key=lambda x: x.get("ts") or "", reverse=True)
    items = items[:limit]
    bull = sum(1 for i in items if i["polarity"] == "bull")
    bear = sum(1 for i in items if i["polarity"] == "bear")
    return {
        "ok": bool(items),
        "items": items,
        "total": len(items),
        "bull": bull,
        "bear": bear,
        "neutral": len(items) - bull - bear,
        "sources": hit,
        "via": via,
        "errors": errors,
        "pool": proxypool.status(),
        "elapsed": round(_t.time() - started, 1),
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
    }


def online_ok(limit: int = 3, timeout: float = 6.0) -> dict:
    """给「打开页面时检查代理池」用的轻量探针：只试一个源。"""
    feeds = enabled_feeds() or FEEDS
    source, url = feeds[0]
    try:
        body, meta = proxypool.get(url, timeout=timeout, retries=1)
        return {"ok": bool(body), "via": meta.get("via"), "bytes": len(body)}
    except Exception as exc:
        return {"ok": False, "via": "", "error": str(exc)[:120], "source": source}
