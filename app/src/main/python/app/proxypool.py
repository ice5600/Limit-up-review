"""免费代理池：开页即检，池子坏了自动换源重拉。纯标准库。

三条设计约束（对应"每次打开如果代理池无法使用自动获取新的代理池链接"）：
1. SOURCES 是可轮换的免费代理明文列表源。一个源拿不到就换下一个，绝不因为某个源挂了就放弃。
2. 池子落盘到 data/proxies.json，带 ts / source / alive。TTL 内直接复用，过期或 alive 为空就重拉。
3. 验证 canary 直接用真正要抓的华尔街 RSS：能连上 gstatic 但抓不到 RSS 的代理对本项目无意义。
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
POOL_PATH = DATA_DIR / "proxies.json"
TTL = 20 * 60          # 池子有效期 20 分钟
MIN_ALIVE = 1          # 低于这个数就当池子不可用
SOURCE_LIMIT = 8       # 每次最多试几个源（够用就停）
POOL_SIZE = 10         # 池子里默认留 10 个能用的（按延迟从低到高）
CANDIDATE_CAP = 600    # 单次最多验证多少个候选（开 App 时不能拖太久）
CHECK_WORKERS = 48
CHECK_TIMEOUT = 3.0

# 免费代理明文列表源（按稳定性排序，轮换使用）
SOURCES = [
    # ── 已验活列表（每小时/每 30 分钟自动复检，按速度排序，命中率远高于盲爬）──
    ("monosans/http", "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt"),
    ("proxmint/http", "https://raw.githubusercontent.com/proxmint/free-proxy-list/main/proxies/http.txt"),
    ("proxmint/https", "https://raw.githubusercontent.com/proxmint/free-proxy-list/main/proxies/https.txt"),
    ("proxmint/elite", "https://raw.githubusercontent.com/proxmint/free-proxy-list/main/proxies/elite.txt"),
    ("maximilianfeix/http", "https://raw.githubusercontent.com/maximilianfeix/free-proxy-list/main/http.txt"),
    ("maximilianfeix/https", "https://raw.githubusercontent.com/maximilianfeix/free-proxy-list/main/https.txt"),
    ("proxy-scraper.de/http", "https://proxy-scraper.de/http.txt"),
    ("ShadowwwGod/http", "https://raw.githubusercontent.com/ShadowwwGod/free-proxy-list/main/proxies/http.txt"),
    ("ShadowwwGod/https", "https://raw.githubusercontent.com/ShadowwwGod/free-proxy-list/main/proxies/https.txt"),
    ("proxyscrape-gh/http", "https://cdn.jsdelivr.net/gh/proxyscrape/free-proxy-list@main/proxies/protocols/http/data.txt"),
    ("proxyscrape-gh/https", "https://cdn.jsdelivr.net/gh/proxyscrape/free-proxy-list@main/proxies/protocols/https/data.txt"),
    # ── 免 key 的实时 API ──
    ("hproxy/api", "https://hproxy.com/api/proxy-list?protocol=http,https&format=txt&limit=1000"),
    ("proxyscrape/v4-https", "https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&protocol=https&proxy_format=ipport&format=text&timeout=10000"),
    ("proxyscrape/v4-http", "https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&protocol=http&proxy_format=ipport&format=text&timeout=10000"),
    ("proxyscrape/v2", "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=10000&country=all"),
    # ── 大列表盲爬（命中率低，但基数大，兜底用）──
    ("proxifly/http", "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/http/data.txt"),
    ("TheSpeedX/http", "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt"),
    ("TheSpeedX/https", "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/https.txt"),
    ("clarketm/raw", "https://raw.githubusercontent.com/clarketm/proxy-list/master/proxy-list-raw.txt"),
    ("jetkai/http", "https://raw.githubusercontent.com/jetkai/proxy-list/main/online-proxies/txt/proxies-http.txt"),
    ("sunny9577/http", "https://raw.githubusercontent.com/sunny9577/proxy-scraper/master/proxies.txt"),
    ("mmpx12/http", "https://raw.githubusercontent.com/mmpx12/proxy-list/master/http.txt"),
    ("vakhov/http", "https://raw.githubusercontent.com/vakhov/fresh-proxy-list/master/http.txt"),
    ("prxchk/http", "https://raw.githubusercontent.com/prxchk/proxy-list/main/http.txt"),
    ("zloi-user/http", "https://raw.githubusercontent.com/zloi-user/hideip.me/main/http.txt"),
    ("ShiftyTR/http", "https://raw.githubusercontent.com/ShiftyTR/Proxy-List/master/http.txt"),
    ("roosterkid/https", "https://raw.githubusercontent.com/roosterkid/openproxylist/main/HTTPS_RAW.txt"),
]

# 验证 canary：本来就是我们要抓的源，代理连得上它就一定有用
CANARY = "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"
CANARY_FALLBACK = "http://www.gstatic.com/generate_204"

_IPPORT = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3}):(\d{2,5})(?![\d.])")
_lock = threading.RLock()
_cache: dict = {"ts": 0.0, "alive": [], "source": "", "checked": 0, "found": 0, "errors": []}
_lat: dict[str, int] = {}        # proxy -> 毫秒
_dead: dict[str, float] = {}     # 用失败的代理：立刻踢出池子，10 分钟不再用
_DEAD_TTL = 600.0


# ---------------- 基础 IO ----------------
def _headers(extra: dict | None = None) -> dict:
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "identity"}
    if extra:
        h.update(extra)
    return h


def _get(url: str, timeout: float = 8.0, proxy: str | None = None, read: int = 0) -> bytes:
    """read>0 时只读前 read 字节，省时间。"""
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": "http://" + proxy, "https": "http://" + proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))  # 显式不走系统代理
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers=_headers())
    with opener.open(req, timeout=timeout) as resp:
        return resp.read(read) if read else resp.read()


# ---------------- 池子落盘 ----------------
def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def load_state() -> dict:
    try:
        raw = json.loads(POOL_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            raw.setdefault("alive", [])
            raw.setdefault("ts", 0)
            return raw
    except Exception:
        pass
    return {"ts": 0, "alive": [], "source": "", "checked": 0, "found": 0, "errors": [], "updated_at": ""}


def save_state(state: dict) -> None:
    try:
        POOL_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = POOL_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(POOL_PATH)
    except Exception:
        pass


def _state_age(state: dict) -> float:
    try:
        return max(0.0, time.time() - float(state.get("ts") or 0))
    except Exception:
        return 1e9


# ---------------- 抓源 / 解析 / 验证 ----------------
def parse_proxies(text: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for m in _IPPORT.finditer(text or ""):
        ip, port = m.group(1), m.group(2)
        parts = ip.split(".")
        if any(int(p) > 255 for p in parts) or ip.startswith(("0.", "10.", "192.168.", "127.")):
            continue
        if parts[0] == "172" and 16 <= int(parts[1]) <= 31:
            continue
        p = int(port)
        if not (1 <= p <= 65535):
            continue
        key = f"{ip}:{p}"
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def fetch_source(name: str, url: str, timeout: float = 8.0) -> list[str]:
    try:
        raw = _get(url, timeout=timeout)
    except Exception:
        return []
    try:
        text = raw.decode("utf-8", "replace")
    except Exception:
        return []
    return parse_proxies(text)


def check_one(proxy: str) -> str | None:
    for target in (CANARY, CANARY_FALLBACK):
        try:
            chunk = _get(target, timeout=CHECK_TIMEOUT, proxy=proxy, read=256)
            if chunk:
                return proxy
        except Exception:
            continue
    return None


def _timed_check(proxy: str):
    """验证 + 记延迟：返回 (proxy, 毫秒)；不通返回 (proxy, None)。

    池子按这个延迟从小到大排，取最快的那 10 个。
    """
    for target in (CANARY, CANARY_FALLBACK):
        t0 = time.time()
        try:
            chunk = _get(target, timeout=CHECK_TIMEOUT, proxy=proxy, read=256)
            if chunk:
                return proxy, int((time.time() - t0) * 1000)
        except Exception:
            continue
    return proxy, None


def validate(cands: list[str], workers: int = CHECK_WORKERS, budget: float = 18.0,
             want: int = POOL_SIZE) -> list[str]:
    """并发验证并按延迟排序，只留最快的 want 个。

    以前验完就按发现顺序留前几条 —— 那等于随机挑。现在每条都测了响应时间，
    池子里装的是当前最快的一批。
    """
    if not cands:
        return []
    from . import parallel

    import random as _random
    pool = list(dict.fromkeys(cands))
    _random.shuffle(pool)
    picked = pool[:max(1, min(len(pool), CANDIDATE_CAP))]
    results = parallel.run_all(_timed_check, picked,
                               workers=min(workers, len(picked)) or 1,
                               budget=max(4.0, budget),
                               timeout=max(2.0, min(6.0, budget / 2)))
    good: list[tuple[str, int]] = []
    seen: set[str] = set()
    for res in results:
        if not res:
            continue
        proxy, ms = res
        if ms is None or proxy in seen:
            continue
        seen.add(proxy)
        good.append((proxy, ms))
    good.sort(key=lambda x: x[1])          # 延迟从低到高
    with _lock:
        for proxy, ms in good:
            _lat[proxy] = ms
    return [p for p, _ms in good[:want]]


def latency_of(proxy: str) -> int:
    return int(_lat.get(proxy) or 0)


def owned() -> list[str]:
    """用户自备的代理（config.proxies）：持久、优先使用，不参与抓取和淘汰。"""
    try:
        from . import config as _cfg
        raw = str((_cfg.load() or {}).get("proxies") or "")
    except Exception:
        return []
    out: list[str] = []
    for line in raw.replace(",", "\n").splitlines():
        v = line.strip()
        if v and ":" in v and v not in out:
            out.append(v)
    return out


def refresh(force: bool = True, min_alive: int = MIN_ALIVE, max_sources: int = SOURCE_LIMIT) -> dict:
    """换源重拉代理池。返回新的 state。"""
    with _lock:
        cands: list[str] = []
        used: list[str] = []
        errors: list[str] = []
        found = 0
        try:
            order = SOURCES[int(load_state().get("cursor") or 0) % max(1, len(SOURCES)):] + \
                SOURCES[:int(load_state().get("cursor") or 0) % max(1, len(SOURCES))]
            for name, url in order[:max_sources]:
                got = fetch_source(name, url)
                if not got:
                    errors.append(f"{name}: 源无数据/不可达")
                    continue
                used.append(name)
                found += len(got)
                for p in got:
                    if p not in cands:
                        cands.append(p)
                if len(cands) >= CANDIDATE_CAP:
                    break
            alive = validate(cands[:CANDIDATE_CAP], want=POOL_SIZE)
            if not alive:
                # 一轮没验出可用的，换后面的源再来一轮
                for name, url in order[max_sources:]:
                    got = fetch_source(name, url)
                    if not got:
                        errors.append(f"{name}: 源无数据/不可达")
                        continue
                    used.append(name)
                    found += len(got)
                    fresh = [p for p in got if p not in cands]
                    cands.extend(fresh)
                    alive = validate(fresh[:CANDIDATE_CAP], want=POOL_SIZE)
                    if alive:
                        break
        except Exception as exc:
            alive = []
            errors.append(f"refresh 异常: {exc}")
        state = {
            "ts": time.time(),
            "cursor": (int(load_state().get("cursor") or 0) + len(used or [1])) % max(1, len(SOURCES)),
            "updated_at": _now_iso(),
            "alive": alive,
            "source": "+".join(used) if used else "",
            "checked": len(cands[:CANDIDATE_CAP]),
            "found": found,
            "errors": errors[-4:],
            "ttl": TTL,
        }
        _cache.update(state)
        save_state(state)
        return state


def ensure(force: bool = False, ttl: int = TTL, min_alive: int = MIN_ALIVE) -> dict:
    """开页/取数前调用：池子还能用就复用，不可用就自动换源重拉。"""
    with _lock:
        state = load_state()
        alive = [p for p in (state.get("alive") or []) if p]
        stale = _state_age(state) > ttl
        if force or stale or len(alive) < min_alive:
            state = refresh(force=True, min_alive=min_alive)
            alive = state.get("alive") or []
            if not alive and not force:
                # 重拉也没验出可用（境外源被封等），保留旧列表兜底，别把池子清空
                old = load_state().get("alive") or []
                if old:
                    state.update({"alive": old, "errors": (state.get("errors") or []) + ["本轮验证 0 可用，沿用旧列表"]})
        state["usable"] = len(state.get("alive") or []) >= min_alive
        state["age"] = round(_state_age(state))
        return state


def pick(limit: int = 5) -> list[str]:
    state = ensure()
    return list(state.get("alive") or [])[:limit]


def _mark_dead(proxy: str) -> None:
    """某个代理用失败了：立刻从池子里踢掉，并记 10 分钟黑名单。"""
    with _lock:
        _dead[proxy] = time.time()
        st = load_state()
        alive = [p for p in (st.get("alive") or []) if p != proxy]
        if len(alive) != len(st.get("alive") or []):
            st["alive"] = alive
            save_state(st)
            _cache["alive"] = alive


def _is_dead(proxy: str) -> bool:
    ts = _dead.get(proxy)
    return bool(ts and time.time() - ts < _DEAD_TTL)


def get(url: str, timeout: float = 12.0, retries: int = 2, use_proxy: bool = True) -> tuple[bytes, dict]:
    """先直连，直连失败再用代理池（池子坏了会自动换源）。返回 (body, meta)。

    代理是「用坏就换」：某个代理这次没连上，立刻踢出池子换下一个，
    不会再傻等到 ETTL 过期；池子被踢空了会自动重新抓取验活。
    """
    meta = {"url": url, "via": "direct", "proxy": "", "tries": 0}
    last = None
    for i in range(retries):
        meta["tries"] = i + 1
        try:
            body = _get(url, timeout=timeout)
            if body:
                return body, meta
        except Exception as exc:
            last = exc
        time.sleep(0.4 * (i + 1))
    if not use_proxy:
        raise RuntimeError(f"直连失败: {last}")

    budget_end = time.time() + min(24.0, max(8.0, timeout * 1.5))
    for attempt in range(2):
        proxies = [p for p in pick(POOL_SIZE) if not _is_dead(p)]
        if not proxies:
            ensure(force=True)          # 池子空/全坏 → 重新抓取验活
            proxies = [p for p in pick(POOL_SIZE) if not _is_dead(p)]
        if not proxies:
            raise RuntimeError(f"直连与代理均失败: {last}")
        for proxy in proxies:
            if time.time() > budget_end:
                break
            meta["tries"] += 1
            try:
                body = _get(url, timeout=min(6.0, timeout), proxy=proxy)
                if body:
                    meta.update({"via": "proxy", "proxy": _mask(proxy),
                                 "latency": latency_of(proxy)})
                    return body, meta
            except Exception as exc:
                last = exc
                _mark_dead(proxy)       # 立刻降级，换下一个
                continue
    raise RuntimeError(f"直连与代理均失败: {last}")


def _mask(proxy: str) -> str:
    ip, _, port = (proxy or "").partition(":")
    parts = ip.split(".")
    if len(parts) == 4:
        return f"{parts[0]}.{parts[1]}.***.***:{port}"
    return proxy


def status() -> dict:
    state = load_state()
    alive = state.get("alive") or []
    return {
        "ok": True,
        "alive": len(alive),
        "usable": len(alive) >= MIN_ALIVE,
        "source": state.get("source") or "",
        "updated_at": state.get("updated_at") or "",
        "age": round(_state_age(state)),
        "ttl": TTL,
        "checked": state.get("checked") or 0,
        "found": state.get("found") or 0,
        "errors": state.get("errors") or [],
        "sample": [_mask(p) for p in alive[:3]],
        "pool": [{"proxy": _mask(p), "ms": latency_of(p)} for p in alive],
        "pool_size": POOL_SIZE,
        "sources": [{"name": n, "url": u} for n, u in SOURCES],
    }
