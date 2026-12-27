# -*- coding: utf-8 -*-
"""同花顺板块行情（行情全景口径）。

数据源：https://q.10jqka.com.cn/thshy/ —— 同花顺行业板块页，一次给出 50 个
行业板块的实时涨跌幅、涨跌家数、领涨股，不需要 cookie，gbk 编码，gzip 传输。

只干一件事：把「今天钱在哪个板块」抓回来，交给 01 全球市场的小卡片墙。
失败一律返回上一份缓存，绝不把异常抛给调用方。
"""
from __future__ import annotations

import gzip
import json
import re
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone

UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Mobile Safari/537.36")
REF = "https://q.10jqka.com.cn/"
URL_HY = "https://q.10jqka.com.cn/thshy/"

TTL_OPEN = 30.0       # 盘中半分钟一份（开盘动态）
TTL_CLOSED = 180.0    # 收盘后涨幅不动，三分钟一次
_CACHE: dict[str, tuple[float, list]] = {}

ICON_RULES = (
    (("半导体", "芯片", "电子化学", "元件", "光学", "消费电子", "面板"), "💾"),
    (("软件", "计算机", "通信", "互联网", "游戏", "传媒", "文化", "数据"), "💻"),
    (("汽车", "电池", "新能源", "光伏", "风电", "电力设备", "储能"), "🔋"),
    (("银行", "证券", "保险", "金融"), "🏦"),
    (("医药", "医疗", "生物", "中药", "制药", "疫苗"), "💊"),
    (("白酒", "食品", "饮料", "农业", "养殖", "种植", "林业", "渔", "饲料"), "🌾"),
    (("房地产", "建筑", "装修", "建材", "工程", "水泥"), "🏗"),
    (("煤炭", "石油", "燃气", "钢铁", "有色", "化工", "化学", "贵金属"), "⛏"),
    (("电力", "环保", "公用", "水务"), "⚡"),
    (("军工", "航天", "航空", "船舶", "兵装"), "🚀"),
    (("机械", "设备", "自动化", "机器人", "仪表"), "⚙️"),
    (("家电", "家居", "纺织", "服装", "轻工", "造纸", "包装", "美容"), "🛋"),
    (("交通", "物流", "港口", "航运", "机场", "铁路", "公路"), "🚢"),
    (("旅游", "酒店", "餐饮", "零售", "商贸", "贸易", "教育"), "🛍"),
)
DEFAULT_ICON = "▦"


def _icon(name: str) -> str:
    for keys, icon in ICON_RULES:
        for k in keys:
            if k in name:
                return icon
    return DEFAULT_ICON


def _fetch(url: str, timeout: float = 12.0) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Referer": REF,
        "Accept-Encoding": "gzip",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
    for enc in ("gbk", "gb18030", "utf-8"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "replace")


def _strip(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html)).replace("&nbsp;", " ").strip()


def _num(text):
    try:
        return round(float(str(text).strip().replace("%", "").replace(",", "")), 2)
    except Exception:
        return None


def _parse(html: str) -> list[dict]:
    out: list[dict] = []
    body = html[html.find("<tbody"):] if "<tbody" in html else html
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        if len(cells) < 8:
            continue
        m = re.search(r"/thshy/detail/code/(\d+)/", tr)
        txt = [_strip(c) for c in cells]
        if not m or not txt[1]:
            continue
        pct = _num(txt[2])
        if pct is None:
            continue
        out.append({
            "code": m.group(1),
            "name": txt[1],
            "icon": _icon(txt[1]),
            "pct": pct,
            "up": _num(txt[6]) or 0,
            "down": _num(txt[7]) or 0,
            "leader": txt[9] if len(txt) > 9 and txt[9] else "",
            "leader_pct": _num(txt[11]) if len(txt) > 11 else None,
        })
    return out


def _bj_now() -> datetime:
    return datetime.now(timezone(timedelta(hours=8)))


def in_trading(now: datetime | None = None) -> bool:
    """A 股交易时段（含 9:15 竞价、15:05 收盘缓冲），周末不算。"""
    now = now or _bj_now()
    if now.weekday() >= 5:
        return False
    hm = now.hour * 60 + now.minute
    return (555 <= hm <= 695) or (775 <= hm <= 905)


def _ttl() -> float:
    return TTL_OPEN if in_trading() else TTL_CLOSED


def boards(limit: int = 12, force: bool = False) -> list[dict]:
    """同花顺行业板块涨幅榜，按涨幅从高到低。失败回退上一份缓存。"""
    hit = _CACHE.get("hy")
    now = time.time()
    if hit and not force and now - hit[0] < _ttl():
        return hit[1][:limit]
    try:
        rows = _parse(_fetch(URL_HY))
        if rows:
            rows.sort(key=lambda x: -x["pct"])
            _CACHE["hy"] = (now, rows)
            return rows[:limit]
    except Exception:
        pass
    return hit[1][:limit] if hit else []


def snapshot(limit: int = 12) -> dict:
    """给面板用的一份带来源标识的读数。"""
    rows = boards(limit)
    return {
        "source": "同花顺行业板块",
        "trading": in_trading(),
        "ttl": _ttl(),
        "at": _bj_now().strftime("%m-%d %H:%M:%S"),
        "rows": rows,
    }


# ---------------------------------------------------------------- 行情全景·产业板块
# 同花顺「行情全景」那 30 个产业板块，代码分两类：
#   881xxx = 同花顺一级行业，88xxxx = 同花顺概念指数（由概念详情页取回后固化）
# 顺序就是面板上的排布顺序，两列一行，左先右后。
PANORAMA = (
    ("CPO", "886033"),
    ("PCB", "885959"),
    ("半导体", "881121"),
    ("存储", "886042"),
    ("数据中心", "885887"),
    ("云计算", "885362"),
    ("AIGC", "886108"),
    ("商业航天", "886078"),
    ("机器人", "885517"),
    ("无人驾驶", "885736"),
    ("电力", "881145"),
    ("电网", "881278"),
    ("核聚变", "886065"),
    ("核电", "885571"),
    ("锂电池", "881281"),
    ("风电", "881280"),
    ("石油", "881180"),
    ("天然气", "881146"),
    ("小金属", "881170"),
    ("黄金", "881169"),
    ("银行", "881155"),
    ("保险", "881156"),
    ("证券", "881157"),
    ("创新药", "886015"),
    ("CRO", "881175"),
    ("消费", "881134"),
    ("稀土", "885343"),
    ("消费电子", "881124"),
    ("军工", "881166"),
    ("光伏", "885531"),
    ("有色", "881168"),
    ("化工", "881109"),
)

_RH_URL = "https://d.10jqka.com.cn/v6/realhead/48_%s/last.js"


def _realhead(code: str) -> dict | None:
    """单板块实时头：199112 = 涨跌幅%，10 = 最新点位，name = 同花顺规范名。"""
    text = _fetch(_RH_URL % code, timeout=8.0)
    left, right = text.find("("), text.rfind(")")
    if left < 0 or right < 0:
        return None
    items = json.loads(text[left + 1:right]).get("items") or {}
    pct = _num(items.get("199112"))
    if pct is None:
        return None
    return {
        "pct": pct,
        "price": _num(items.get("10")),
        "name": str(items.get("name") or ""),
        "at": str(items.get("updateTime") or ""),
        "up": _num(items.get("37")),
        "down": _num(items.get("38")),
        "leader": "",
    }


LAST_ERROR = ""


def panorama(limit: int = 32, force: bool = False) -> list[dict]:
    """行情全景 32 个产业板块的涨跌幅，顺序固定，取不满就返回能取到的。"""
    global LAST_ERROR
    hit = _CACHE.get("pan")
    now = time.time()
    if hit and not force and now - hit[0] < _ttl():
        return hit[1][:limit]
    rows: list[dict] = []
    try:
        # 不用 ThreadPoolExecutor：Chaquopy/嵌入式的解释器里它会撞
        # "can't register atexit after shutdown"，手工分批线程最稳
        got: dict[str, object] = {}
        lock = threading.Lock()

        def worker(name: str, code: str) -> None:
            try:
                data = _realhead(code)
            except Exception:
                data = None
            with lock:
                got[name] = data

        for i in range(0, len(PANORAMA), 6):
            batch = [threading.Thread(target=worker, args=kv, daemon=True)
                     for kv in PANORAMA[i:i + 6]]
            for t in batch:
                t.start()
            for t in batch:
                t.join(12)

        for name, code in PANORAMA:
            data = got.get(name)
            if not data:
                continue
            rows.append({
                "name": name,
                "code": code,
                "icon": _icon(name),
                "full": data.get("name") or name,
                "pct": data["pct"],
                "price": data.get("price"),
                "at": data.get("at") or "",
            })
        LAST_ERROR = "" if len(rows) >= 8 else "只取到 %d 个板块" % len(rows)
    except Exception as exc:
        LAST_ERROR = "%s: %s" % (type(exc).__name__, str(exc)[:120])
        rows = []
    if len(rows) >= 8:
        _CACHE["pan"] = (now, rows)
        return rows[:limit]
    return hit[1][:limit] if hit else rows[:limit]
