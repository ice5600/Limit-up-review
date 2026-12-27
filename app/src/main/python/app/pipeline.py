"""编排层：采集 → 落库 → 规则评分 →（可选 token）LLM 增强 → 存快照。"""
from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

from . import collector, config, store

_run_lock = threading.Lock()
_last_error = ""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _load_analyze():
    from . import analyze  # 延迟导入：规则引擎独立可测

    return analyze


def _load_llm():
    try:
        from . import llm  # 可选模块
    except Exception:
        return None
    return llm


def sync_news(day: str | None = None, with_sectors: bool = True, deep: bool = True,
              hours: int | None = None) -> dict:
    """只同步资讯（资讯窗口用，不消耗 token）。

    deep=True  ：一次拉满约 24 小时（手动点「刷新资讯」、定时回补用），把整个白天漏掉的补回来；
    deep=False ：只补最近几页（后台 20 秒一轮的轻量轮询）。
    """
    day = collector.to_iso_date(day) if day else collector.guess_trade_date()
    sectors: list[str] = []
    if with_sectors:
        try:
            stocks, _ = collector.fetch_zt_pool(collector.to_em_date(day))
            sectors = sorted({s["sector"] for s in stocks})
        except collector.FetchError:
            sectors = []
    # 深度同步按「时间覆盖」翻页：一直翻到窗口起点（默认昨天 00:00），
    # 避免早上 5~10 点这种空窗 —— 以前固定 20 页只够 19 小时。
    cutoff = ""
    if deep:
        try:
            import datetime as _dt
            if hours:
                # 手动「刷新资讯」：只回补最近 N 小时（默认 24），比 3 天全量快得多
                cutoff = (_dt.datetime.now() - _dt.timedelta(hours=max(1, int(hours)))
                          ).strftime("%Y-%m-%d %H:%M:%S")
            else:
                keep = max(2, int(store.NEWS_KEEP_DAYS))
                start = _dt.date.today() - _dt.timedelta(days=keep - 1)
                cutoff = start.isoformat() + " 00:00:00"
        except Exception:
            cutoff = ""
    ps = collector.SINA_PAGES_MAX if deep else collector.SINA_PAGES_LIGHT
    pt = collector.THS_PAGES_FULL if deep else collector.THS_PAGES_LIGHT
    items = collector.mark_related(collector.collect_news(pages_sina=ps, pages_ths=pt, cutoff=cutoff),
                                   sectors, existing_keys=store.recent_news_index(3))
    items = collector.dedupe_news(items)      # 同一轮抓取内去重
    # 剔除股票 / 基金的停牌、复牌类流程公告
    items = collector.drop_suspended(items)
    # 规则 2：库里有过的同一条不再重复写入（只在"没被写入过的资讯"里筛）
    fresh = collector.only_new(items)
    skipped = len(items) - len(fresh)
    added = store.save_news(fresh)
    store.set_meta("last_sync", _now())
    # 缓存键带资讯库指纹，新增资讯会自然换一份；不要手动 clear 全部缓存，
    # 否则同一次刷新会把 5000 条重新去重，和正在读缓存的请求互相拖慢。
    # 抓到手就翻：新进来的外语资讯立刻排队翻译（后台线程，不拖慢同步）
    if added:
        try:
            _spawn_translate(fresh)
        except Exception:
            pass
    store.set_meta("last_sync_date", day)
    # 资讯只保留「今天 + 前两天」三个自然日。每次抓取后顺手清一次最早那天，
    # 避免跨天后要等每小时的后台清理才真正从库里删掉。
    try:
        store.prune(store.NEWS_KEEP_DAYS)
    except Exception:
        pass
    ws = sync_wallstreet(quiet=True)  # 顺手拉一遍华尔街
    _spawn_after_sync(day)
    ts_list = [str(i.get("ts") or "") for i in items if i.get("ts")]
    return {
        "date": day,
        "window": cutoff,
        "oldest": min(ts_list) if ts_list else "",
        "newest": max(ts_list) if ts_list else "",
        "fetched": len(items),
        "skipped": skipped,
        "added": added,
        "related": sum(1 for i in items if i["related"]),
        "bull": sum(1 for i in items if i.get("polarity") == "bull"),
        "bear": sum(1 for i in items if i.get("polarity") == "bear"),
        "wallstreet": ws,
    }


def scan_news_deep(day: str | None = None) -> dict:
    """L2 全文库兜底扫描 + L3 研报：10 分钟一轮，补滚动快讯漏掉的重大事件。

    滚动快讯（新浪 7×24）刷新快但窗口短，重大海外事件经常一闪而过；
    这里用新浪全文库按关键词回扫，再带上研报做推演补充。
    """
    day = collector.to_iso_date(day) if day else collector.guess_trade_date()
    items: list[dict] = []
    try:
        items.extend(collector.fetch_sina_fulltext())
    except Exception:
        pass
    try:
        items.extend(collector.fetch_research(12))
    except Exception:
        pass
    try:
        items.extend(collector.fetch_l3_extra(6))
    except Exception:
        pass
    items = collector.mark_related(items, [], existing_keys=store.recent_news_index(3))
    items = collector.dedupe_news(items)
    items = collector.drop_suspended(items)       # 停牌/复牌流程公告不入库
    fresh = collector.only_new(items)             # 规则 2：只写没写过的
    added = store.save_news(fresh)
    store.set_meta("last_deep_scan", _now())
    return {
        "fetched": len(items),
        "added": added,
        "l2": sum(1 for i in items if i.get("tier") == "L2"),
        "l3": sum(1 for i in items if i.get("tier") == "L3"),
    }


def sync_wallstreet(quiet: bool = False) -> dict:
    """抓华尔街 RSS（直连失败自动走代理池），归类利好利空后入库。"""
    from . import wallstreet

    try:
        res = wallstreet.fetch_all(limit=90)
    except Exception as exc:
        store.set_meta("last_ws_error", str(exc)[:300])
        return {"ok": False, "added": 0, "error": str(exc)[:200]}
    ws_items = collector.drop_suspended(res["items"] or [])   # 停牌/复牌流程公告不入库
    added = store.save_ws_news(ws_items) if ws_items else 0
    if res["ok"]:
        store.set_meta("last_ws_sync", _now())
    if res.get("errors"):
        store.set_meta("last_ws_error", "; ".join(res["errors"])[:400])
    if not quiet:
        store.set_meta("last_ws_pool", str(res.get("pool", {}).get("alive", 0)))
    return {
        "ok": res["ok"],
        "fetched": res["total"],
        "added": added,
        "bull": res["bull"],
        "bear": res["bear"],
        "neutral": res["neutral"],
        "via": res.get("via"),
        "errors": res.get("errors", [])[:4],
        "pool": res.get("pool", {}),
    }


def _llm_enrich(day: str, stocks: list[dict], broken: list[dict], news: list[dict], cfg: dict) -> dict | None:
    if not cfg.get("token") or not cfg.get("auto_llm", True):
        return None
    llm = _load_llm()
    if llm is None or not hasattr(llm, "analyze_review"):
        return None
    try:
        return llm.analyze_review(
            day=day, stocks=stocks, broken=broken, news=news,
            token=cfg["token"], base_url=cfg.get("base_url") or "", model=cfg.get("model") or "",
            timeout=int(cfg.get("timeout") or 60),
        )
    except Exception as exc:  # 任何 LLM 失败都退化到规则模式
        global _last_error
        _last_error = f"LLM 增强失败，已回退规则模式：{exc}"
        return None


# 导出目录：默认关闭，只有显式设置 ZT_EXPORT_DIR 才往外写（内嵌版不碰 MT2）
import os as _os

EXPORT_DIR = Path(_os.environ.get("ZT_EXPORT_DIR") or "") if _os.environ.get("ZT_EXPORT_DIR") else None


def _pack_snapshot(day: str) -> None:
    """把导出目录里的快照打成 zip；没配置导出目录就直接跳过。"""
    try:
        if EXPORT_DIR is None or not EXPORT_DIR.is_dir():
            return
        MT2 = EXPORT_DIR
        files = [p for p in sorted(MT2.glob("涨停复盘-*.html")) if p.is_file()]
        for extra in ("复盘-最新.html", "使用说明-实时版.txt"):
            q = MT2 / extra
            if q.is_file():
                files.append(q)
        if not files:
            return
        target = MT2 / f"涨停复盘-打包-{day}.zip"
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for f in files:
                z.write(f, f.name)
        shutil.copyfile(target, MT2 / "涨停复盘-打包-最新.zip")
        store.set_meta("last_pack", _now())
        store.set_meta("last_pack_file", str(target))
    except Exception as exc:
        store.set_meta("last_pack_error", str(exc)[:300])


def _after_sync(day: str) -> None:
    """同步之后：先烘 HTML 到导出目录（默认跳过），再压成一个 zip。"""
    _export_snapshot(day)
    _pack_snapshot(day)


def _spawn_after_sync(day: str) -> None:
    try:
        threading.Thread(target=_after_sync, args=(day,), daemon=True).start()
    except Exception:
        pass


def _export_snapshot(day: str) -> None:
    """把这一天的复盘烘成单文件 HTML；没配 ZT_EXPORT_DIR 就不导出（内嵌版不写手机目录）。"""
    if EXPORT_DIR is None:
        return
    try:
        root = Path(__file__).resolve().parent.parent
        script = str(root / "scripts" / "make_offline.py")
        proc = subprocess.run(
            [sys.executable, script, day], cwd=str(root), capture_output=True, timeout=180,
        )
        if proc.returncode != 0:
            # 当天没有复盘快照（盘前/休市）就退而求其次，导最近一个交易日
            proc = subprocess.run(
                [sys.executable, script], cwd=str(root), capture_output=True, timeout=180,
            )
        if proc.returncode == 0:
            store.set_meta("last_export", datetime.now().isoformat(timespec="seconds"))
            store.set_meta("last_export_day", day)
        else:
            tail = (proc.stderr or b"")[-300:].decode("utf-8", "replace")
            store.set_meta("last_export_error", tail)
    except Exception as exc:
        store.set_meta("last_export_error", str(exc)[:300])


def _shift_day(day: str, n: int = 1) -> str:
    """往前/后推 n 天（YYYY-MM-DD）。原来这个函数没定义，prev_count 那行一直在 NameError 被吞。"""
    from datetime import datetime as _dt, timedelta as _td
    return (_dt.strptime(collector.to_iso_date(day), "%Y-%m-%d") - _td(days=n)).strftime("%Y-%m-%d")


def _review_news(day: str) -> list[dict]:
    """复盘用的资讯：库里已经有当天窗口就直接用（后台 sync 每 45 秒在补），
    没有再现抓一次。以前 run_review 每次都 collect_news()，光这一步就要 7~11 秒。"""
    day = collector.to_iso_date(day)
    prev = _shift_day(day, 1)
    have: list[dict] = []
    try:
        for d0 in (prev, day):
            if d0:
                have.extend(store.get_news(d0, 3000) or [])
    except Exception:
        have = []
    in_window = 0
    try:
        for it in have:
            ts0 = str(it.get("ts") or "")
            if ts0[:10] == day:
                in_window += 1
    except Exception:
        in_window = 0
    if in_window >= 8:
        return have
    try:
        fresh = collector.collect_news()
        if fresh:
            try:
                store.save_news(fresh)
            except Exception:
                pass
        return fresh or have
    except Exception:
        return have


def run_review(day: str | None = None, with_llm: bool | None = None) -> dict:
    """同步生成并保存某交易日复盘。返回 review dict。"""
    global _last_error
    with _run_lock:
        cfg = config.load()
        day = collector.to_iso_date(day) if day else collector.guess_trade_date()
        # 只现抓涨停池 / 炸板池（0.7 秒）；资讯从库里拿，省 7~11 秒
        raw = collector.collect_day(day, with_news=False)
        if not raw["stocks"]:
            raise RuntimeError(f"{day} 没有采到涨停数据（可能是非交易日或接口延迟）")
        all_news = _review_news(day)
        raw["news"] = collector.pick_news_for_day(all_news, day)  # 复盘只看当日窗口
        if with_llm is False:
            cfg = dict(cfg, auto_llm=False)
        llm_result = _llm_enrich(day, raw["stocks"], raw["broken"], raw["news"], cfg)
        analyze = _load_analyze()
        prev_count = 0
        try:
            prev_day = _shift_day(day, 1)
            if prev_day:
                prev_pool, _t = collector.fetch_zt_pool(collector.to_em_date(prev_day))
                prev_count = len(prev_pool)
        except Exception:
            prev_count = 0
        review = analyze.build_review(day, raw["stocks"], raw["broken"], raw["news"], llm_result,
                                      prev_count=prev_count)
        review.setdefault("date", day)
        review["generated_at"] = review.get("generated_at") or _now()
        review["mode"] = "llm" if llm_result else "rule"
        if llm_result and isinstance(llm_result, dict) and llm_result.get("_error"):
            review["llm_error"] = str(llm_result["_error"])[:300]
        review["news_window"] = len(raw["news"])
        review["sources"] = {
            "pool": "东方财富涨停/炸板池",
            "news": "新浪财经7x24 + 同花顺财经",
            "limit_up_total": raw.get("limit_up_total"),
            "fetched_at": raw.get("fetched_at"),
        }
        store.save_review(day, review)
        store.set_meta("last_review", _now())
        store.set_meta("last_review_date", day)
        _last_error = ""
        if EXPORT_DIR is not None:
            _spawn_after_sync(day)  # 仅当配置了导出目录才异步烘 HTML + 打包
        return review


def boot_sync(min_gap_seconds: int = 600) -> dict:
    """服务启动兜底：联网抓一次快讯，当日还没复盘就顺手生成。失败不拖累服务。"""
    out = {"ok": False, "day": "", "news": False, "review": False, "skipped": ""}
    try:
        now = datetime.now()
        if now.weekday() >= 5:
            out["skipped"] = "周末不抓"
            return out
        last = store.get_meta("boot_sync")
        if last:
            try:
                if (now - datetime.fromisoformat(last)).total_seconds() < min_gap_seconds:
                    out["skipped"] = "刚同步过"
                    return out
            except ValueError:
                pass
        store.set_meta("boot_sync", now.isoformat(timespec="seconds"))
        day = collector.guess_trade_date()
        out["day"] = day
        try:
            from . import proxypool
            proxypool.ensure()          # 开服务先把代理池检一遍，不可用就换源重拉
        except Exception as exc:
            store.set_meta("boot_sync_pool_error", str(exc)[:300])
        try:
            ws = sync_wallstreet(quiet=True)
            out["wallstreet"] = bool(ws.get("ok"))
        except Exception as exc:
            store.set_meta("boot_sync_ws_error", str(exc)[:300])
        try:
            sync_news(day)
            out["news"] = True
        except Exception as exc:  # 资讯源挂掉不影响复盘
            store.set_meta("boot_sync_news_error", str(exc)[:300])
        if not store.get_review(day):
            try:
                run_review(day)
                out["review"] = True
            except Exception as exc:
                store.set_meta("boot_sync_review_error", str(exc)[:300])
        out["ok"] = True
    except Exception as exc:
        store.set_meta("boot_sync_error", str(exc)[:300])
    return out


def get_or_build(day: str | None = None, allow_build: bool = True) -> tuple[dict | None, bool]:
    """先读库，没有则（可选）现采。返回 (review, built_now)。"""
    iso = collector.to_iso_date(day) if day else store.get_meta("last_review_date") or collector.guess_trade_date()
    cached = store.get_review(iso)
    if cached:
        return cached, False
    if not allow_build:
        return None, False
    return run_review(iso, with_llm=None), True


def status() -> dict:
    cfg = config.load()
    llm = _load_llm()
    out = {
        "token_configured": bool(cfg.get("token")),
        "llm_model": cfg.get("model") if cfg.get("token") else "",
        "llm_ready": bool(llm and hasattr(llm, "analyze_review")),
        "auto_llm": bool(cfg.get("auto_llm")),
        "scheduler": cfg.get("schedule"),
        "last_sync": store.get_meta("last_sync"),
        "last_review": store.get_meta("last_review"),
        "last_review_date": store.get_meta("last_review_date"),
        "today": datetime.now().strftime("%Y-%m-%d"),
        "last_error": _last_error,
        "stats": store.stats(),
    }
    try:
        from . import refresher
        out["refresher"] = refresher.get().status()
    except Exception as exc:
        out["refresher"] = {"error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}
    # 前端读的是 refresh.sync.running：同步跑在后台，前端靠它轮询收尾
    out["refresh"] = out["refresher"]
    out["review_build"] = review_state()
    return out


# ---------------------------------------------------------------- 后台资讯同步
# refresher 每 30 秒问一次「能不能刷」，这里负责把它变成一条后台线程，
# 顺带把状态记下来给面板看。轻量档只收快讯，不碰涨停池。
_deep_state = {"running": False, "last": "", "result": None, "error": ""}
_sync_mu = threading.RLock()
_sync_state = {"running": False, "started": 0.0, "finished": 0.0,
               "error": "", "added": None, "fetched": None, "pending": None}


def _fmt_ts(ts: float) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


def sync_running() -> bool:
    """后台资讯同步是否还在跑（同一时刻只允许一条，避免并发写库）。"""
    return bool(_sync_state["running"])


def sync_state() -> dict:
    return {
        "running": bool(_sync_state["running"]),
        "queued": bool(_sync_state.get("pending")),
        "started": _fmt_ts(_sync_state["started"]),
        "finished": _fmt_ts(_sync_state["finished"]),
        "error": _sync_state["error"],
        "added": _sync_state["added"],
        "fetched": _sync_state["fetched"],
    }


def scan_news_deep_async(day: str | None = None) -> bool:
    """后台跑一轮兜底扫描，已经开始就不再起一个。"""
    key = "deep"
    if _deep_state.get("running"):
        return False
    _deep_state["running"] = True

    def work():
        try:
            _deep_state["last"] = _now()
            _deep_state["result"] = scan_news_deep(day)
            _deep_state["error"] = ""
        except Exception as exc:
            _deep_state["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
        finally:
            _deep_state["running"] = False

    threading.Thread(target=work, name="zt-news-deep", daemon=True).start()
    return True


def sync_news_async(day: str | None = None, light: bool = True, hours: int | None = None,
                    queue_if_running: bool = False) -> bool:
    """后台拉一轮资讯，不阻塞刷新线程。已经开始就返回 False。

    手动刷新带 queue_if_running=True：若当前深度抓取还在跑，就记下这一轮，
    等它收尾后立刻按最新的勾选源再抓一次，不能让用户的点击消失。
    """
    job = {"day": day, "light": light, "hours": hours}
    with _sync_mu:
        if _sync_state["running"]:
            if queue_if_running:
                _sync_state["pending"] = job
            return False
        _sync_state.update(running=True, started=time.time(), error="",
                           added=None, fetched=None)

    def work():
        try:
            # 先跑一轮轻量的：2 秒内把最新几条落库，页面马上能看到新资讯；
            # 再去翻 24 小时全集（慢，后台慢慢补）。
            if not light:
                try:
                    sync_news(day, with_sectors=False, deep=False)
                except Exception:
                    pass
            res = sync_news(day, with_sectors=not light, deep=not light, hours=hours)
            if isinstance(res, dict):
                _sync_state["added"] = res.get("added")
                _sync_state["fetched"] = res.get("fetched")
            _auto_translate(20)
        except Exception as exc:
            _sync_state["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
            try:
                store.set_meta("refresher_error",
                               "%s news %s" % (_now(), _sync_state["error"])[:300])
            except Exception:
                pass
        finally:
            with _sync_mu:
                _sync_state["running"] = False
                _sync_state["finished"] = time.time()
                pending = _sync_state.get("pending")
                _sync_state["pending"] = None
                if pending:
                    # 请求在深度抓取进行中到来：收尾后立即执行，保证勾选源被重新抓。
                    try:
                        sync_news_async(**pending)
                    except Exception:
                        pass

    threading.Thread(target=work, name="zt-news-sync", daemon=True).start()
    return True


def _spawn_translate(items: list[dict]) -> None:
    """把这一轮新入库的外语条目标题+摘要丢进翻译线程。"""
    texts = []
    for it in items or []:
        for key in ("title", "summary"):
            txt = str(it.get(key) or "").strip()
            if txt:
                texts.append(txt)
    if not texts:
        return

    def work():
        from . import translate as _tr
        seen = set()
        for txt in texts:
            try:
                if txt in seen or not _tr.is_foreign(txt):
                    continue
                seen.add(txt)
                if store.get_translation(_tr.key_of(txt)):
                    continue
                _tr.translate(txt)
            except Exception:
                continue

    threading.Thread(target=work, name="zt-tr-ingest", daemon=True).start()


def _auto_translate(limit: int = 12) -> int:
    """顺手把最近的英文标题（华尔街日报那些）译成中文，翻过的不重复翻。"""
    done = 0
    try:
        from . import translate as _tr
        rows = store.get_ws_news(limit=14) or []
    except Exception:
        return 0
    for it in rows:
        if done >= limit:
            break
        title = str(it.get("title") or "")
        if not title or not _tr.key_of(title):
            continue
        try:
            if store.get_translation(_tr.key_of(title)):
                continue
            if _tr.translate(title):
                done += 1
        except Exception:
            continue
    return done

_review_state = {"running": False, "started": 0.0, "finished": 0.0,
                 "error": "", "day": "", "ok": False}


def review_state() -> dict:
    return dict(_review_state)


def run_review_async(day: str | None = None, with_llm: bool | None = None) -> bool:
    """后台生成复盘：已经开始就不再起一个。前端拿 review_build.running 轮询。"""
    if _review_state["running"]:
        return False
    _review_state.update(running=True, started=time.time(), finished=0.0,
                         error="", day=day or "", ok=False)

    def work():
        try:
            run_review(day, with_llm=with_llm)
            _review_state["ok"] = True
        except Exception as exc:
            _review_state["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
        finally:
            _review_state["running"] = False
            _review_state["finished"] = time.time()

    threading.Thread(target=work, name="zt-review", daemon=True).start()
    return True
