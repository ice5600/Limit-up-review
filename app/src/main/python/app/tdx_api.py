# -*- coding: utf-8 -*-
"""通达信概念板块（block_gn.dat）：板块名与成分股直接来自通达信服务器。

· 板块清单 / 成分股：通达信行情协议取 block_gn.dat（269 个板块，实测可用）
· 实时涨跌幅：成分股批量报价（6 路并发 + 12 秒缓存），板块涨幅取成分等权平均
通达信的实时报价端口（quotes）在这台机器上不可达，所以报价走能通的那条通道，
板块划分和成分完全按通达信。接口挂了就返回空，不抛异常。
"""
from __future__ import annotations

import json
import socket
import struct
import threading
import time
import zlib

from .tdx import _is_hs, _page_of, _sina_quotes, industry_codes

# 通达信行情主站（实测可连的两台排前面，连不上自动换）
HQ_HOSTS = [("180.153.18.170", 7709), ("124.71.187.122", 7709),
            ("119.147.212.81", 7709), ("218.108.98.244", 7709)]

CONCEPT_RANGE_CODES = (886000, 886140)
BLOCK_FILE = "block_gn.dat"
BLOCK_TTL = 6 * 3600.0        # 板块文件 6 小时拉一次
BOARD_TTL = 8.0               # 排名结果 8 秒（盘中前端 15 秒一轮）

# 这些不是「概念」，是属性/风格板块，混进涨幅榜没意义
SKIP_BLOCKS = ("通达信88", "ST板块", "次新股", "含H股", "含B股", "含GDR",
               "含可转债", "预高送转", "送转潜力", "即将解禁", "近已解禁",
               "融资融券", "专精特新", "股份回购", "员工持股", "高送转",
               "破净股", "低价股", "高价股", "绩优股", "亏损股", "微盘股")

_LOCK = threading.Lock()
_BLOCK: dict[str, tuple[float, list]] = {}
_BOARD: dict[str, tuple[float, list]] = {}
_STATE = {"host": "", "err": "", "at": ""}
_PCTS = {"rows": {}, "ts": 0.0}


class _Conn(object):
    """最小通达信协议客户端：连上 -> 请求 -> 收 16 字节头 + 包体。"""

    def __init__(self, timeout=8.0):
        self.sock = None
        self.timeout = timeout

    def connect(self):
        for host, port in HQ_HOSTS:
            try:
                s = socket.create_connection((host, port), self.timeout)
                s.settimeout(self.timeout)
                self.sock = s
                _STATE["host"] = "%s:%d" % (host, port)
                return True
            except Exception:
                continue
        return False

    def close(self):
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass
        self.sock = None

    def call(self, pkg):
        self.sock.sendall(bytes(pkg))
        head = b""
        while len(head) < 0x10:
            chunk = self.sock.recv(0x10 - len(head))
            if not chunk:
                raise IOError("通达信连接被关闭")
            head += chunk
        _, _, _, zsize, usize = struct.unpack("<IIIHH", head)
        body = b""
        while len(body) < zsize:
            chunk = self.sock.recv(zsize - len(body))
            if not chunk:
                break
            body += chunk
        if zsize != usize:
            body = zlib.decompress(body)
        return body

    def block_meta(self, name: str):
        pkg = bytearray.fromhex("0C 39 18 69 00 01 2A 00 2A 00 C5 02")
        pkg.extend(struct.pack("<{}s".format(0x2A - 2), name.encode("utf-8")))
        return struct.unpack("<I", self.call(pkg)[:4])[0]

    def block_chunk(self, name: str, start: int, size: int):
        pkg = bytearray.fromhex("0c 37 18 6a 00 01 6e 00 6e 00 b9 06")
        pkg.extend(struct.pack("<II{}s".format(0x6E - 10), start, size,
                               name.encode("utf-8")))
        return self.call(pkg)[4:]


def _parse_blocks(data: bytes):
    pos = 384
    if len(data) < pos + 2:
        return []
    (num,) = struct.unpack("<H", data[pos:pos + 2])
    pos += 2
    out = []
    for _ in range(num):
        raw = data[pos:pos + 9]
        pos += 9
        name = raw.decode("gbk", "ignore").rstrip("\x00")
        cnt, btype = struct.unpack("<HH", data[pos:pos + 4])
        pos += 4
        begin = pos
        codes = []
        for _ in range(cnt):
            c = data[pos:pos + 7].decode("utf-8", "ignore").rstrip("\x00")
            pos += 7
            codes.append(c)
        if name:
            out.append({"name": name, "type": btype,
                        "codes": [c for c in codes if _is_hs(c)]})
        pos = begin + 2800
    return out


def _disk():
    try:
        from . import config
        return config.DATA_DIR / "tdx_block_gn.json"
    except Exception:
        return None


def blocks(force: bool = False):
    """通达信概念板块清单（板块名 + 沪深成分股），磁盘缓存 6 小时。"""
    now = time.time()
    hit = _BLOCK.get("gn")
    if hit and not force and now - hit[0] < BLOCK_TTL:
        return hit[1]
    p = _disk()
    if not force and p and p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8")) or {}
            if now - float(d.get("ts") or 0) < BLOCK_TTL and d.get("blocks"):
                _BLOCK["gn"] = (float(d.get("ts") or 0), d["blocks"])
                return d["blocks"]
        except Exception:
            pass
    conn = _Conn()
    rows = []
    try:
        if conn.connect():
            size = conn.block_meta(BLOCK_FILE)
            data = bytearray()
            # 服务器每包给的是 60000 字节（不是请求的 30000），所以按实际收到的长度推进，
            # 否则各块互相重叠、板块名和成分全错位（之前 26 块拼出 148 万字节就是这个坑）。
            start = 0
            while start < size:
                part = conn.block_chunk(BLOCK_FILE, start, size)
                if not part:
                    break
                data.extend(part)
                start += len(part)
            rows = _parse_blocks(bytes(data))
            _STATE["at"] = time.strftime("%H:%M:%S")
    except Exception as exc:
        _STATE["err"] = "%s: %s" % (type(exc).__name__, str(exc)[:80])
    finally:
        conn.close()
    if rows:
        _BLOCK["gn"] = (now, rows)
        if p:
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps({"ts": now, "blocks": rows}, ensure_ascii=False),
                             encoding="utf-8")
            except Exception:
                pass
    return rows or (hit[1] if hit else [])


def _rank(rows, limit, top):
    rows = [r for r in rows if len(r.get("stocks") or []) >= 1]
    rows.sort(key=lambda x: -x["pct"])
    rows = rows[:max(limit, 1)]
    for i, r in enumerate(rows):
        r["rank"] = i + 1
        r["hot"] = (r.get("pct") or 0) > 0
        lead = (r["stocks"] or [{}])[0]
        r["leader"] = {"code": lead.get("code", ""), "name": lead.get("name", ""),
                       "pct": lead.get("pct")}
    return rows


def _pct_of(rows):
    return round(sum(r["pct"] for r in rows) / len(rows), 2) if rows else 0.0


def _boards_from_blocks(limit: int = 30, top: int = 3, skip_names=(),
                        skip_members: bool = False, force: bool = False):
    """概念板块兜底：d 域 realhead 不可用时，用通达信 block_gn.dat 的概念成分
    （TCP 取，6 小时缓存）+ 新浪批量行情算等权涨幅与领涨股。"""
    from .tdx import BUILTIN_BOARD_NAMES, _sina_quotes, is_up_main
    try:
        bl = blocks(force=False)      # 成分 6 小时缓存，force 不该重下 block_gn.dat
    except Exception:
        bl = []
    if not bl:
        return []
    skip = tuple(SKIP_BLOCKS) + tuple(skip_names or ())
    rows, codes_all = [], set()
    for b in bl:
        nm = str(b.get("name") or "")
        if not nm or any(k in nm for k in skip):
            continue
        cs = [c for c in (b.get("codes") or []) if _is_hs(c)]
        if not cs:
            continue
        rows.append((nm, cs))
        codes_all.update(cs)
    if not rows:
        return []
    quotes = _sina_quotes(sorted(codes_all)) or {}
    name2code = {v: k for k, v in BUILTIN_BOARD_NAMES.items()
                 if str(k).startswith("886")}
    out = []
    for nm, cs in rows:
        vals, stocks = [], []
        for c in cs:
            q = quotes.get(c)
            if not q:
                continue
            p = q.get("pct")
            if not isinstance(p, (int, float)):
                continue
            p = float(p)
            vals.append(p)
            if is_up_main(c, q.get("name") or ""):
                stocks.append({"code": c, "name": q.get("name") or "",
                               "pct": round(p, 2), "price": q.get("price", 0.0)})
        if not vals:
            continue
        stocks.sort(key=lambda r: -r["pct"])
        out.append({
            "name": nm,
            "code": name2code.get(nm) or ("gn:" + nm),
            "pct": round(sum(vals) / len(vals), 2),
            # 兜底时反正已经把全部成分的行情拉了一遍，领涨股顺手就出来了，
            # skip_members 也不必置空（否则后台「快速版」会把空领涨股给页面看）
            "stocks": stocks[:top],
            "src": "tdx",
            "count": len(cs),
        })
    if not out:
        return []
    out.sort(key=lambda x: -x["pct"])
    out = out[:max(limit, 1)]
    for i, r in enumerate(out):
        r["rank"] = i + 1
        r["hot"] = (r.get("pct") or 0) > 0
        lead = (r["stocks"] or [{}])[0]
        r["leader"] = {"code": lead.get("code", ""), "name": lead.get("name", ""),
                       "pct": lead.get("pct")}
    _BOARD["fast" if skip_members else "all"] = (time.time(), out)
    return out


def all_boards(limit: int = 30, top: int = 3, force: bool = False, skip_names=(), skip_members: bool = False):
    """板块涨幅榜：涨幅直接用官方板块指数（d 域 realhead 的 199112），和通达信显示一致。

    · 概念 886xxx + 行业 881xxx 一起排，187 个板块 32 路并发约 4 秒
    · 只对入榜的前 limit+6 个去取成分股，页面缓存 10 分钟
    · 成分股只要「上涨 + 沪深主板」，创业板 300/301、科创板 688/689、ST 全部剔除
    """
    now = time.time()
    hit = _BOARD.get("all") if not skip_members else _BOARD.get("fast")
    if hit and not force and now - hit[0] < BOARD_TTL:
        return hit[1][:max(limit, 1)]

    skip = tuple(SKIP_BLOCKS) + tuple(skip_names or ())

    # 1) 板块代码：优先用内置名字表的键（已知有效），没有才退回代码区间全扫
    codes = []
    try:
        from .tdx import BUILTIN_BOARD_NAMES
        codes = sorted(BUILTIN_BOARD_NAMES.keys())
    except Exception:
        codes = []
    if not codes:
        try:
            from .tdx import DEFAULT_INDUSTRY
            codes = [str(c) for c in range(*CONCEPT_RANGE_CODES)] + list(DEFAULT_INDUSTRY)
        except Exception:
            codes = []

    # 2) 官方涨跌幅：模块内缓存 12 秒，避免连续调用重复打 187 个请求
    global _PCTS
    if not force and _PCTS["rows"] and now - _PCTS["ts"] < 12.0:
        pcts = _PCTS["rows"]
    else:
        pcts = {}
        try:
            from . import tdx as _tdx0
            # d 域被封时别走 board_quotes（它只兜行业 881，白跑一趟还不知道是封了）；
            # 熔断期内直接当不可达，不再每轮都发一个 403 探测请求
            _dd = getattr(_tdx0, "_D_DEAD", None) or {}
            if _dd.get("until", 0) > time.time():
                pcts = {}
            elif _tdx0._d_reachable():
                from .tdx import board_quotes
                pcts = board_quotes(codes)
            else:
                _tdx0._D_DEAD["until"] = time.time() + 180.0
        except Exception:
            pcts = {}
        if pcts:
            _PCTS["rows"] = pcts
            _PCTS["ts"] = now
    # 概念（886xxx）没拿到 = d 域 realhead 不可用（403/限流）：
    # 用通达信 block_gn.dat 的概念成分 + 新浪批量行情兜底，别让概念板块整块变空
    if not pcts or sum(1 for c in pcts if str(c).startswith("886")) < 5:
        fb = _boards_from_blocks(limit, top, skip_names, skip_members, force=force)
        if fb:
            return fb
        return hit[1] if hit else []

    # 3) 名字并发批量预取（缓存命中就跳过），再按官方涨幅排序
    from concurrent.futures import ThreadPoolExecutor as _TP
    need_names = [c for c in pcts if c not in _NAME_CACHE]
    if need_names:
        try:
            with _TP(max_workers=16) as ex:
                list(ex.map(_name_cached, need_names))
        except Exception:
            pass
    ranked = []
    for code, got in pcts.items():
        pct = got[0] if isinstance(got, tuple) else got
        nm = _NAME_CACHE.get(code) or ""
        if not nm or any(k in nm for k in skip):
            continue
        ranked.append((code, nm, pct))
    ranked.sort(key=lambda x: -x[2])

    # 4) 只给入榜的这些取成分（多取 6 个备选，防止过滤后不足）
    head = ranked[: max(limit, 1) + 6]
    out = []
    tops = {}
    if skip_members:
        for code, nm, pct in head[:max(limit,1)]:
            out.append({"name": nm, "code": code, "pct": pct, "stocks": [],
                        "src": "tdx", "count": 0, "rank": len(out)+1,
                        "hot": pct > 0, "leader": None})
        _BOARD["fast"] = (now, out)
        return out
    # 批量：所有板块的成分合并成一次报价请求（原来是每个板块各发一次，很慢）
    try:
        from .tdx import boards_top_up
        got = boards_top_up([c for c, _n, _p in head], top)
        for code, (_nm, rows) in (got or {}).items():
            tops[code] = rows
    except Exception:
        tops = {}

    for code, nm, pct in head:
        out.append({"name": nm, "code": code, "pct": pct,
                    "stocks": tops.get(code) or [], "src": "tdx", "count": 0})
    if not out:
        return hit[1] if hit else []
    out = out[:max(limit, 1)]
    for i, r in enumerate(out):
        r["rank"] = i + 1
        r["hot"] = (r.get("pct") or 0) > 0
        lead = (r["stocks"] or [{}])[0]
        r["leader"] = {"code": lead.get("code", ""), "name": lead.get("name", ""),
                       "pct": lead.get("pct")}
    _BOARD["all"] = (now, out)
    return out


_NAME_CACHE: dict[str, str] = {}


def _name_cached(code: str) -> str:
    """板块名：内存缓存优先，miss 才去 basic 页面标题取（并写盘）。"""
    if code in _NAME_CACHE:
        return _NAME_CACHE[code]
    try:
        from .tdx import name_of
        nm = name_of(code) or ""
    except Exception:
        nm = ""
    if nm:
        _NAME_CACHE[code] = nm
    return nm


def industry_pcts():
    """行业板块（881xxx）的官方涨幅与 PE：{code: (name, pct, pe)}，给低估值窗口用。"""
    from .tdx import BUILTIN_BOARD_NAMES, DEFAULT_INDUSTRY, board_quotes
    now = time.time()
    if _PCTS["rows"] and now - _PCTS["ts"] < 12.0:
        rows = _PCTS["rows"]
    else:
        codes = sorted(BUILTIN_BOARD_NAMES.keys()) or list(DEFAULT_INDUSTRY)
        rows = board_quotes(codes)
        if rows:
            _PCTS["rows"] = rows
            _PCTS["ts"] = now
    out = {}
    for code, got in (rows or {}).items():
        if not str(code).startswith("881"):
            continue
        pct, pe = got if isinstance(got, tuple) else (got, None)
        nm = _NAME_CACHE.get(code) or _name_cached(code)
        if nm:
            out[code] = (nm, pct, pe)
    return out


def industry_boards(force: bool = False):
    """行业板块涨幅榜（只排行，不带成分），给低估值窗口筛 PE 用。"""
    pcts = industry_pcts()
    rows = [{"name": nm, "code": code, "pct": pct, "pe": pe, "stocks": [], "src": "ths"}
            for code, (nm, pct, pe) in pcts.items()]
    rows.sort(key=lambda x: -(x.get("pct") or -999))
    for i, r in enumerate(rows):
        r["rank"] = i + 1
        r["hot"] = (r.get("pct") or 0) > 0
    return rows


def board_top_up(code: str, n: int = 3):
    from .tdx import board_top_up as _f
    return _f(code, n)


def state():
    return {"host": _STATE.get("host", ""), "err": _STATE.get("err", ""),
            "at": _STATE.get("at", ""),
            "blocks": len(_BLOCK.get("gn", (0, []))[1] or [])}


def clear():
    _BLOCK.clear()
    _BOARD.clear()
