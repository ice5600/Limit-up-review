# -*- coding: utf-8 -*-
"""外语快讯翻中文：多端点轮询 + 代理兜底，抓到手就翻、翻完落库不重复翻。

要翻的是「一切非中文」：英/日/韩/俄/阿/泰/越文都算，不只英文。
端点都是公开免费接口，任何一个挂了自动跳下一个；谷歌直连不通时走代理池。
"""
from __future__ import annotations

import hashlib
import json
import queue
import re
import threading
import time
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122 Mobile Safari/537.36")
GTX = ("https://translate.googleapis.com/translate_a/single"
       "?client=gtx&sl=auto&tl=zh-CN&dt=t&q=%s")
GTX_ALT = ("https://translate.google.com/translate_a/single"
           "?client=gtx&sl=auto&tl=zh-CN&dt=t&q=%s")
LINGVA = "https://lingva.ml/api/v1/auto/zh/%s"
SIMPLY = ("https://simplytranslate.org/api/translate/"
          "?engine=google&from=auto&to=zh&text=%s")
MYMEM = "https://api.mymemory.translated.net/get?q=%s&langpair=en%%7Czh-CN"
MYMEM_AUTO = "https://api.mymemory.translated.net/get?q=%s&langpair=autodetect%%7Czh-CN"
_MAX = 480          # 一次别翻太长，接口会截断
_DIRECT_TO = 4.0    # 直连给 4 秒：墙内连不上要立刻放弃，别把后台线程挂住
_GTX_TO = 3.0       # translate.googleapis.com 直连基本不通，3 秒就走下一路
_PROXY_TO = 8.0     # 走代理时给足时间（死代理拖太久会把整轮补译挂住）
_CACHE: dict[str, tuple[float, str]] = {}
_BAD: dict[str, float] = {}     # 翻失败过的原文：10 分钟内不再重试
_BAD_TTL = 600.0
TTL = 3600.0

# 后台补译队列：/api/news 只读已经落库的译文，请求线程绝不等待翻译网络。
# 以前在接口里现场翻 16 条，任一公开翻译端点卡住就能把列表请求拖过 20 秒，
# 前端表现为「点刷新没反应、只能看到上一次渲染的一小段」。
_BG_Q: "queue.Queue[str]" = queue.Queue(maxsize=512)
_BG_SEEN: "set[str]" = set()
_BG_LOCK = threading.Lock()
_BG_STARTED = False


def _get(url: str, timeout: float = 8.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _get_via_proxy(url: str, timeout: float = _PROXY_TO) -> str:
    """直连被墙时走代理池（复用它抓外媒那套免费代理）。"""
    from . import proxypool
    body, _meta = proxypool.get(url, timeout=timeout, retries=1)
    return body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)


def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:_MAX]


def _gtx(text: str) -> str:
    """谷歌公开翻译端点（直连常年超时，作为备选）。"""
    data = json.loads(_get(GTX % urllib.parse.quote(text), timeout=_GTX_TO))
    segs = data[0] if isinstance(data, list) and data else []
    out = "".join(str(seg[0]) for seg in segs if isinstance(seg, list) and seg and seg[0]).strip()
    if not out or out == text:
        raise ValueError("empty")
    return out


def _gtx_alt(text: str) -> str:
    data = json.loads(_get(GTX_ALT % urllib.parse.quote(text), timeout=_DIRECT_TO))
    segs = data[0] if isinstance(data, list) and data else []
    out = "".join(str(seg[0]) for seg in segs if isinstance(seg, list) and seg and seg[0]).strip()
    if not out or out == text:
        raise ValueError("empty")
    return out


def _lingva(text: str) -> str:
    data = json.loads(_get(LINGVA % urllib.parse.quote(text), timeout=6.0))
    out = str(data.get("translation") or "").strip()
    if not out or out == text:
        raise ValueError("empty")
    return out


def _simply(text: str) -> str:
    data = json.loads(_get(SIMPLY % urllib.parse.quote(text), timeout=6.0))
    out = str(data.get("translated-text") or data.get("translated_text") or "").strip()
    if not out or out == text:
        raise ValueError("empty")
    return out


def _mymemory(text: str) -> str:
    q = urllib.parse.quote(text)
    last = None
    for tpl in (MYMEM, MYMEM_AUTO):
        try:
            data = json.loads(_get(tpl % q, timeout=6.0))
            out = ((data.get("responseData") or {}).get("translatedText") or "").strip()
            if out and not out.upper().startswith("QUERY LENGTH"):
                return out
        except Exception as exc:
            last = exc
    raise ValueError("empty" if last is None else str(last)[:60])


# ── 语种判定：中文以外的一切都要翻译 ──
# 覆盖拉丁字母（英/法/德/西/葡/越文等）、日文假名、韩文谚文、西里尔字母、
# 阿拉伯字母、泰文、天城文。只要这些字符占明显比重，就当成外语处理。
_SCRIPT_RE = {
    "latin": re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]"),
    "kana": re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]"),
    "hangul": re.compile(r"[\u1100-\u11ff\uac00-\ud7af]"),
    "cyrillic": re.compile(r"[\u0400-\u04ff]"),
    "arabic": re.compile(r"[\u0600-\u06ff]"),
    "thai": re.compile(r"[\u0e00-\u0e7f]"),
    "devanagari": re.compile(r"[\u0900-\u097f]"),
    "greek": re.compile(r"[\u0370-\u03ff]"),
}
_CJK_RE = re.compile(r"[\u4e00-\u9fa5]")


def foreign_ratio(text: str) -> float:
    """外语字符占「文字字符」的比例（0~1）。"""
    v = str(text or "")
    if not v:
        return 0.0
    cjk = len(_CJK_RE.findall(v))
    foreign = 0
    for rx in _SCRIPT_RE.values():
        foreign += len(rx.findall(v))
    total = cjk + foreign
    if not total:
        return 0.0
    return foreign / total


def is_foreign(text: str) -> bool:
    """是不是需要翻译成中文的外语内容（任何语种，不只英文）。

    规则：外语字符 ≥ 6 个，且占全部文字字符 ≥ 45%；
    纯中文、中英混排少量英文词（如「宁德时代 Q3 财报」）都不算外语。
    """
    v = str(text or "")
    if not v:
        return False
    # 日文：只要出现假名就是日语（汉字在中文里也有，光看比例会误判成中文）
    if len(_SCRIPT_RE["kana"].findall(v)) >= 2:
        return True
    # 韩文谚文 / 西里尔 / 阿拉伯 / 泰文 / 天城文：出现即外语
    for key in ("hangul", "cyrillic", "arabic", "thai", "devanagari", "greek"):
        if len(_SCRIPT_RE[key].findall(v)) >= 3:
            return True
    cjk = len(_CJK_RE.findall(v))
    foreign = 0
    for rx in _SCRIPT_RE.values():
        foreign += len(rx.findall(v))
    if foreign < 6:
        return False
    if cjk == 0:
        return True
    return foreign >= cjk * 0.8 and foreign / (cjk + foreign) >= 0.45


# 兼容旧调用
def is_english(text: str) -> bool:
    return is_foreign(text)


def key_of(text: str) -> str:
    return hashlib.sha1(_clean(text).encode("utf-8")).hexdigest()[:20]


def translate(text: str, use_cache: bool = True, allow_proxy: bool = True) -> str:
    """英译中，失败返回空串（前端保留原文，不阻断）。"""
    src = _clean(text)
    if not src:
        return ""
    if not is_foreign(src):
        return ""                      # 本来就是中文（或中文占绝大多数）
    k = key_of(src)
    hit = _CACHE.get(k)
    if use_cache and hit and time.time() - hit[0] < TTL:
        return hit[1]
    if use_cache:
        try:
            from . import store
            cached = store.get_translation(k)
            if cached:
                _CACHE[k] = (time.time(), cached)
                return cached
        except Exception:
            pass
    # 失败过的原文短期不再重试，免得每 5 秒一轮空转把后台线程挂死
    bad = _BAD.get(k)
    if use_cache and bad and time.time() - bad < _BAD_TTL:
        return ""

    out = ""
    # 第一轮：最快的两路直连（实测 mymemory ≈1.2s、translate.google.com ≈3s）
    for fn in (_mymemory, _gtx_alt):
        try:
            out = fn(src)
            break
        except Exception:
            continue
    # 第二轮：走代理池再试谷歌 —— 实测这条路最稳（一次 1~2 秒）
    if not out and allow_proxy:
        for tpl in (GTX, GTX_ALT):
            try:
                raw = _get_via_proxy(tpl % urllib.parse.quote(src))
                data = json.loads(raw)
                segs = data[0] if isinstance(data, list) and data else []
                got = "".join(str(seg[0]) for seg in segs
                              if isinstance(seg, list) and seg and seg[0]).strip()
                if got and got != src:
                    out = got
                    break
            except Exception:
                continue
    if not out:
        # 第三轮：慢端点兜底（直连常年不通，放最后）
        for fn in (_gtx, _lingva, _simply):
            try:
                out = fn(src)
                break
            except Exception:
                continue
    if not out:
        _BAD[k] = time.time()
    if out:
        _BAD.pop(k, None)
        _CACHE[k] = (time.time(), out)
        try:
            from . import store
            store.set_translation(k, src[:160], out)
        except Exception:
            pass
    return out


def _bg_worker() -> None:
    while True:
        src = _BG_Q.get()
        try:
            translate(src)
        except Exception:
            pass
        finally:
            try:
                _BG_Q.task_done()
            except Exception:
                pass
            with _BG_LOCK:
                _BG_SEEN.discard(src)


def enqueue(texts, limit: int = 64) -> int:
    """把待译文本交给常驻后台线程，立即返回。

    接口路径只调用这个函数，不等待任何翻译请求；重复入队会在进程内去重。
    """
    global _BG_STARTED
    vals: list[str] = []
    seen: set[str] = set()
    for raw in texts or []:
        t = _clean(raw)
        if not t or t in seen or not is_foreign(t):
            continue
        seen.add(t)
        vals.append(t)
        if len(vals) >= max(1, int(limit or 64)):
            break
    if not vals:
        return 0
    out = 0
    with _BG_LOCK:
        if not _BG_STARTED:
            _BG_STARTED = True
            for i in range(2):
                threading.Thread(target=_bg_worker, name="zt-tr-bg%d" % i,
                                 daemon=True).start()
        for t in vals:
            if t in _BG_SEEN:
                continue
            try:
                _BG_Q.put_nowait(t)
            except queue.Full:
                break
            _BG_SEEN.add(t)
            out += 1
    return out


# ── 批量翻译：一次请求翻一整批，解决「外媒资讯翻不完」──
BATCH_MAX = 8          # 一批最多 8 条，太多了行对不齐
BATCH_TO = 3.0


def _gtx_batch(texts: list[str]) -> list[str]:
    """用换行把多条标题合并成一次请求；返回与输入等长的译文列表。"""
    if not texts:
        return []
    q = urllib.parse.quote("\n".join(texts))
    data = json.loads(_get(GTX_ALT.replace("dt=t&q=%s", "dt=t&q=%s") % q, timeout=BATCH_TO))
    segs = data[0] if isinstance(data, list) and data else []
    joined = "".join(str(seg[0]) for seg in segs
                     if isinstance(seg, list) and seg and seg[0])
    lines = [ln.strip() for ln in joined.split("\n")]
    lines = [ln for ln in lines if ln]
    if len(lines) != len(texts):
        return []                      # 行对不上就整批作废，退回逐条翻
    return lines


def _safe_one(src: str, allow_proxy: bool = True) -> str:
    try:
        return translate(src, allow_proxy=allow_proxy)
    except Exception:
        return ""


def translate_many(texts: list[str], chunk: int = BATCH_MAX,
                   workers: int = 2, allow_proxy: bool = True) -> dict[str, str]:
    """批量翻：命中的直接返回，没命中的按 8 条一批去翻，批失败再逐条兜底。

    返回 {原文: 中文}，翻不出来的不出现在结果里。
    """
    out: dict[str, str] = {}
    todo: list[str] = []
    seen: set[str] = set()
    for raw in texts or []:
        src = _clean(raw)
        if not src or src in seen or not is_foreign(src):
            continue
        seen.add(src)
        k = key_of(src)
        hit = _CACHE.get(k)
        if hit and time.time() - hit[0] < TTL:
            out[src] = hit[1]
            continue
        try:
            from . import store
            cached = store.get_translation(k)
        except Exception:
            cached = ""
        if cached:
            _CACHE[k] = (time.time(), cached)
            out[src] = cached
            continue
        todo.append(src)
    if not todo:
        return out
    chunks = [todo[i:i + chunk] for i in range(0, len(todo), chunk)]

    def run(part: list[str]) -> list[tuple[str, str]]:
        try:
            zh = _gtx_batch(part)
        except Exception:
            zh = []
        got: list[tuple[str, str]] = []
        if zh and len(zh) == len(part):
            for src, val in zip(part, zh):
                if val and val != src:
                    got.append((src, val))
            return got
        # 整批失败：8 路并发逐条翻（比串行快 8 倍，也不依赖某一端点）
        try:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=8) as ex:
                vals = list(ex.map(lambda t: _safe_one(t, allow_proxy), part))
        except Exception:
            vals = [_safe_one(t, allow_proxy) for t in part]
        for src, val in zip(part, vals):
            if val:
                got.append((src, val))
        return got

    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            for pairs in ex.map(run, chunks):
                for src, val in pairs:
                    out[src] = val
                    _CACHE[key_of(src)] = (time.time(), val)
                    try:
                        from . import store
                        store.set_translation(key_of(src), src[:160], val)
                    except Exception:
                        pass
    except Exception:
        for part in chunks:
            for src, val in run(part):
                out[src] = val
    return out


def pending(limit: int = 200) -> list[str]:
    """最近两天里还没翻过的英文标题。"""
    try:
        from . import store
    except Exception:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in store.recent_titles(max(400, limit)):
        t = _clean(raw)
        if not t or t in seen or not is_foreign(t):
            continue
        seen.add(t)
        try:
            if store.get_translation(key_of(t)):
                continue
        except Exception:
            pass
        out.append(t)
        if len(out) >= limit:
            break
    return out


def warm(limit: int = 120, workers: int = 3) -> int:
    """后台批量补译：一次翻一批，把还没翻的外语标题补齐落库。

    前端下次刷新（60 秒一轮）就都是中文；没补上的会显示「译」按钮可手点。
    """
    titles = pending(limit)
    if not titles:
        return 0
    try:
        got = translate_many(titles, chunk=BATCH_MAX, workers=workers)
        return len(got)
    except Exception:
        done = 0
        for t in titles:
            try:
                if translate(t):
                    done += 1
            except Exception:
                continue
        return done
