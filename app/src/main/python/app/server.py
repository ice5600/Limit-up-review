"""HTTP 服务：JSON API + web/ 静态面板。只用标准库。"""
from __future__ import annotations

import json
import mimetypes
import posixpath
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import collector, config, pipeline, store
from .config import WEB_DIR

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("text/css", ".css")


# 外媒源名：直接从 RSS 源表里取，新增外媒自动纳入「合并 + 翻译」
def _foreign_sources() -> set:
    try:
        from . import wallstreet as _ws
        return set(_ws.FOREIGN_SOURCES)
    except Exception:
        return set()


EN_SOURCES = _foreign_sources() or {"华尔街日报", "MarketWatch", "CNBC", "Yahoo财经",
                                    "Investing", "GoogleNews", "金融时报", "路透", "彭博",
                                    "美联社", "Benzinga", "FinancialJuice", "Seeking Alpha"}


def _news_with_translations(payload: dict) -> dict:
    """把已经落库的译文补到响应里；没译的只排队，绝不在请求里等翻译网络。

    缓存按资讯指纹区分，翻译表变化不再让 5000 条重新去重；这里每次只做
    若干次批量 SELECT，并把缺译文本丢给后台线程。
    """
    try:
        from . import translate as _tr
    except Exception:
        return payload
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        return payload
    slots = []                     # (下标, 字段, 缓存键, 原文)
    keys = []
    miss_titles = []
    miss_sums = []
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        src = str(it.get("source") or "")
        foreign_src = src in EN_SOURCES
        title = str(it.get("title") or "")
        summary = str(it.get("summary") or "")
        if title and not it.get("zh") and (
                foreign_src or it.get("market") == "ovs" or _tr.is_foreign(title)):
            k = _tr.key_of(title)
            slots.append((idx, "zh", k, title))
            keys.append(k)
            miss_titles.append(title)
        if summary and not it.get("zh_summary") and (
                foreign_src or _tr.is_foreign(summary)):
            k = _tr.key_of(summary)
            slots.append((idx, "zh_summary", k, summary))
            keys.append(k)
            miss_sums.append(summary)
    if not slots:
        return payload
    try:
        got = store.get_translations(keys)
    except Exception:
        got = {}
    out_items = list(items)
    copied = set()
    miss_titles2 = []
    miss_sums2 = []
    for idx, field, key, txt in slots:
        zh = got.get(key) or ""
        if zh:
            if idx not in copied:
                out_items[idx] = dict(items[idx])
                copied.add(idx)
            out_items[idx][field] = zh
        elif field == "zh":
            miss_titles2.append(txt)
        else:
            miss_sums2.append(txt)
    # 标题优先：列表先看到中文标题，再去补摘要。后台队列有界且会去重。
    if miss_titles2 or miss_sums2:
        try:
            _tr.enqueue((miss_titles2[:48] + miss_sums2[:16]), limit=64)
        except Exception:
            pass
    if not copied:
        return payload
    out = dict(payload)
    out["items"] = out_items
    return out


# ---- /api/news 结果缓存 ----------------------------------------------------
# 键 = (日期, limit, 库指纹)，值 = (写入时刻, 响应 dict)。
# 库指纹没变就直接复用：以前每次请求都把 5000 条重新去重+分级（实测 3~68 秒）。
_NEWS_CACHE: dict = {}
# 键里带库指纹（条数/时间戳/翻译数），所以 TTL 可以放长：数据一变指纹就变、
# 自动走新缓存；手动刷新仍用 fresh=1 直接清空。
_NEWS_CACHE_TTL = 300.0
_NEWS_CACHE_MAX = 6


def _news_cache_get(key):
    import time as _t
    hit = _NEWS_CACHE.get(key)
    if not hit:
        return None
    if _t.time() - hit[0] > _NEWS_CACHE_TTL:
        _NEWS_CACHE.pop(key, None)
        return None
    return hit[1]


def _news_cache_put(key, payload):
    import time as _t
    _NEWS_CACHE[key] = (_t.time(), payload)
    if len(_NEWS_CACHE) > _NEWS_CACHE_MAX:
        oldest = min(_NEWS_CACHE.items(), key=lambda kv: kv[1][0])[0]
        _NEWS_CACHE.pop(oldest, None)


_BG_MK = {"running": False, "last": 0.0}


def _bg_markets(day: str = "", force: bool = False):
    """后台烘一份板块行情写快照，绝不阻塞请求。"""
    import threading
    import time as _t
    now = _t.time()
    if _BG_MK["running"] or (not force and now - _BG_MK["last"] < 8.0):
        return
    _BG_MK["running"] = True
    _BG_MK["last"] = now

    def loop():
        try:
            from . import markets, snap as _snap
            # 两段烘：先快速版（只有板块涨幅，2~4 秒）立即给页面看，
            # 再补成分股覆盖成完整版。用户不用等 30 秒。
            fast = markets.build_markets(day, force=force, skip_members=True)
            if isinstance(fast, dict) and fast.get("ok"):
                fast["partial"] = True
                _snap.save("markets", fast)
            data = markets.build_markets(day, force=False)
            if isinstance(data, dict) and data.get("ok"):
                _snap.save("markets", data)
        except Exception:
            pass
        finally:
            _BG_MK["running"] = False

    threading.Thread(target=loop, daemon=True).start()


def _scrub_markets(data):
    """返回给前端前统一清洗：板块下的成分股只留「沪深主板、非ST」，涨幅不限正负。

    旧快照 / 旧磁盘缓存可能是老口径（60/68/00/30 都放行），直接端上去就会
    在概念板块里看到创业板、科创板、ST 股。这里最后一道过滤兜住。
    """
    if not isinstance(data, dict):
        return data
    try:
        from . import markets as _mk
    except Exception:
        return data
    a = data.get("a")
    if not isinstance(a, dict):
        return data
    for key in ("concepts", "lowval"):
        rows = a.get(key)
        if not isinstance(rows, list):
            continue
        for r in rows:
            if not isinstance(r, dict):
                continue
            st = _mk.clean_stocks(r.get("stocks"))
            r["stocks"] = st
            if st:
                r["leader"] = {"code": st[0].get("code", ""),
                               "name": st[0].get("name", ""),
                               "pct": st[0].get("pct")}
            else:
                r["leader"] = None
    return data


def _stock_with_stats(out):
    """个股 K 线结果附带 量比 / 换手 / MA20（点击股票后 K 线「近一年」右侧格展示）。"""
    try:
        if not isinstance(out, dict) or not out.get("ok"):
            return out
        from . import screener as _sc
        c = str(out.get("code") or "")
        st = (_sc.stock_stats([c]) or {}).get(c) or {}
        if st:
            out = dict(out)
            out["liangbi"] = st.get("liangbi")
            out["turnover"] = st.get("turnover")
            out["ma20"] = st.get("ma20")
    except Exception:
        pass
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "ZTReview/1.0"
    protocol_version = "HTTP/1.1"

    # ---------- 基础响应 ----------
    def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            # 面板切窗口/刷新时客户端会先断连接，属正常现象，静默收尾别刷 traceback
            self.close_connection = True

    def json(self, data: dict, code: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def fail(self, code: int, message: str) -> None:
        self.json({"ok": False, "error": message}, code)

    def log_message(self, fmt, *args):  # 静音常规访问日志
        return

    # ---------- 路由 ----------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path.startswith("/api/"):
                return self.api_get(path, query)
            return self.static(path)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:
            try:
                return self.fail(500, f"服务异常：{exc}")
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True

    def do_HEAD(self):
        return self.do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(payload, dict):
                payload = {}
        except Exception:
            return self.fail(400, "请求体不是合法 JSON")
        try:
            return self.api_post(parsed.path, payload)
        except Exception as exc:
            return self.fail(500, f"服务异常：{exc}")

    # ---------- 静态 ----------
    def static(self, path: str):
        rel = posixpath.normpath(urllib.parse.unquote(path)).lstrip("/")
        if path in ("/", ""):
            rel = "index.html"
        target = (WEB_DIR / rel).resolve()
        if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
            return self.fail(404, "页面不存在")
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype, cache="no-cache")

    # ---------- API ----------
    def api_get(self, path: str, query: dict):
        if path == "/api/status":
            return self.json({"ok": True, **pipeline.status()})

        if path == "/api/sources":
            from . import providers as _pv
            return self.json({"ok": True, "sources": _pv.status()})

        if path == "/api/config":
            cfg = config.load()
            return self.json(
                {
                    "ok": True,
                    "ths_key": cfg.get("ths_key") or "",
                    "token": config.mask_token(cfg.get("token") or ""),
                    "base_url": cfg.get("base_url"),
                    "model": cfg.get("model"),
                    "auto_llm": cfg.get("auto_llm"),
                    "schedule": cfg.get("schedule"),
                    "disabled_sources": cfg.get("disabled_sources") or "",
                    "models": cfg.get("models") or [],
                    "model_options": cfg.get("model_options") or [],
                }
            )

        if path == "/api/global":
            day = (query.get("date") or [""])[0]
            if not day:
                try:
                    day = collector.guess_trade_date()
                except Exception:
                    day = ""
            try:
                from . import global_market
                return self.json(global_market.build_global(day))
            except Exception as exc:
                return self.fail(503, f"全球行情取数失败：{exc}")

        if path == "/api/globaldata":
            from . import globaldata as _gd
            force = query.get("force", [""])[0] == "1"
            return self.json(_gd.snapshot(force=force))

        if path == "/api/funds":
            from . import funds as _fd
            from . import snap as _snap
            force = query.get("force", [""])[0] == "1"
            # 05 基金：刷新到新内容就覆盖旧快照
            return self.json(_snap.cached("funds", lambda: _fd.snapshot(force=force)))

        if path == "/api/fund/search":
            from . import funds as _fd
            kw = (query.get("q", [""])[0] or "").strip()
            if not kw:
                return self.json({"ok": False, "items": [], "error": "给个代码或名字"})
            return self.json({"ok": True, "items": _fd.search(kw)})

        if path == "/api/fund/detail":
            from . import funds as _fd
            code = (query.get("code", [""])[0] or "").strip()
            market = (query.get("market", [""])[0] or "").strip()
            if not code:
                return self.json({"ok": False, "error": "缺代码"}, code=400)
            return self.json(_fd.detail(code, market))

        if path == "/api/fund/watch":
            from . import funds as _fd
            force = query.get("force", [""])[0] == "1"
            return self.json(_fd.watch_list(force=force))

        if path == "/api/screener":
            from . import screener as _sc
            rule = (query.get("rule", ["strong"])[0] or "strong").strip()
            force = query.get("force", [""])[0] == "1"
            try:
                lim = max(1, min(500, int(query.get("limit", ["200"])[0])))
            except Exception:
                lim = 20
            return self.json(_sc.run(rule, lim, force=force))

        if path == "/api/search":
            from . import quotes as _qt
            kw = (query.get("q", [""])[0] or "").strip()
            if not kw:
                return self.json({"ok": False, "items": [], "error": "给个代码或名字"})
            return self.json({"ok": True, "items": _qt.search(kw)})

        # 板块 / 概念：代码或名字都能搜，板块指数也有日线
        if path == "/api/board/search":
            from . import boards as _bd
            kw = (query.get("q", [""])[0] or "").strip()
            if not kw:
                return self.json({"ok": False, "items": [], "error": "给个板块或概念名字"})
            try:
                items = _bd.search(kw)
            except Exception as exc:
                return self.json({"ok": False, "items": [], "error": str(exc)[:120]})
            return self.json({"ok": True, "items": items})

        if path == "/api/board":
            from . import boards as _bd
            code = (query.get("code", [""])[0] or "").strip()
            if not code:
                return self.json({"ok": False, "error": "缺板块代码"})
            return self.json(_bd.history(code, force=query.get("force", [""])[0] == "1"))

        if path == "/api/stock":
            from . import quotes as _qt
            kw = (query.get("code", [""])[0] or "").strip()
            hint = (query.get("name", [""])[0] or "").strip()
            code = _qt.resolve(kw, hint)
            if not code:
                return self.json({"ok": False, "error": "没搜到这只股票，换个代码或名字", "code": kw}, code=200)
            return self.json(_stock_with_stats(_qt.history(code, force=query.get("force", [""])[0] == "1")))

        if path == "/api/stock/history":
            from . import quotes as _qt
            code = (query.get("code", [""])[0] or "").strip()
            if not code:
                return self.json({"ok": False, "error": "缺股票代码"}, code=400)
            return self.json(_stock_with_stats(_qt.history(code, force=query.get("force", [""])[0] == "1")))

        if path == "/api/markets":
            day = (query.get("date") or [""])[0]
            if not day:
                try:
                    day = store.get_meta("last_review_date") or collector.guess_trade_date()
                except Exception:
                    day = ""
            from . import snap as _snap
            fresh = (query.get("fresh") or ["0"])[0] == "1"
            # 快路径：有 90 秒内的快照就直接返回，不等现抓。
            # 以前每次轮询都现抓（冷启动 20~44 秒），而前端 10~30 秒就来问一次，
            # 请求互相排队、全部超时，页面永远只剩「稍后自动补」的占位。
            # 新鲜数据由后台 refresher 每 40 秒烘一次，用户点「刷新行情」才强制现抓。
            if True:
                try:
                    _old = _snap.load("markets")
                    _age = 0.0
                    _at = (_snap.info("markets") or {}).get("at") or ""
                    if _at:
                        import time as _tt
                        _age = _tt.time() - _tt.mktime(_tt.strptime(_at, "%Y-%m-%d %H:%M:%S"))
                    # 盘中快照只认 12 秒（前端 15 秒一轮，要能看到涨幅跳动）；
                    # 盘后/周末放宽到 90 秒，省掉无意义的重复抓取。
                    try:
                        from . import markets as _mk
                        _ttl = 12.0 if _mk.in_session() else 90.0
                    except Exception:
                        _ttl = 90.0
                    if isinstance(_old, dict) and _old.get("ok"):
                        _old = _scrub_markets(_old)
                        if 0 <= _age < _ttl and not fresh:
                            return self.json(_old)
                        # 快照过期也先端上去（标 stale），同时后台烘新的。
                        # 打开页面绝不等抓取：冷启动要 20~60 秒，热一轮 7~19 秒，
                        # 让用户干等就是「加载很久」的根源。
                        _bg_markets(day, force=fresh)
                        _out = dict(_old)
                        _out["stale"] = True
                        _out["stale_age"] = int(_age)
                        return self.json(_out)
                except Exception:
                    pass
                _bg_markets(day)
            # 完全没有快照（刚装完第一次打开）：绝不阻塞 50 秒，先回 preparing，
            # 后台立刻烘，前端骨架每 3 秒自动重试。
            _bg_markets(day)
            return self.json({"ok": True, "preparing": True,
                              "updated_at": "", "date": day,
                              "a": {"indices": [], "concepts": [], "lowval": []},
                              "us": {}})

        if path == "/api/dates":
            dates = store.list_dates()
            try:
                dates = list(dict.fromkeys(dates + [collector.guess_trade_date()]))
            except Exception:
                pass
            return self.json({"ok": True, "dates": dates[:60]})

        if path == "/api/review":
            day = (query.get("date") or [""])[0]
            allow_build = (query.get("build") or ["0"])[0] == "1"
            from . import snap as _snap
            if allow_build:
                # 手动刷新：有快照立刻回（不阻塞）；没有就后台生成，前端轮询
                try:
                    review, built = pipeline.get_or_build(day or None, allow_build=False)
                except Exception:
                    review = None
                if not review:
                    try:
                        pipeline.run_review_async(day or None, with_llm=None)
                    except Exception as exc:
                        return self.fail(503, f"复盘生成失败：{exc}")
                    return self.json({"ok": True, "building": True, "date": day,
                                      "review_build": pipeline.review_state()})
            else:
                try:
                    review, built = pipeline.get_or_build(day or None, allow_build=False)
                except Exception as exc:
                    old = _snap.stale_of("review", "%s: %s" % (type(exc).__name__, str(exc)[:120]))
                    if old and old.get("review"):
                        return self.json(old)
                    return self.fail(503, f"复盘生成失败：{exc}")
            if not review:
                rb = pipeline.review_state()
                if rb.get("running"):
                    return self.json({"ok": True, "building": True, "date": day,
                                      "review_build": rb})
                return self.json({"ok": False, "empty": True, "date": day,
                                  "review_build": rb,
                                  "error": "该交易日还没有复盘快照，点「拉取复盘」生成"})
            payload = {"ok": True, "built_now": built, "review": review}
            payload["date"] = review.get("date") or day
            _snap.save("review", payload)      # 03 涨停分析：每次生成都覆盖成最新一份
            return self.json(payload)

        if path == "/api/proxy":
            from . import proxypool
            return self.json(proxypool.status())

        if path == "/api/wallstreet":
            from . import wallstreet
            try:
                limit = min(int((query.get("limit") or ["120"])[0]), 300)
            except Exception:
                limit = 120
            polarity = (query.get("polarity") or [""])[0]
            live = (query.get("live") or ["0"])[0] == "1"
            items = store.get_ws_news(limit=limit, polarity=polarity)
            pool = None
            # 打开页面：池子不可用就自动换源重拉
            if live:
                try:
                    pool = proxypool.ensure()
                except Exception:
                    pool = None
                if not items:
                    try:
                        pipeline.sync_wallstreet(quiet=True)
                        items = store.get_ws_news(limit=limit, polarity=polarity)
                    except Exception:
                        pass
            if pool is None:
                from . import proxypool
                pool = proxypool.status()
            # 设置 → 资讯源 里取消勾选的外媒：库里已有的也别显示
            try:
                from . import providers as _pv3
                _hs = _pv3.disabled_source_labels()
                if _hs:
                    items = [x for x in items if str(x.get("source") or "") not in _hs]
            except Exception:
                pass
            return self.json({
                "ok": True,
                "updated_at": store.get_meta("last_ws_sync"),
                "total": len(items),
                "stats": store.ws_stats(),
                "items": items,
                "pool": pool,
                "errors": [e for e in (store.get_meta("last_ws_error") or "").split("; ") if e][:4],
            })

        if path == "/api/calendar":
            from . import calendar_events as _ce
            from . import snap as _snap
            month = (query.get("month") or [""])[0].strip()
            key = "calendar:%s" % (month or "all")
            try:
                # 01 投资日历：抓到就覆盖快照，抓不到拿上一份
                data = _snap.cached(key, lambda: (_ce.for_month(month) if month else _ce.snapshot()))
                return self.json(data)
            except Exception as exc:
                return self.fail(503, "日历数据不可用：%s" % exc)

        if path == "/api/news":
            day = (query.get("date") or [""])[0]
            _cached_limit = (query.get("limit") or ["5000"])[0]
            try:
                _fp = store.news_fingerprint()
            except Exception:
                _fp = ""
            try:
                from . import providers as _pv0
                _dis_sig = ",".join(sorted(_pv0.disabled_names()))
            except Exception:
                _dis_sig = ""
            _ckey = (day, _cached_limit, _fp, _dis_sig)
            # fresh=1 不再清空整个缓存：指纹已经包含资讯库变化，手动刷新也会
            # 拿到新列表；清空只会把 5000 条重新去重，页面超过 20 秒超时，
            # 表现就是「点刷新没反应」。译文由 _news_with_translations 从库里补。
            _hit = _news_cache_get(_ckey)
            if _hit is not None:
                return self.json(_news_with_translations(_hit))
            # 不指定日期 = 看「今天」（自然日，资讯 24 小时滚动，周末也有）
            # 用自然日而不是交易日：既不掺历史天，也不会因为周末退到上周五
            wildcard = False
            if not day:
                try:
                    import datetime as _dt
                    day = _dt.date.today().isoformat()
                except Exception:
                    day = ""
                # 没指定日期 = 看「滚动窗口」（保留几天就看几天）：只取今天的话，
                # 凌晨 0~9 点当天国内快讯还没几条，会显得国内资讯全没了
                wildcard = True
            # 资讯只保留最近几天（store.NEWS_KEEP_DAYS）；超出这个窗口的一律不返回
            try:
                import datetime as _dt2
                _today = _dt2.date.today()
                _keep = max(1, int(store.NEWS_KEEP_DAYS))
                _window = {(_today - _dt2.timedelta(days=i)).isoformat() for i in range(_keep)}
            except Exception:
                _window = set()
            try:
                limit = min(int((query.get("limit") or ["5000"])[0]), 20000)
            except Exception:
                limit = 5000
            if not wildcard and _window and day not in _window:
                items = []          # 超过保留天数的日期：当空处理，下面走「最近快讯」兜底
            else:
                items = store.get_news(date=None if wildcard else (day or None), limit=limit)
            fallback = False
            if day and not items:
                # 快讯源只保留最近一两天：历史日期盘中快讯已过期，退化为最近快讯并明确标注
                items = store.get_news(date=None, limit=limit)
                fallback = bool(items)
            # 英文外盘（华尔街日报那些）也并进资讯流，前端给它们挂「译」标签
            try:
                ws = store.get_ws_news(limit=2000) or []
                seen = {str(x.get("id") or "") for x in items}
                for w in ws:
                    if str(w.get("source") or "") not in EN_SOURCES:
                        continue
                    # 只并窗口内的外盘资讯
                    if _window and str(w.get("date") or "") not in _window:
                        continue
                    if str(w.get("id") or "") in seen:
                        continue
                    try:
                        _tg = json.loads(w.get("tags") or "[]")
                        if not isinstance(_tg, list):
                            _tg = []
                    except Exception:
                        _tg = []
                    items.append({
                        "id": w.get("id"), "date": w.get("date"), "ts": w.get("ts"),
                        "title": w.get("title"), "summary": w.get("summary") or "",
                        "source": w.get("source"), "url": w.get("url"),
                        "tags": [], "boards": _tg, "related": False,
                        "polarity": w.get("polarity") or "", "score": w.get("score") or 0,
                        "ws": True, "tier": "L2", "channel": "wallstreet", "market": "ovs",
                        "lag_risk": False,
                    })
                if items:
                    items.sort(key=lambda x: str(x.get("ts") or ""), reverse=True)
                    items = items[:limit]
            except Exception:
                pass
            # 每条都补齐「分级 / 通道 / 国内国外 / 板块概念」，缺什么补什么
            try:
                from . import wallstreet as _ws2
                from . import collector as _col
                for it in items:
                    if not it.get("tier"):
                        it["tier"], it["channel"] = _col.SOURCE_META.get(
                            str(it.get("source") or ""), ("L2", "other"))
                    if not it.get("market"):
                        it["market"] = _col.market_of(
                            (it.get("title") or "") + " " + (it.get("summary") or ""),
                            str(it.get("source") or ""))
                    if not it.get("boards"):
                        it["boards"] = _ws2.impact_boards(
                            (it.get("title") or "") + " " + (it.get("summary") or ""))
                    if it.get("lag_risk") is None:
                        it["lag_risk"] = False
                    if not it.get("grade"):
                        _col.grade_of(it)
                    elif it.get("grade") == "S":
                        # 老数据里被关键词误抬成 S 的（某公司立案调查、拿到证监会批复、
                        # 研报点评…），读的时候按新规则重算一遍，只会往下降不会往上升
                        try:
                            _g2 = _col.grade_of(dict(it))
                            _g2g = str(_g2.get("grade") or "")
                            if _g2g and _g2g != "S":
                                it["grade"] = _g2g
                                it["pool_label"] = _col.pool_label_of(it)
                        except Exception:
                            pass
                    if not it.get("alert"):
                        it["alert"] = "green"
                    if it.get("flags") is None:
                        it["flags"] = []
                    # 来源池标签（S·官方公告 / A·权威快讯 / B·券商研报 / C·自媒体传闻）
                    if not it.get("pool_label"):
                        try:
                            it["pool_label"] = _col.pool_label_of(it)
                        except Exception:
                            pass
                    # 利好 / 利空 必带标签：没分类或判成中性的，再用涨跌措辞补一次
                    if not it.get("polarity") or it.get("polarity") == "neutral":
                        blob1 = (it.get("title") or "") + " " + (it.get("summary") or "")
                        try:
                            cls2 = _ws2.classify(it.get("title") or "", it.get("summary") or "")
                            pol2 = cls2.get("polarity") or "neutral"
                            if pol2 == "neutral":
                                if any(w in blob1 for w in ("上涨", "涨幅", "涨停", "走高", "新高",
                                                            "涨超", "拉升", "反弹", "利好", "超预期")):
                                    pol2 = "bull"
                                elif any(w in blob1 for w in ("下跌", "跌幅", "跌停", "走低", "新低",
                                                              "跌超", "跳水", "回落", "利空", "不及预期")):
                                    pol2 = "bear"
                            it["polarity"] = pol2
                            it["score"] = cls2.get("score") or 0
                            it["hits"] = cls2.get("hits") or []
                        except Exception:
                            it["polarity"] = "neutral"
            except Exception:
                pass
            # 翻译不再在请求线程里做：接口只读已有译文，缺的丢给后台队列，
            # 避免公开翻译端点卡住时把资讯列表请求拖过前端 20 秒超时。
            # L3 研报是「推演补充」，日期常是昨天的：始终挂在流末尾，别被时间排序挤掉
            try:
                if not any(str(x.get("channel")) == "research" for x in items):
                    have = {str(x.get("id") or "") for x in items}
                    extra = [x for x in store.get_news_by_channel("research", 10)
                             if str(x.get("id") or "") not in have]
                    items.extend(extra[:8])
                    # 补完来源池 / 利好利空 / 板块：后追加的研报条目也要带全标签
                    # _col / _ws2 是上面另一个 try 里导入的，那个块提前抛异常时
                    # 这里会 NameError（以前被 except 吞掉，表现为研报缺标签），自己再取一次
                    from . import collector as _col3
                    from . import wallstreet as _ws3
                    for it in items:
                        if not it.get("pool_label"):
                            it["pool_label"] = _col3.pool_label_of(it)
                        if not it.get("polarity"):
                            it["polarity"] = "neutral"
                        if not it.get("boards"):
                            it["boards"] = _ws3.impact_boards(
                                (it.get("title") or "") + " " + (it.get("summary") or ""))
                            if not it["boards"]:
                                # 兜底：每条都要能落到板块/概念上，宁可粗分类也不留空
                                blob2 = (it.get("title") or "") + (it.get("summary") or "")
                                if any(w in blob2 for w in ("指数", "期货", "汇率", "国债",
                                                             "收益率", "逆回购", "净回笼",
                                                             "非农", "CPI", "PMI")):
                                    it["boards"] = ["宏观"]
                                else:
                                    it["boards"] = ["市场"]
            except Exception:
                pass
            # 老数据等级纠正：研报 / 产业媒体在库里被关键词误抬成 S 的，按来源池改回 B
            try:
                _B_SRC = ("研报", "36氪", "Seeking Alpha", "财新", "界面", "澎湃",
                          "经济观察报", "每日经济新闻", "21世纪经济报道")
                for it in items:
                    if it.get("grade") == "S" and str(it.get("source") or "") in _B_SRC:
                        _col.grade_of(it)
                        it["pool_label"] = _col.pool_label_of(it)
            except Exception:
                pass
            # 过滤相同资讯：跨源同一条只留等级最高、时间最新的一条
            try:
                items = _col.dedupe_news(items)      # 关键词比对：同一件事只留最全的那条
            except Exception:
                pass
            # 剔除股票 / 基金的停牌、复牌类流程公告（历史数据也一起挡掉）
            try:
                items = _col.drop_suspended(items)
            except Exception:
                pass
            # 权重规则：启用的资讯源 >= 20 个时，等级整体上调一档（A→S、B→A、C→B）；
            # 不删任何资讯 —— C 级保留，只是显示为 B 级。< 20 个默认不启用。
            try:
                from . import providers as _pv
                from . import collector as _colw
                if len(_pv.enabled_providers("news")) >= 20:
                    for x in items:
                        g = str(x.get("grade") or "").upper()
                        if g in _colw.GRADE_UP:
                            x["grade"] = _colw.GRADE_UP[g]
            except Exception:
                pass
            # 设置 → 资讯源 里取消勾选的源：连库里的历史条目也一起不显示（不只是不抓新的）
            try:
                from . import providers as _pv2
                _hidden_src = _pv2.disabled_source_labels()
                if _hidden_src:
                    items = [x for x in items if str(x.get("source") or "") not in _hidden_src]
            except Exception:
                pass
            # 只保留窗口内的资讯（最近几天），更早的一律不显示
            try:
                if _window:
                    items = [x for x in items if str(x.get("date") or "") in _window]
            except Exception:
                pass
            # 排序：按时间从新到旧（用户要和当前时间对照，最新资讯放最上面）
            try:
                items.sort(key=lambda x: str(x.get("ts") or ""), reverse=True)
            except Exception:
                pass
            # 只统计配比，不再 push_mix 截断：push_mix 的 160 条上限会把 24 小时资讯砍掉大半
            _mix = {}
            try:
                from . import collector as _col2
                _mix = _col2.mix_stats(items)
            except Exception:
                pass
            _payload = {
                "ok": True,
                "date": day,
                "updated_at": store.get_meta("last_sync"),
                "mix": _mix,
                "total": len(items),
                "fallback": fallback,
                "fallback_note": (
                    ("快讯源只保留最近 %d 天，该交易日盘中快讯已过期，以下为最近快讯"
                     % max(1, int(store.NEWS_KEEP_DAYS))) if fallback else ""
                ),
                "items": items,
            }
            _news_cache_put(_ckey, _payload)
            return self.json(_news_with_translations(_payload))

        return self.fail(404, f"未知接口 {path}")

    def api_post(self, path: str, payload: dict):
        if path == "/api/fund/watch":
            from . import funds as _fd
            return self.json(_fd.watch_change(payload))

        if path == "/api/llm/models":
            from . import llm as _llm
            cfg = config.load()
            token = str(payload.get("token") or "").strip() or str(cfg.get("token") or "")
            base = str(payload.get("base_url") or "").strip() or str(cfg.get("base_url") or "")
            try:
                names = _llm.list_models(token=token or None, base_url=base or None)
                return self.json({"ok": True, "models": names})
            except Exception as exc:
                return self.json({"ok": False, "error": str(exc)[:200]})

        if path == "/api/review/run":
            day = payload.get("date") or None
            use_llm = payload.get("llm")
            # 后台生成，不阻塞这个请求；前端轮询 review_build 后自己来取快照
            try:
                started = pipeline.run_review_async(day, with_llm=use_llm)
            except Exception as exc:
                return self.fail(503, f"复盘生成失败：{exc}")
            return self.json({"ok": True, "started": bool(started),
                              "building": bool(started),
                              "review_build": pipeline.review_state()})

        if path == "/api/proxy/refresh":
            from . import proxypool
            try:
                st = proxypool.refresh(force=True)
            except Exception as exc:
                return self.fail(503, f"代理池刷新失败：{exc}")
            return self.json({"ok": True, **proxypool.status(), "refreshed": len(st.get("alive") or [])})

        if path == "/api/wallstreet/sync":
            try:
                res = pipeline.sync_wallstreet()
            except Exception as exc:
                return self.fail(503, f"华尔街资讯抓取失败：{exc}")
            return self.json({"ok": True, **res, "stats": store.ws_stats()})

        if path == "/api/refresh/all":
            # 打开软件 / 回到前台：把后台刷新器的计时全部清零，立刻全量重刷一遍
            try:
                from . import refresher as _rf
                return self.json({"ok": True, "started": True, **_rf.kickstart()})
            except Exception as exc:
                return self.fail(503, f"刷新失败：{exc}")

        if path == "/api/news/sync":
            # 抓一轮快讯要十几秒：扔后台跑，前端拿 sync.running 轮询收尾，
            # 免得 WebView 自己先超时、把"抓取中"显示成"失败"
            try:
                _hours = payload.get("hours")
                started = pipeline.sync_news_async(payload.get("date") or None, light=False,
                                                   hours=int(_hours) if _hours else None,
                                                   queue_if_running=True)
            except Exception as exc:
                return self.fail(503, f"资讯同步失败：{exc}")
            return self.json({"ok": True, "started": bool(started),
                              "queued": bool(pipeline.sync_state().get("queued")),
                              "state": pipeline.sync_state()})

        if path == "/api/translate":
            from . import translate as _tr
            text = (payload.get("text") or "").strip()
            if not text:
                return self.json({"ok": False, "error": "没有要翻译的文本"}, code=400)
            try:
                zh = _tr.translate(text)
            except Exception as exc:
                return self.fail(503, f"翻译服务不可用：{exc}")
            return self.json({"ok": bool(zh), "zh": zh,
                              "key": _tr.key_of(text) if zh else ""})

        if path == "/api/config":
            cfg = config.save(payload)
            return self.json(
                {
                    "ok": True,
                    "ths_key": cfg.get("ths_key") or "",
                    "token": config.mask_token(cfg.get("token") or ""),
                    "base_url": cfg.get("base_url"),
                    "model": cfg.get("model"),
                    "auto_llm": cfg.get("auto_llm"),
                    "schedule": cfg.get("schedule"),
                    "disabled_sources": cfg.get("disabled_sources") or "",
                    "models": cfg.get("models") or [],
                    "model_options": cfg.get("model_options") or [],
                }
            )

        return self.fail(404, f"未知接口 {path}")


def make_server(host: str = "127.0.0.1", port: int = 8770) -> ThreadingHTTPServer:
    store.conn()  # 提前建库，避免首个请求竞争
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    return httpd
