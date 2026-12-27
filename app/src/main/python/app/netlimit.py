# -*- coding: utf-8 -*-
"""按域名限流 + 抖动退避 + 单飞（纯标准库，不碰代理）。

背景：东财 / 新浪在手机公共出口 IP 上很容易 429 / 403。原来的重试是
`sleep(0.6*(i+1))` 线性退避，6 个并发线程会同时重试 → 越限越限。

这里三件事治它：
1. 令牌桶：每个 host 一个桶，速率满了就阻塞排队，绝不并发打爆；
2. 抖动退避：指数退避 × 随机抖动；遇 429/403 读 Retry-After 并给该 host 冷却；
3. 单飞：同一 key 的并发请求只发一次，其余等同一个结果。
"""
from __future__ import annotations

import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# (匹配的 host 前缀, 令牌/秒, 桶容量)
_RULES = (
    (("push2.eastmoney.com", "push2his.eastmoney.com"), 4.0, 8),
    # 同花顺板块详情页（q.）有反爬：速率压低、桶也小，宁可慢也别触发封禁
    (("q.10jqka.com.cn",), 0.8, 2),
    # 行情/资讯子域没被拦，可以正常速度跑
    (("d.10jqka.com.cn", "news.10jqka.com.cn", "basic.10jqka.com.cn"), 16.0, 16),
    (("datacenter-web.eastmoney.com", "datacenter.eastmoney.com"), 4.0, 4),
    (("fund.eastmoney.com", "fundsuggest.eastmoney.com", "api.fund.eastmoney.com"), 2.0, 4),
    (("hq.sinajs.cn", "vip.stock.finance.sina.com.cn", "hq.sinajs.com"), 4.5, 10),
    (("feeds.a.dj.com", "www.gstatic.com"), 1.0, 2),
)
_DEFAULT = (3.0, 6)

# ── 浏览器伪装：轮换 UA + 补齐常用请求头，降低被判定为爬虫的概率 ──
UAS = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 13; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/121.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36 Edg/122.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/17.2 Safari/605.1.15",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/17.2 Mobile/15E148 Safari/604.1",
)
_UA_LOCK = threading.Lock()
_UA_INDEX = [0]


def ua() -> str:
    """轮换取一个浏览器 UA（同一个进程内均匀轮换，避免单 UA 被计数）。"""
    with _UA_LOCK:
        v = UAS[_UA_INDEX[0] % len(UAS)]
        _UA_INDEX[0] += 1
    return v


def headers(url: str, referer: str = "", extra: dict | None = None) -> dict:
    """伪装浏览器的默认请求头：UA 轮换 + Accept 全家桶 + Referer。

    Referer 不传就按域名自动推一个同站页面，缺 Referer 是最常见的拦截面。
    """
    host = _host(url)
    if not referer:
        if "10jqka" in host:
            referer = "https://q.10jqka.com.cn/"
        elif "eastmoney" in host:
            referer = "https://data.eastmoney.com/"
        elif "sina" in host:
            referer = "https://finance.sina.com.cn/"
        elif "cls.cn" in host:
            referer = "https://www.cls.cn/telegraph"
        else:
            referer = "https://www.baidu.com/"
    h = {
        "User-Agent": ua(),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
                  "image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate",
        "Referer": referer,
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
    }
    if extra:
        h.update(extra)
    return h


_lock = threading.Lock()
_buckets: dict[str, "_Bucket"] = {}
_cooldown: dict[str, float] = {}


class _Bucket:
    """经典令牌桶：不足就睡，不会无限速猛打。"""

    def __init__(self, rate: float, burst: int):
        self.rate = float(rate)
        self.burst = float(burst)
        self.tokens = float(burst)
        self.ts = time.time()
        self.lock = threading.Lock()

    def take(self, n: int = 1, timeout: float = 20.0) -> bool:
        deadline = time.time() + timeout
        while True:
            with self.lock:
                now = time.time()
                self.tokens = min(self.burst, self.tokens + (now - self.ts) * self.rate)
                self.ts = now
                if self.tokens >= n:
                    self.tokens -= n
                    return True
                need = (n - self.tokens) / self.rate
            if time.time() + need > deadline:
                return False
            time.sleep(min(need, 0.25))


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _rule_for(host: str):
    for prefixes, rate, burst in _RULES:
        for p in prefixes:
            if host == p or host.endswith("." + p):
                return rate, burst
    return _DEFAULT


def _bucket(host: str) -> _Bucket:
    with _lock:
        b = _buckets.get(host)
        if b is None:
            rate, burst = _rule_for(host)
            b = _Bucket(rate, burst)
            _buckets[host] = b
        return b


def cool_down(host: str, secs: float) -> None:
    with _lock:
        _cooldown[host] = max(_cooldown.get(host, 0.0), time.time() + max(0.0, secs))


def _cooldown_left(host: str) -> float:
    with _lock:
        return max(0.0, _cooldown.get(host, 0.0) - time.time())


def _backoff(i: int) -> float:
    base = min(8.0, 0.5 * (2 ** i))
    return base * random.uniform(0.6, 1.4)


def call(fn, url: str, retries: int = 2, timeout: float = 20.0):
    """限流 + 退避地执行一次取数。fn 自己负责真正的 urlopen。

    429 / 403 会给该 host 打冷却，后续请求自动让路，避免火上浇油。
    """
    host = _host(url)
    last: BaseException | None = None
    for i in range(retries + 1):
        left = _cooldown_left(host)
        if left > 0:
            time.sleep(min(left, 8.0))
        _bucket(host).take(1, timeout=timeout)
        try:
            return fn()
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (429, 403):
                ra = ""
                try:
                    ra = (exc.headers.get("Retry-After") or "").strip() if exc.headers else ""
                except Exception:
                    ra = ""
                wait = float(ra) if ra.isdigit() else min(60.0, 3.0 * (2 ** i))
                cool_down(host, wait)
                time.sleep(min(wait, 5.0) + random.uniform(0, 0.5))
            elif exc.code >= 500:
                cool_down(host, 2.0)
                time.sleep(_backoff(i))
            else:
                raise                      # 4xx（非限流）不重试，直接抛给调用方
        except Exception as exc:           # 网络抖动 / 超时
            last = exc
            time.sleep(_backoff(i))
    if last is not None:
        raise last
    raise RuntimeError("netlimit: 未执行")


_inflight: dict[str, dict] = {}
_inflight_lock = threading.Lock()


def singleflight(key: str, fn, wait: float = 40.0):
    """同一 key 并发只跑一次，其余线程等同一份结果。"""
    with _inflight_lock:
        slot = _inflight.get(key)
        owner = slot is None
        if owner:
            slot = {"ev": threading.Event(), "val": None, "err": None}
            _inflight[key] = slot
    if owner:
        try:
            slot["val"] = fn()
        except BaseException as exc:      # 交给所有等待者
            slot["err"] = exc
        finally:
            with _inflight_lock:
                _inflight.pop(key, None)
            slot["ev"].set()
        if slot["err"] is not None:
            raise slot["err"]
        return slot["val"]
    slot["ev"].wait(wait)
    if slot["err"] is not None:
        raise slot["err"]
    return slot["val"]


def get_text(url: str, encoding: str = "utf-8", referer: str = "",
             retries: int = 2, timeout: float = 15.0, extra: dict | None = None) -> str:
    """伪装浏览器 + 限流 + 解压，一次拿到文本。

    带了 Accept-Encoding: gzip，所以必须在这里解压；
    编码顺序先试传入的，再回退 utf-8 / gbk / gb18030。
    """
    import gzip as _gzip

    def _fetch() -> bytes:
        req = urllib.request.Request(url, headers=headers(url, referer=referer, extra=extra))
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            enc = (resp.headers.get("Content-Encoding") or "").lower()
            if "gzip" in enc or raw[:2] == b"\x1f\x8b":
                try:
                    raw = _gzip.decompress(raw)
                except Exception:
                    pass
            return raw

    raw = call(_fetch, url, retries=retries, timeout=timeout)
    for enc in (encoding, "utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "replace")
