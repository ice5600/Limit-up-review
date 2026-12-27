# -*- coding: utf-8 -*-
"""24 小时动态刷新：后台把 01-04 四个窗口要的数据一直烘热。

01 全球市场  -> global_market 缓存
02 资讯动态  -> 每 1 分钟拉一次国内快讯（外盘后台慢补）
03 涨停分析  -> 交易时段每 60 秒重取涨停池（有涨停才建快照）
04 板块行情  -> 每 20 秒刷概念板块 + 经济数据 + 异动

App 里没有终端、没人点，也照样自己转；服务端缓存永远是热的，
打开页面就是最新数据，不用等抓取。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime

from . import collector, config, global_market, markets, pipeline, store

_TICK = 5.0
_last = {"news": 0.0, "news_full": 0.0, "boards": 0.0, "global": 0.0, "review": 0.0,
         "tz": 0.0, "prune": 0.0, "deep": 0.0, "translate": 0.0, "gd": 0.0,
         "funds": 0.0, "cal": 0.0}
_errors = {"news": "", "boards": "", "global": "", "review": "", "proxy": "", "translate": ""}


class Refresher:
    def __init__(self, news_gap: int = 45, boards_gap: int = 40,
                 global_gap: int = 40, review_gap: int = 90, tz_gap: int = 600,
                 idle_review_gap: int = 600, prune_gap: int = 3600,
                 proxy_gap: int = 0, news_full_gap: int = 900, proxy_auto: bool = False,
                 translate_gap: int = 5):
        self.news_gap = news_gap
        self.boards_gap = boards_gap
        self.global_gap = global_gap
        self.review_gap = review_gap
        self.tz_gap = tz_gap
        self.idle_review_gap = idle_review_gap
        self.prune_gap = prune_gap
        self.deep_gap = 1200
        self.proxy_gap = proxy_gap
        self.proxy_auto = proxy_auto
        # 深度回补：每 10 分钟把整整一天（约 24 小时）的资讯重扫一遍，
        # 把轻量轮询漏掉的整段（比如 8:00→17:00 之间的空窗）补齐。
        self.news_full_gap = news_full_gap
        # 外语资讯自动翻译：后台每 5 秒补一批（并发 6 路，直连不通自动走代理），直到全部翻完
        self.translate_gap = translate_gap
        self._tr_busy = False
        self._open_key = ""          # 开盘自动抓取：当日已触发的时点（9:15/9:25/9:30）
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last = dict(_last)
        self.last["proxy"] = time.time()      # 代理池从启动时刻起算，别一上来就刷
        self.errors = dict(_errors)

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        # 每次打开软件：把所有任务的计时清零 → 第一个 tick（5 秒内）就全量刷一遍，
        # 不用等 45/90/900 秒的间隔，打开就是最新数据。
        self.kickstart()
        self._thread = threading.Thread(target=self._loop, name="zt-refresher", daemon=True)
        self._thread.start()
        # 全市场股票名单预热：搜个股要能按名字搜到任何一只
        threading.Thread(target=self._warm_stocks, name="zt-stock-index", daemon=True).start()

    def kickstart(self) -> dict:
        """打开软件时调用：把所有 last 归零，下一次 tick 立刻全量刷新。

        含代理池（外媒抓取兜底）与翻译任务，保证「一打开就是最新的」。
        """
        for k in self.last:
            self.last[k] = 0.0
        self.errors.update({k: "" for k in self.errors})
        return {"kickstart": True, "at": datetime.now().isoformat(timespec="seconds")}

    @staticmethod
    def _warm_stocks() -> None:
        try:
            from . import quotes
            quotes.warm()
        except Exception:
            pass

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # 后台任务绝不允许把服务带崩
                store.set_meta("refresher_error", f"{datetime.now().isoformat(timespec='seconds')} {exc}"[:300])
            self._stop.wait(_TICK)

    # ---------------------------------------------------------------- 一次调度
    def tick(self, now_ts: float | None = None) -> dict:
        now_ts = now_ts or time.time()
        today = datetime.now().strftime("%Y-%m-%d")
        did = []

        # 开盘自动抓取：交易日 9:15（集合竞价开始）/ 9:25（竞价结束）/ 9:30（连续竞价）
        # 到点立刻清缓存抓一次「概念板块 + 低估值板块」，不等 40 秒轮询，也不用用户点刷新。
        try:
            _dt = datetime.fromtimestamp(now_ts)
            if _dt.weekday() < 5:
                _hm = _dt.hour * 100 + _dt.minute
                if _hm in (915, 925, 930):
                    _okey = _dt.strftime("%Y-%m-%d") + "|" + str(_hm)
                    if self._open_key != _okey:
                        self._open_key = _okey
                        try:
                            markets.kick_open()
                        except Exception:
                            pass
                        self.last["boards"] = 0.0
                        self.last["global"] = 0.0
                        did.append("open_kick")
        except Exception:
            pass

        # 开盘到闭市（9:15-15:05，工作日）：概念/低估值板块 15 秒一轮持续抓；
        # 盘后/夜间保持 40 秒一轮（没必要高频空转）。
        _trading = _in_trading(now_ts)
        _mk_gap = 15.0 if _trading else self.boards_gap
        if now_ts - self.last["boards"] >= _mk_gap:
            self.last["boards"] = now_ts
                # 概念 + 行业混排榜，和低估值窗口共用同一份实时行情。
            did.append(self._safe("boards", lambda: markets.concept_boards(30, force=True)))

        # 01 全球市场已下线：同样这 20 秒改去烘 04 板块行情（同花顺板块 + 美股 + 北交所）
        if now_ts - self.last["global"] >= _mk_gap:
            self.last["global"] = now_ts
            did.append(self._safe("global", lambda: markets.build_markets(today)))

        # 产业板块（全球产业 + 经济指标 + 亚太）：后台先烘热，不会打开窗口还要等
        if now_ts - self.last.get("gd", 0.0) >= 30:
            self.last["gd"] = now_ts
            threading.Thread(target=_warm_gd, name="zt-gd", daemon=True).start()

        # 05 基金窗口：后台预热快照，点开就是现成的（60 秒一次）
        if now_ts - self.last.get("funds", 0.0) >= 60:
            self.last["funds"] = now_ts
            threading.Thread(target=_warm_funds, name="zt-funds", daemon=True).start()

        # 01 投资日历：官方日程每 5 分钟对齐一次（规则部分本身是纯计算）
        if now_ts - self.last.get("cal", 0.0) >= 300:
            self.last["cal"] = now_ts
            threading.Thread(target=_warm_cal, name="zt-cal", daemon=True).start()

        # 深度回补优先：整段 24 小时重扫，把空窗补齐（不删旧数据，只增量叠加）。
        # 先判它，避免每 20 秒的轻量轮询一直占着 sync，深度回补永远排不上队。
        started_deep = False
        if now_ts - self.last["news_full"] >= self.news_full_gap:
            if not pipeline.sync_running():
                self.last["news_full"] = now_ts
                pipeline.sync_news_async(today, light=False)    # 一次拉满一整天
                did.append("news_full")
                started_deep = True

        if not started_deep and now_ts - self.last["news"] >= self.news_gap:
            self.last["news"] = now_ts
            if not pipeline.sync_running():
                pipeline.sync_news_async(today, light=True)     # 20 秒：只补最近
                did.append("news")

        # 资讯分级：L2 新浪全文库兜底 + L3 研报，10 分钟扫一轮
        if now_ts - self.last["deep"] >= self.deep_gap:
            self.last["deep"] = now_ts
            pipeline.scan_news_deep_async(today)
            did.append("deep")

        # 03 涨停分析：交易时段 60 秒一刷（盘中新封板），收盘后也每 5 分钟重算一次
        gap = self.review_gap if _in_trading(now_ts) else self.idle_review_gap
        if now_ts - self.last["review"] >= gap:
            self.last["review"] = now_ts
            did.append(self._safe("review", lambda: pipeline.run_review(today, with_llm=False)))

        # 只留最近 3 天：第 4 天起把最早的数据删掉（资讯/快照/复盘）
        # 免费代理池改为「按需触发」：以前每 30 分钟空转验证 900 个免费代理
        # （实测命中率仅 0.2%，单轮 24~230 秒，占满 CPU 还掉电），
        # 现在只在「真的抓外媒且直连失败」时由 proxypool.get() 自己拉一次。
        # 想强制预热就把 proxy_gap 设成 >0 的正数并打开 auto 开关。
        if self.proxy_gap and self.proxy_auto and now_ts - self.last["proxy"] >= self.proxy_gap:
            self.last["proxy"] = now_ts
            did.append(self._safe("proxy", _refresh_proxy))

        # 英文资讯自动翻译：Benzinga / Reuters / CNBC 这些一律后台批量补中译
        if now_ts - self.last["translate"] >= self.translate_gap and not self._tr_busy:
            self.last["translate"] = now_ts
            self._tr_busy = True
            threading.Thread(target=self._warm_translate, name="zt-translate",
                             daemon=True).start()
            did.append("translate")

        if now_ts - self.last["prune"] >= self.prune_gap:
            self.last["prune"] = now_ts
            # 资讯保留最近几天（store.NEWS_KEEP_DAYS），更早的整段删掉
            did.append(self._safe("prune", lambda: store.prune(store.NEWS_KEEP_DAYS)))

        return {"did": did, "at": datetime.now().isoformat(timespec="seconds")}

    def _warm_translate(self) -> None:
        try:
            from . import translate as _tr
            if _tr.warm(limit=30, workers=2):
                self.errors["translate"] = ""
        except Exception as exc:
            self.errors["translate"] = str(exc)[:200]
        finally:
            self._tr_busy = False

    def _safe(self, key: str, fn):
        try:
            fn()
            self.errors[key] = ""
            return key
        except Exception as exc:
            self.errors[key] = str(exc)[:200]
            return key + "!"

    # ---------------------------------------------------------------- 状态
    def status(self) -> dict:
        return {
            "enabled": bool(self._thread and self._thread.is_alive()),
            "gaps": {"news": self.news_gap, "boards": self.boards_gap,
                     "global": self.global_gap, "review": self.review_gap},
            "last": {k: _fmt(v) for k, v in self.last.items()},
            "errors": {k: v for k, v in self.errors.items() if v},
            "sync": pipeline.sync_state(),
        }


def _warm_gd():
    try:
        from . import globaldata
        globaldata.snapshot(force=True)
    except Exception:
        pass


_FUNDS_WARM = {"running": False}


def _warm_funds():
    if _FUNDS_WARM["running"]:
        return
    _FUNDS_WARM["running"] = True
    try:
        from . import funds
        funds.snapshot()
    except Exception:
        pass
    finally:
        _FUNDS_WARM["running"] = False


_CAL_WARM = {"running": False}


def _warm_cal():
    if _CAL_WARM["running"]:
        return
    _CAL_WARM["running"] = True
    try:
        from . import calendar_events
        calendar_events.snapshot()
    except Exception:
        pass
    finally:
        _CAL_WARM["running"] = False


def _refresh_proxy():
    from . import proxypool
    st = proxypool.ensure()
    return {"alive": len(st.get("alive") or [])}


def _in_trading(now_ts: float) -> bool:
    now = datetime.fromtimestamp(now_ts)
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return 9 * 60 + 15 <= minutes <= 15 * 60 + 5


def _fmt(ts: float) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


_REF: Refresher | None = None


def get() -> Refresher:
    global _REF
    if _REF is None:
        _REF = Refresher()
    return _REF


def start() -> Refresher:
    r = get()
    r.start()
    return r


def kickstart() -> dict:
    """已启动的刷新器立即全量重刷一次（App 从后台回到前台时调用）。"""
    r = get()
    if not (r._thread and r._thread.is_alive()):
        r.start()
    return r.kickstart()
