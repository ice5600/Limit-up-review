"""通达信概念板块（886xxx）：板块实时涨跌幅 + 板块内涨幅前 3 只沪深个股。

板块行情：d.10jqka.com.cn 的 realhead（字段 199112 = 涨跌幅，10 = 点位）。
成分股：basic.10jqka.com.cn/{code}/ 页面里内嵌的 concept_data JSON，只用沪深（60/68/00/30）。
都走本机缓存，接口抽风就返回上次结果，不抛异常、不拖垮 /api/markets。
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"
QUOTE_REF = "https://q.10jqka.com.cn/"
BASIC_REF = "https://basic.10jqka.com.cn/"

_CACHE: dict[str, tuple[float, object]] = {}
_TOP_TTL = 1800.0
_QUOTE_TTL = 20.0
_WARM = {"busy": False, "last": 0.0}

BOARDS: list[tuple[str, str]] = [
    ("一体化压铸", "886000"),
    ("高压快充", "886001"),
    ("机器视觉", "886002"),
    ("钒电池", "886003"),
    ("虚拟电厂", "886004"),
    ("生物质能发电", "886005"),
    ("钙钛矿电池", "886006"),
    ("TOPCON电池", "886007"),
    ("减速器", "886008"),
    ("先进封装", "886009"),
    ("空气能热泵", "886010"),
    ("光热发电", "886011"),
    ("宠物经济", "886012"),
    ("信创", "886013"),
    ("创新药", "886015"),
    ("供销社", "886016"),
    ("Web3.0", "886017"),
    ("高压氧舱", "886018"),
    ("PET铜箔", "886020"),
    ("国企改革", "886021"),
    ("数据确权", "886023"),
    ("POE胶膜", "886026"),
    ("血氧仪", "886028"),
    ("成飞概念", "886030"),
    ("ChatGPT概念", "886031"),
    ("固态电池", "886032"),
    ("共封装光学(CPO)", "886033"),
    ("数字水印", "886034"),
    ("毫米波雷达", "886035"),
    ("时空大数据", "886036"),
    ("6G概念", "886037"),
    ("超导概念", "886038"),
    ("ERP概念", "886039"),
    ("MLOps概念", "886040"),
    ("数据要素", "886041"),
    ("存储芯片", "886042"),
    ("太赫兹", "886043"),
    ("液冷服务器", "886044"),
    ("同花顺中特估100", "886045"),
    ("MR(混合现实)", "886046"),
    ("脑机接口", "886047"),
    ("英伟达概念", "886048"),
    ("空间计算", "886049"),
    ("算力租赁", "886050"),
    ("减肥药", "886051"),
    ("核污染防治", "886052"),
    ("BC电池", "886053"),
    ("光刻机", "886054"),
    ("星闪概念", "886055"),
    ("阿尔茨海默概念", "886056"),
    ("新型工业化", "886057"),
    ("华为昇腾", "886058"),
    ("智能座舱", "886059"),
    ("短剧游戏", "886060"),
    ("长安汽车概念", "886061"),
    ("多模态AI", "886062"),
    ("PEEK材料", "886063"),
    ("小米汽车", "886064"),
    ("可控核聚变", "886065"),
    ("飞行汽车(eVTOL)", "886066"),
    ("低空经济", "886067"),
    ("AI视频", "886068"),
    ("人形机器人", "886069"),
    ("AI手机", "886070"),
    ("AI PC", "886071"),
    ("高股息精选", "886072"),
    ("铜缆高速连接", "886073"),
    ("AI语料", "886074"),
    ("同花顺出海50", "886075"),
    ("军工信息化", "886076"),
    ("合成生物", "886077"),
    ("商业航天", "886078"),
    ("财税数字化", "886080"),
    ("维生素", "886081"),
    ("同花顺果指数", "886082"),
    ("光纤概念", "886084"),
    ("AI眼镜", "886085"),
    ("西部大开发", "886086"),
    ("房屋检测", "886087"),
    ("智谱AI", "886090"),
    ("华为手机", "886091"),
    ("华为数字能源", "886093"),
    ("华为盘古", "886094"),
    ("IP经济(谷子经济)", "886095"),
    ("同花顺新质50", "886096"),
    ("小红书概念", "886098"),
    ("AI智能体", "886099"),
    ("DeepSeek概念", "886100"),
    ("兵装重组概念", "886101"),
    ("中国AI 50", "886102"),
    ("雅下水电概念", "886105"),
    ("AI应用", "886108"),
    ("2026中报预增", "886110"),
    ("玻璃基板", "886111"),
    ("MLCC概念", "886112"),
    ("2026三季报预增", "886113"),
]


def _get(url: str, ref: str, timeout: float = 8.0) -> bytes:
    # 带 gzip 头：basic 板块页 900KB 压到 18KB，几十个并发页面快很多
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Referer": ref, "Accept": "*/*",
        "Accept-Encoding": "gzip",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
            try:
                import gzip as _gzip
                data = _gzip.decompress(data)
            except Exception:
                pass
        return data


def _num(v, default=0.0):
    try:
        return round(float(str(v).strip()), 2)
    except Exception:
        return default


def _is_hs(code: str) -> bool:
    """只要沪深个股：沪 60/68、深 00/30；北交所与其它一律不要。"""
    c = str(code or "").strip()
    return len(c) == 6 and c[:2] in ("60", "68", "00", "30")


def _quote(code: str):
    """返回 (点位, 涨跌幅%)。"""
    raw = _get("https://d.10jqka.com.cn/v6/realhead/48_" + code + "/last.js", QUOTE_REF, timeout=6)
    text = raw.decode("utf-8", "replace")
    m = re.search(r"\((.*)\)\s*;?\s*$", text, re.S)
    items = {}
    if m:
        try:
            items = json.loads(m.group(1)).get("items") or {}
        except Exception:
            items = {}
    return _num(items.get("10")), _num(items.get("199112"))


_SINA_CACHE: dict[str, tuple[float, dict]] = {}
_SINA_TTL = 12.0


def _sina_batch(keys):
    if not keys:
        return {}
    try:
        raw = _get("https://hq.sinajs.cn/list=" + ",".join(keys),
                   "https://finance.sina.com.cn", timeout=8)
    except Exception:
        return {}
    text = raw.decode("gbk", "replace")
    out = {}
    for line in text.splitlines():
        if '="' not in line:
            continue
        key = line.split("hq_str_")[-1].split("=")[0].strip()
        f = line.split('="', 1)[1].rstrip('";').split(",")
        if len(f) < 4:
            continue
        try:
            prev, price = float(f[2]), float(f[3])
        except Exception:
            continue
        pct = round((price - prev) / prev * 100, 2) if prev > 0 else 0.0
        out[key[2:]] = {"name": f[0], "price": price, "pct": pct}
    return out


def _sina_quotes(codes) -> dict:
    """新浪批量行情（60 只/包，6 路并发，12 秒缓存）——一次要几百只也很快。"""
    codes = [c for c in dict.fromkeys(codes or []) if c]
    if not codes:
        return {}
    now = time.time()
    out, need = {}, []
    for c in codes:
        hit = _SINA_CACHE.get(c)
        if hit and now - hit[0] < _SINA_TTL:
            out[c] = hit[1]
        else:
            need.append(("sh" if c[0] == "6" else "sz") + c)
    if not need:
        return out
    batches = [need[i:i + 60] for i in range(0, len(need), 60)]
    try:
        with ThreadPoolExecutor(max_workers=6) as ex:
            for part in ex.map(_sina_batch, batches):
                for code, v in (part or {}).items():
                    _SINA_CACHE[code] = (now, v)
                    out[code] = v
    except Exception:
        pass
    return out


def _fetch_top(code: str, n: int = 3):
    """板块页面里内嵌的 topStock 三只龙头股 + 新浪实时涨跌幅，只留沪深。"""
    raw = _get("https://basic.10jqka.com.cn/" + code + "/", BASIC_REF, timeout=12)
    text = raw.decode("gbk", "replace")
    m = re.search(r'topStock="([\d,]+)"', text)
    if not m:
        return []
    codes = [c for c in m.group(1).split(",") if _is_hs(c)]
    if not codes:
        return []
    names = dict(re.findall(r'code="(\d{6})"[^>]*>([^<]{2,8})</a>', text))
    quotes = _sina_quotes(codes)
    rows = []
    for c in codes[: max(n, 3)]:
        q = quotes.get(c) or {}
        rows.append({"code": c, "name": q.get("name") or names.get(c) or "",
                     "pct": q.get("pct", 0.0), "price": q.get("price", 0.0)})
    rows.sort(key=lambda r: -r["pct"])
    return rows[:n]


def top_stocks(code: str, n: int = 3):
    hit = _CACHE.get("top:" + code + ":" + str(n))
    if hit and time.time() - hit[0] < _TOP_TTL:
        return hit[1]
    return []


def _warm(codes, n: int = 3) -> None:
    if not codes or _WARM["busy"] or time.time() - _WARM["last"] < 2:
        return
    _WARM["busy"] = True
    _WARM["last"] = time.time()

    def loop():
        try:
            with ThreadPoolExecutor(max_workers=6) as ex:
                for code in codes[:14]:
                    try:
                        rows = _fetch_top(code, n)
                        if rows:
                            _CACHE["top:" + code + ":" + str(n)] = (time.time(), rows)
                    except Exception:
                        continue
        finally:
            _WARM["busy"] = False

    threading.Thread(target=loop, daemon=True).start()


def boards(limit: int = 30):
    """按涨跌幅排序的通达信概念板块，每块挂沪深涨幅前 3 只个股。"""
    hit = _CACHE.get("boards")
    if hit and time.time() - hit[0] < _QUOTE_TTL:
        return hit[1]

    rows = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        futures = {}
        for name, code in BOARDS:
            futures[ex.submit(_quote, code)] = (name, code)
        for fut in futures:
            name, code = futures[fut]
            try:
                price, pct = fut.result()
            except Exception:
                continue
            rows.append({"name": name, "code": code, "price": price, "pct": pct})
    if not rows:
        return hit[1] if hit else []

    rows.sort(key=lambda x: -x["pct"])
    out = rows[: max(limit, 1)]
    missing = []
    for i, r in enumerate(out):
        r["rank"] = i + 1
        r["hot"] = r["pct"] > 0
        r["top"] = top_stocks(r["code"], 3)
        if not r["top"]:
            missing.append(r["code"])
        lead = (r["top"] or [{}])[0]
        r["leader"] = {"code": lead.get("code", ""), "name": lead.get("name", ""),
                       "pct": lead.get("pct")} if lead else None
    _warm(missing, 3)
    _CACHE["boards"] = (time.time(), out)
    return out


def clear_cache() -> None:
    _CACHE.clear()

def fill_tops(codes, n: int = 3, workers: int = 6, budget: float = 12.0) -> int:
    """同步补齐若干板块的领涨股（缺哪几个补哪几个），返回补到的数量。

    `boards()` 只做异步预热，第一次调用往往还没有成分股；而 /api/markets
    有 90 秒快照快路径兜着，这里花 4~8 秒把缺的一次性补齐更划算。
    """
    todo = [c for c in (codes or []) if c and not top_stocks(c, n)]
    if not todo:
        return 0
    import time as _t
    started = _t.time()
    done = 0
    try:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            futs = {ex.submit(_fetch_top, c, n): c for c in todo}
            for fut, code in futs.items():
                if _t.time() - started > budget:
                    break
                try:
                    rows = fut.result(timeout=max(1.0, budget))
                except Exception:
                    continue
                if rows:
                    _CACHE["top:" + code + ":" + str(n)] = (_t.time(), rows)
                    done += 1
    except Exception:
        return done
    return done

# ── 板块宇宙：不再靠硬编码 96 个名单 ───────────────────────────────
# 概念 886xxx + 行业 881xxx 全部探测一遍，谁的涨幅高谁排前面，
# 这样「小家电」这类行业板块该上榜时就会上榜。
_CODES_TTL = 24 * 3600.0      # 板块代码清单：一天探一次（探测要 187 个请求）
_UNI_TTL = 60.0               # 全量涨跌幅：盘中 60 秒刷一次
_LIVE_TTL = 15.0              # 前 40 名涨跌幅：15 秒刷一次（页面轮询就看这个）
_UNI = {"rows": [], "ts": 0.0, "busy": False, "codes": [], "codes_ts": 0.0}
_LIVE: dict[str, tuple[float, float]] = {}
_NAMES: dict[str, str] = {}
_NAMES_LOADED = False

CONCEPT_RANGE = (886000, 886130)     # 概念板块
INDUSTRY_RANGE = (881101, 881320)    # 行业板块


def _data_dir():
    try:
        from . import config
        return config.DATA_DIR
    except Exception:
        return None


def _names_path():
    d = _data_dir()
    return (d / "tdx_names.json") if d else None


def _load_names() -> None:
    global _NAMES, _NAMES_LOADED
    if _NAMES_LOADED:
        return
    _NAMES_LOADED = True
    _NAMES = dict(BUILTIN_BOARD_NAMES)
    p = _names_path()
    if not p:
        return
    try:
        if p.is_file():
            _NAMES = json.loads(p.read_text(encoding="utf-8")) or {}
    except Exception:
        _NAMES = {}


def _save_names() -> None:
    p = _names_path()
    if not p:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(_NAMES, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _title_name(code: str) -> str:
    """板块名来自 basic 页面 <title>：`钒电池(886003) 最新动态_...`。"""
    try:
        raw = _get("https://basic.10jqka.com.cn/" + code + "/", BASIC_REF, timeout=10)
        text = raw.decode("gbk", "replace")
        m = re.search(r"<title>(.*?)</title>", text, re.S)
        if not m:
            return ""
        name = m.group(1).split("(")[0].strip()
        return name if 1 < len(name) <= 20 else ""
    except Exception:
        return ""


def name_of(code: str) -> str:
    _load_names()
    code = str(code or "")
    if code in _NAMES:
        return _NAMES[code]
    nm = _title_name(code)
    if nm:
        _NAMES[code] = nm
        _save_names()
    return nm


def _page_members(text: str) -> dict:
    """行业板块页把成分股写成 changecode('600000')">名称</a>，去重并剔掉 ST/退市。"""
    mem = re.findall(r"changecode\('(\d{6})'\)\">([^<]{1,10})</a>", text)
    seen = {}
    for c, n in mem:
        if _is_hs(c) and c not in seen and "ST" not in n and "退" not in n:
            seen[c] = n.strip()
    return seen


_PE_CACHE: dict[str, tuple[float, float | None]] = {}
_PE_TTL = 14400.0         # 板块 PE 是慢变量，4 小时更新一次就够（别每 30 分钟重抓 100 页）
_PE_LOADED = False
_PE_DIRTY = 0


def _pe_path():
    d = _data_dir()
    return (d / "tdx_pe.json") if d else None


def _load_pe() -> None:
    """把磁盘上的板块 PE 读进内存（进程重启后不用重新抓 100 多个 basic 页面）。"""
    global _PE_LOADED
    if _PE_LOADED:
        return
    _PE_LOADED = True
    p = _pe_path()
    if not p:
        return
    try:
        if not p.is_file():
            return
        d = json.loads(p.read_text(encoding="utf-8")) or {}
        for code, item in d.items():
            try:
                ts, pe = float(item[0]), (float(item[1]) if item[1] is not None else None)
            except Exception:
                continue
            if pe is None:
                continue
            old = _PE_CACHE.get(str(code))
            if old is None or old[0] < ts:
                _PE_CACHE[str(code)] = (ts, pe)
    except Exception:
        pass


def _save_pe() -> None:
    p = _pe_path()
    if not p:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        data = {k: [v[0], v[1]] for k, v in _PE_CACHE.items()}
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _parse_board_pe(text: str):
    """从同花顺 basic 板块页解析市盈率：<span class="hltip">市盈率：</span><span class="tip">58.81</span>。"""
    m = re.search(r"市盈率[：:]\s*</span>\s*<span[^>]*>\s*([0-9]+(?:\.[0-9]+)?)", text)
    if not m:
        return None
    try:
        v = float(m.group(1))
    except Exception:
        return None
    return v if v > 0 else None


def board_pe(code: str):
    """板块市盈率（同花顺 basic 页面），30 分钟缓存；拿不到返回 None。"""
    global _PE_DIRTY
    _load_pe()
    now = time.time()
    hit = _PE_CACHE.get(code)
    if hit and now - hit[0] < _PE_TTL:
        return hit[1]
    try:
        raw = _get("https://basic.10jqka.com.cn/" + code + "/", BASIC_REF, timeout=12)
        pe = _parse_board_pe(raw.decode("gbk", "replace"))
    except Exception:
        pe = None
    if pe is not None:
        _PE_CACHE[code] = (now, pe)
        _PE_DIRTY += 1
        if _PE_DIRTY % 20 == 0:
            _save_pe()
    return pe


_PAGE: dict[str, tuple[float, str, dict]] = {}
_PAGE_TTL = 24 * 3600.0        # 成分表一天内不变，落盘后冷启动直接读，不再抓页面
_PAGE_LOADED = False
_PAGE_DIRTY = 0


def _pages_path():
    d = _data_dir()
    return (d / "tdx_pages.json") if d else None


def _load_pages() -> None:
    """把磁盘上的板块成分表读进内存（冷启动关键：省掉 30~40 次页面抓取）。"""
    global _PAGE_LOADED
    if _PAGE_LOADED:
        return
    _PAGE_LOADED = True
    p = _pages_path()
    if not p:
        return
    try:
        if not p.is_file():
            return
        d = json.loads(p.read_text(encoding="utf-8")) or {}
        for code, item in (d.get("pages") or {}).items():
            ts, nm, mem = item
            _PAGE[str(code)] = (float(ts), str(nm or ""), dict(mem or {}))
    except Exception:
        pass


def _save_pages() -> None:
    p = _pages_path()
    if not p:
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"pages": _PAGE}, ensure_ascii=False),
                     encoding="utf-8")
    except Exception:
        pass


def _page_of(code: str):
    """板块页解析结果（名字 + 成分代码）：内存 → 磁盘（24h）→ 现抓。"""
    _load_pages()
    _load_pe()
    now = time.time()
    hit = _PAGE.get(code)
    if hit and now - hit[0] < _PAGE_TTL:
        return hit[1], hit[2]
    try:
        raw = _get("https://basic.10jqka.com.cn/" + code + "/", BASIC_REF, timeout=12)
        text = raw.decode("gbk", "replace")
    except Exception:
        return (hit[1], hit[2]) if hit else ("", {})
    nm = ""
    m = re.search(r"<title>(.*?)</title>", text, re.S)
    if m:
        nm = m.group(1).split("(")[0].strip()
        if len(nm) > 20:
            nm = ""
    members = _page_members(text)
    if not members:
        m = re.search(r'topStock="([\d,]+)"', text)
        if m:
            names = dict(re.findall(r'code="(\d{6})"[^>]*>([^<]{2,8})</a>', text))
            members = {c: names.get(c, "") for c in m.group(1).split(",") if _is_hs(c)}
    # 成分抓不到（页面超时/结构变了）就别写 24h 缓存，不然这个板块 24 小时都「没领涨股」
    global _PAGE_DIRTY, _PE_DIRTY
    pe = _parse_board_pe(text)
    if pe is not None:
        _PE_CACHE[code] = (now, pe)
        _PE_DIRTY += 1
        if _PE_DIRTY % 20 == 0:
            _save_pe()
    if members:
        _PAGE[code] = (now, nm, members)
        _PAGE_DIRTY += 1
        if _PAGE_DIRTY % 20 == 0:
            _save_pages()
    return nm, members


def _fetch_board(code: str, n: int = 3):
    """板块名 + 板块内涨幅前 n 只沪深个股（成分表缓存 10 分钟，涨幅每次现取）。"""
    nm, members = _page_of(code)
    if not members:
        return nm, []
    quotes = _sina_quotes(list(members.keys()))
    rows = []
    for c, n0 in members.items():
        q = quotes.get(c) or {}
        rows.append({"code": c, "name": q.get("name") or n0,
                     "pct": q.get("pct", 0.0), "price": q.get("price", 0.0)})
    rows.sort(key=lambda r: -r["pct"])
    return nm, rows[:n]


def _probe(code: str):
    try:
        price, pct = _quote(code)
    except Exception:
        return None
    if price is None or not price:
        return None
    return {"code": code, "price": price, "pct": pct}


def _universe_codes(force: bool = False):
    """全部有效板块代码（磁盘缓存 24 小时，探测一次约 190 个请求）。"""
    now = time.time()
    if not force and _UNI["codes"] and now - _UNI["codes_ts"] < _CODES_TTL:
        return _UNI["codes"]
    p = (_data_dir() / "tdx_universe.json") if _data_dir() else None
    if not force and p and p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8")) or {}
            if now - float(d.get("ts") or 0) < _CODES_TTL and d.get("codes"):
                _UNI["codes"] = d["codes"]
                _UNI["codes_ts"] = float(d.get("ts") or 0)
                return _UNI["codes"]
        except Exception:
            pass
    codes = []
    for lo, hi in (CONCEPT_RANGE, INDUSTRY_RANGE):
        codes.extend(str(c) for c in range(lo, hi + 1))
    alive = []
    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for code, r in zip(codes, ex.map(_probe, codes)):
                if r:
                    alive.append(code)
    except Exception:
        pass
    if alive:
        _UNI["codes"] = alive
        _UNI["codes_ts"] = now
        if p:
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps({"ts": now, "codes": alive}), encoding="utf-8")
            except Exception:
                pass
    return alive or _UNI["codes"]


def _quote_cached(code: str, ttl: float = _LIVE_TTL):
    """带 15 秒小缓存的实时涨跌幅（页面 15 秒轮询一次，刚好对上）。"""
    now = time.time()
    hit = _LIVE.get(code)
    if hit and now - hit[0] < ttl:
        return hit[1], hit[2]
    price, pct = _quote(code)
    if price:
        _LIVE[code] = (now, price, pct)
    return price, pct


def universe(force: bool = False):
    """全部板块的实时涨跌幅排名（全量 60 秒刷一次，避免每 15 秒打 190 个请求）。"""
    now = time.time()
    if not force and _UNI["rows"] and now - _UNI["ts"] < _UNI_TTL:
        return _UNI["rows"]
    codes = _universe_codes(force)
    if not codes:
        return _UNI["rows"]
    rows = []
    try:
        with ThreadPoolExecutor(max_workers=10) as ex:
            futs = {ex.submit(_quote_cached, c, _UNI_TTL): c for c in codes}
            for fut, code in futs.items():
                try:
                    price, pct = fut.result(timeout=12)
                except Exception:
                    continue
                if price:
                    rows.append({"code": code, "price": price, "pct": pct})
    except Exception:
        pass
    if rows:
        rows.sort(key=lambda r: -(r.get("pct") or -999))
        _UNI["rows"] = rows
        _UNI["ts"] = now
    return rows or _UNI["rows"]


def boards_all(limit: int = 30, force: bool = False, skip_names=()):
    """涨幅最高的前 limit 个板块（行业 + 概念混排），每块挂涨幅前 3 只。

    盘中每 15 秒可刷一次：代码清单 24h、全量排名 60s、前 40 名涨幅 15s，
    成分股一次全量抓齐（新浪批量），所以热起来以后一轮只要 3~5 秒。
    """
    uni = universe(force)
    if not uni:
        return []
    head = uni[: max(limit, 1) + 12]
    # 前 40 名补一次 15 秒实时涨幅
    refreshed = {}
    try:
        with ThreadPoolExecutor(max_workers=10) as ex:
            futs = {ex.submit(_quote_cached, r["code"], _LIVE_TTL): r["code"] for r in head}
            for fut, code in futs.items():
                try:
                    price, pct = fut.result(timeout=10)
                except Exception:
                    price, pct = None, None
                if price:
                    refreshed[code] = (price, pct)
    except Exception:
        pass
    rows = []
    for r in head:
        price, pct = refreshed.get(r["code"], (r.get("price"), r.get("pct")))
        rows.append({"code": r["code"], "price": price, "pct": pct})
    rows.sort(key=lambda r: -(r.get("pct") if isinstance(r.get("pct"), (int, float)) else -999))
    rows = rows[: max(limit, 1) + 3]

    # 一次性取齐这些板块的名称与成分（页面缓存 10 分钟）
    pages = {}
    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(_page_of, r["code"]): r["code"] for r in rows}
            for fut, code in futs.items():
                try:
                    pages[code] = fut.result(timeout=15)
                except Exception:
                    pages[code] = ("", {})
    except Exception:
        pass
    all_codes = set()
    for nm, mem in pages.values():
        all_codes.update(mem.keys())
    quotes = _sina_quotes(sorted(all_codes)) if all_codes else {}

    out = []
    for r in rows:
        nm, mem = pages.get(r["code"], ("", {}))
        name = nm or name_of(r["code"]) or str(r["code"])
        if any(k in name for k in (skip_names or ())):
            continue
        stocks = []
        for c, n0 in mem.items():
            q = quotes.get(c) or {}
            if q.get("pct") is None and not q:
                continue
            stocks.append({"code": c, "name": q.get("name") or n0,
                           "pct": q.get("pct", 0.0), "price": q.get("price", 0.0)})
        stocks.sort(key=lambda x: -x["pct"])
        out.append({"name": name, "code": r["code"], "price": r.get("price"),
                    "pct": r.get("pct"), "stocks": stocks[:3], "src": "tdx"})
    out.sort(key=lambda x: -(x.get("pct") if isinstance(x.get("pct"), (int, float)) else -999))
    out = out[:limit]
    for i, r in enumerate(out):
        r["rank"] = i + 1
        r["hot"] = (r.get("pct") or 0) > 0
        lead = (r["stocks"] or [{}])[0]
        r["leader"] = {"code": lead.get("code", ""), "name": lead.get("name", ""),
                       "pct": lead.get("pct")} if lead else None
    return out

# 行业板块（881xxx）实测有效的 90 个：内置一份，省掉首次启动 220 次探测（约 20 秒）。
# 探测结果仍会写盘，24 小时后自动用探测值覆盖。
DEFAULT_INDUSTRY = ["881101", "881102", "881103", "881105", "881107", "881108", "881109", "881112", "881114", "881115", "881116", "881117", "881118", "881121", "881122", "881123", "881124", "881125", "881126", "881128", "881129", "881130", "881131", "881132", "881133", "881134", "881135", "881136", "881137", "881138", "881139", "881140", "881141", "881142", "881143", "881144", "881145", "881146", "881148", "881149", "881151", "881152", "881153", "881155", "881156", "881157", "881158", "881159", "881160", "881162", "881164", "881165", "881166", "881167", "881168", "881169", "881170", "881171", "881172", "881173", "881174", "881175", "881177", "881178", "881179", "881180", "881181", "881182", "881263", "881264", "881265", "881266", "881267", "881268", "881269", "881270", "881271", "881272", "881273", "881274", "881275", "881276", "881277", "881278", "881279", "881280", "881281", "881282", "881283", "881284"]

_INDUSTRY = {"codes": list(DEFAULT_INDUSTRY), "ts": 0.0}


def industry_codes(force: bool = False):
    """同花顺行业板块（881xxx）代码清单：只在第一次探测，之后用磁盘缓存 24 小时。"""
    now = time.time()
    if not force and _INDUSTRY["codes"] and now - _INDUSTRY["ts"] < _CODES_TTL:
        return _INDUSTRY["codes"]
    if not force:
        p = (_data_dir() / "tdx_industry.json") if _data_dir() else None
        if p and p.is_file():
            try:
                d = json.loads(p.read_text(encoding="utf-8")) or {}
                if d.get("codes"):
                    _INDUSTRY["codes"] = d["codes"]
                    _INDUSTRY["ts"] = float(d.get("ts") or 0)
                    return _INDUSTRY["codes"]
            except Exception:
                pass
    if not force and DEFAULT_INDUSTRY:
        _INDUSTRY["ts"] = now
        return list(DEFAULT_INDUSTRY)
    codes = [str(c) for c in range(INDUSTRY_RANGE[0], INDUSTRY_RANGE[1] + 1)]
    alive = []
    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for code, r in zip(codes, ex.map(_probe, codes)):
                if r:
                    alive.append(code)
    except Exception:
        pass
    if alive:
        _INDUSTRY["codes"] = alive
        _INDUSTRY["ts"] = now
        p = (_data_dir() / "tdx_industry.json") if _data_dir() else None
        if p:
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps({"ts": now, "codes": alive}), encoding="utf-8")
            except Exception:
                pass
    return alive or _INDUSTRY["codes"]

def board_pcts(codes, workers: int = 32, timeout: float = 5.0) -> dict:
    """→ {code: pct}（只要涨幅，兼容旧调用）"""
    return {c: v[0] for c, v in board_quotes(codes, workers, timeout).items()}


# d 域 realhead 被封 IP（403 Nginx forbidden）时熔断，3 分钟内不再试，
# 直接走下面的 basic 页面 + 新浪行情兜底（2026-12-24 实测 112.97.x 出口被限）。
_D_DEAD = {"until": 0.0}
_FB_CACHE: dict = {"ts": 0.0, "data": {}}
_FB_TTL = 60.0


def _board_pct_pe_from_pages(codes) -> dict:
    """d 域 realhead 不可用时的兜底（只处理 881xxx 行业板块）。

    成分表用同花顺 basic 板块页（_page_of，已有 24h 缓存）；涨幅用新浪批量行情
    计算成分等权平均；市盈率取 basic 页面上的「市盈率」。返回 {code: (pct, pe)}，
    与 board_quotes 同构。拿不到成分/行情的板块直接不出现在结果里。
    """
    codes = [str(c) for c in (codes or []) if str(c).startswith("881")]
    if not codes:
        return {}
    now = time.time()
    hit = _FB_CACHE["data"]
    if hit and now - _FB_CACHE["ts"] < _FB_TTL:
        got = {c: hit[c] for c in codes if c in hit}
        if len(got) >= max(1, int(len(codes) * 0.6)):
            return got
    # 有同花顺密钥：板块涨幅直接用 fuyao 指数快照（一次请求，官方口径）；PE 仍取 basic 页面
    fs = {}
    try:
        from . import fuyao
        if fuyao.configured():
            fs = fuyao.index_snapshot(codes) or {}
    except Exception:
        fs = {}

    def one(code):
        try:
            _nm, members = _page_of(code)
        except Exception:
            members = {}
        try:
            pe = board_pe(code)
        except Exception:
            pe = None
        return code, members, pe

    rows = []
    try:
        with ThreadPoolExecutor(max_workers=min(32, len(codes) or 1)) as ex:
            rows = list(ex.map(one, codes))
    except Exception:
        rows = [one(c) for c in codes]

    all_codes = []
    for _code, members, _pe in rows:
        if members:
            all_codes.extend(members.keys())
    all_codes = list(dict.fromkeys(all_codes))
    quotes = _sina_quotes(all_codes) if all_codes else {}

    out = {}
    for code, members, pe in rows:
        fp = (fs.get(code) or {}).get("pct") if fs else None
        if isinstance(fp, (int, float)):
            out[code] = (round(float(fp), 2), pe)
            continue
        if not members:
            continue
        vals = []
        for c in members:
            q = quotes.get(c)
            p = q.get("pct") if q else None
            if isinstance(p, (int, float)):
                vals.append(float(p))
        if not vals:
            continue
        out[code] = (round(sum(vals) / len(vals), 2), pe)
    if out:
        _FB_CACHE["data"] = out
        _FB_CACHE["ts"] = now
        _save_pe()          # 把这一轮拿到的 PE 落盘（进程重启后免重抓）
    return out


def _d_reachable(timeout: float = 4.0) -> bool:
    """探测同花顺 d 域 realhead 是否可用（HTTP 403/429 = 出口 IP 被限，直接熔断）。"""
    try:
        raw = _get("https://d.10jqka.com.cn/v6/realhead/48_881101/last.js",
                   QUOTE_REF, timeout=timeout)
        return bool(raw)
    except urllib.request.HTTPError as e:
        if e.code in (403, 429):
            return False
        return True
    except Exception:
        return True


def board_quotes(codes, workers: int = 32, timeout: float = 5.0) -> dict:
    """→ {code: (涨跌幅, PE或None)}：一次请求同时拿板块涨幅和市盈率。

    d 域 realhead 被限流/封禁（403）时：行业板块（881xxx）自动回退到
    basic 板块页 + 新浪行情（成分等权平均涨幅 + 页面市盈率），概念板块由
    tdx_api.all_boards 走通达信 block_gn.dat 兜底。
    """
    codes = [str(c) for c in (codes or []) if c]
    if not codes:
        return {}
    if time.time() < _D_DEAD["until"]:
        return _board_pct_pe_from_pages(codes)
    # 先探测一次：被封时别把 200 个请求全打出去（之前 30 秒就是这么来的）
    if not _d_reachable():
        _D_DEAD["until"] = time.time() + 180.0
        return _board_pct_pe_from_pages(codes)
    out = {}
    def one(code):
        try:
            raw = _get("https://d.10jqka.com.cn/v6/realhead/48_" + code + "/last.js",
                       QUOTE_REF, timeout=timeout)
            text = raw.decode("utf-8", "replace")
            m = re.search(r"\((.*)\)\s*;?\s*$", text, re.S)
            items = (json.loads(m.group(1)).get("items") or {}) if m else {}
            p = items.get("199112")
            if p in (None, ""):
                return code, None
            # 同一次请求里顺带取 PE（1378761），低估值窗口就不用再单独打 190 个请求
            pe = items.get("1378761")
            return code, (round(float(p), 2), (float(pe) if pe not in (None, "") else None))
        except Exception:
            return code, None
    try:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            for code, pct in ex.map(one, codes):
                if pct is not None:
                    out[code] = pct
    except Exception:
        pass
    if out and len(out) >= max(1, int(len(codes) * 0.5)):
        return out
    # 成功率太低 = 被限流/封 IP：熔断 3 分钟并走兜底
    _D_DEAD["until"] = time.time() + 180.0
    fb = _board_pct_pe_from_pages(codes)
    if not fb:
        return out
    merged = dict(out)
    merged.update(fb)
    return merged

# ── 板块成分股：只限制沪深主板（涨幅可为负） ───────────────────
_CYB_PREFIX = ("300", "301")        # 创业板，排除
_KCB_PREFIX = ("688", "689")        # 科创板，排除


def is_up_main(code: str, name: str = "") -> bool:
    """只要「沪深主板 + 非 ST」：创业板 300/301、科创板 688/689 全部剔除。"""
    c = str(code or "").strip()
    if len(c) != 6 or not c.isdigit():
        return False
    if c.startswith(_CYB_PREFIX) or c.startswith(_KCB_PREFIX):
        return False
    if c[:2] not in ("60", "00"):
        return False
    nm = str(name or "").upper()
    return not any(w in nm for w in ("ST", "退"))


def board_top_up(code: str, n: int = 3):
    """板块内「沪深主板股」涨幅从高到低前 n 只（负涨幅也保留）。"""
    nm, members = _page_of(code)
    if not members:
        return nm, []
    quotes = _sina_quotes(list(members.keys()))
    rows = []
    for c, n0 in members.items():
        q = quotes.get(c) or {}
        name = q.get("name") or n0
        pct = q.get("pct")
        if pct is None:
            continue
        if not is_up_main(c, name):
            continue
        rows.append({"code": c, "name": name, "pct": round(float(pct), 2),
                     "price": q.get("price", 0.0)})
    rows.sort(key=lambda r: -r["pct"])
    return nm, rows[:n]

# 内置板块名对照表（886xxx 概念 / 881xxx 行业）：省掉冷启动时逐个抓标题（约 30 秒）。
# 名字变了也不会错 —— 缓存 24 小时后会用磁盘探测值覆盖。
BUILTIN_BOARD_NAMES = {"881101": "种植业与林业", "881102": "养殖业", "881103": "农产品加工", "881104": "农业服务", "881105": "煤炭开采加工", "881106": "石油矿业开采", "881107": "油气开采及服务", "881108": "化学原料", "881109": "化学制品", "881110": "化工合成材料", "881111": "化工新材料", "881112": "钢铁", "881114": "金属新材料", "881115": "建筑材料", "881116": "建筑装饰", "881117": "通用设备", "881118": "专用设备", "881119": "仪器仪表", "881120": "电力设备", "881121": "半导体", "881122": "光学光电子", "881123": "其他电子", "881124": "消费电子", "881125": "汽车整车", "881126": "汽车零部件", "881127": "非汽车交运", "881128": "汽车服务及其他", "881129": "通信设备", "881130": "计算机设备", "881131": "白色家电", "881132": "黑色家电", "881133": "饮料制造", "881134": "食品加工制造", "881135": "纺织制造", "881136": "服装家纺", "881137": "造纸", "881138": "包装印刷", "881139": "家居用品", "881140": "化学制药", "881141": "中药", "881142": "生物制品", "881143": "医药商业", "881144": "医疗器械", "881145": "电力", "881146": "燃气", "881147": "环保工程", "881148": "港口航运", "881149": "公路铁路运输", "881150": "公交", "881151": "机场航运", "881152": "物流", "881153": "房地产", "881154": "园区开发", "881155": "银行", "881156": "保险", "881157": "证券", "881158": "零售", "881159": "贸易", "881160": "旅游及酒店", "881161": "酒店及餐饮", "881162": "通信服务", "881163": "计算机应用", "881164": "文化传媒", "881165": "综合", "881166": "军工装备", "881167": "非金属材料", "881168": "工业金属", "881169": "贵金属", "881170": "小金属", "881171": "自动化设备", "881172": "电子化学品", "881173": "小家电", "881174": "厨卫电器", "881175": "医疗服务", "881176": "房地产服务", "881177": "互联网电商", "881178": "教育", "881179": "其他社会服务", "881180": "石油加工贸易", "881181": "环境治理", "881182": "美容护理", "881263": "农化制品", "881264": "化学纤维", "881265": "塑料制品", "881266": "橡胶制品", "881267": "能源金属", "881268": "工程机械", "881269": "轨交设备", "881270": "元件", "881271": "IT服务", "881272": "软件开发", "881273": "白酒", "881274": "影视院线", "881275": "游戏", "881276": "军工电子", "881277": "电机", "881278": "电网设备", "881279": "光伏设备", "881280": "风电设备", "881281": "电池", "881282": "其他电源设备", "881283": "多元金融", "881284": "环保设备", "886000": "一体化压铸", "886001": "高压快充", "886002": "机器视觉", "886003": "钒电池", "886004": "虚拟电厂", "886005": "生物质能发电", "886006": "钙钛矿电池", "886007": "TOPCON电池", "886008": "减速器", "886009": "先进封装", "886010": "空气能热泵", "886011": "光热发电", "886012": "宠物经济", "886013": "信创", "886014": "世界杯", "886015": "创新药", "886016": "供销社", "886017": "Web3.0", "886018": "高压氧舱", "886019": "AIGC概念", "886020": "PET铜箔", "886021": "国企改革", "886022": "抗原检测", "886023": "数据确权", "886024": "抗病毒面料", "886025": "熊去氧胆酸", "886026": "POE胶膜", "886027": "新冠特效药", "886028": "血氧仪", "886029": "蒙脱石散", "886030": "成飞概念", "886031": "ChatGPT概念", "886032": "固态电池", "886033": "共封装光学", "886034": "数字水印", "886035": "毫米波雷达", "886036": "时空大数据", "886037": "6G概念", "886038": "超导概念", "886039": "ERP概念", "886040": "MLOps概念", "886041": "数据要素", "886042": "存储芯片", "886043": "太赫兹", "886044": "液冷服务器", "886045": "同花顺中特估100", "886046": "MR", "886047": "脑机接口", "886048": "英伟达概念", "886049": "空间计算", "886050": "算力租赁", "886051": "减肥药", "886052": "核污染防治", "886053": "BC电池", "886054": "光刻机", "886055": "星闪概念", "886056": "阿尔茨海默概念", "886057": "新型工业化", "886058": "华为昇腾", "886059": "智能座舱", "886060": "短剧游戏", "886061": "长安汽车概念", "886062": "多模态AI", "886063": "PEEK材料", "886064": "小米汽车", "886065": "可控核聚变", "886066": "飞行汽车", "886067": "低空经济", "886068": "AI视频", "886069": "人形机器人", "886070": "AI手机", "886071": "AI PC", "886072": "高股息精选", "886073": "铜缆高速连接", "886074": "AI语料", "886075": "同花顺出海50", "886076": "军工信息化", "886077": "合成生物", "886078": "商业航天", "886079": "2024中报预增", "886080": "财税数字化", "886081": "维生素", "886082": "同花顺果指数", "886083": "巴黎奥运会概念", "886084": "光纤概念", "886085": "AI眼镜", "886086": "西部大开发", "886087": "房屋检测", "886088": "2024三季报预增", "886089": "回购增持再贷款概念", "886090": "智谱AI", "886091": "华为手机", "886093": "华为数字能源", "886094": "华为盘古", "886095": "IP经济", "886096": "同花顺新质50", "886097": "2024年报预增", "886098": "小红书概念", "886099": "AI智能体", "886100": "DeepSeek概念", "886101": "兵装重组概念", "886102": "中国AI 50", "886103": "2025一季报预增", "886104": "2025中报预增", "886105": "雅下水电概念", "886106": "2025三季报预增", "886107": "2025年报预增", "886108": "AI应用", "886109": "2026一季报预增", "886110": "2026中报预增", "886111": "玻璃基板", "886112": "MLCC概念", "886113": "2026三季报预增"}

def boards_top_up(codes, n: int = 3, workers: int = 8):
    """批量版：一次给多个板块算出「沪深主板股」涨幅从高到低前 n 只（负涨幅也保留）。

    关键优化：所有板块的成分股合并成一次批量报价请求（新浪 60 只/包、6 路并发），
    不再每个板块各发一次。30 个板块从 30 次请求降到 2~3 次。
    """
    codes = [str(c) for c in dict.fromkeys(codes or []) if c]
    if not codes:
        return {}
    _load_pages()
    pages = {}
    miss = [c for c in codes if not (_PAGE.get(c) and time.time() - _PAGE[c][0] < _PAGE_TTL)]
    for c in codes:
        hit = _PAGE.get(c)
        if hit and time.time() - hit[0] < _PAGE_TTL:
            pages[c] = (hit[1], hit[2])
    if miss:
        def one(c):
            try:
                return c, _page_of(c)
            except Exception:
                return c, ("", {})
        try:
            with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
                for c, got in ex.map(one, miss):
                    pages[c] = got
        except Exception:
            pass
        try:
            _save_pages()
        except Exception:
            pass

    # 合并所有成分代码，一次性批量报价
    all_codes = set()
    for _nm, mem in pages.values():
        all_codes.update(mem.keys())
    quotes = _sina_quotes(sorted(all_codes)) if all_codes else {}

    out = {}
    for c in codes:
        nm, mem = pages.get(c, ("", {}))
        rows = []
        for code, n0 in mem.items():
            q = quotes.get(code) or {}
            name = q.get("name") or n0
            pct = q.get("pct")
            if pct is None:
                continue
            if not is_up_main(code, name):
                continue
            rows.append({"code": code, "name": name, "pct": round(float(pct), 2),
                         "price": q.get("price", 0.0)})
        rows.sort(key=lambda r: -r["pct"])
        out[c] = (nm, rows[:n])
    return out
