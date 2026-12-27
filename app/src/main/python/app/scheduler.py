"""收盘定时任务：每个交易日 15:05（可配）自动同步资讯 + 生成复盘。"""
from __future__ import annotations

import threading
import time
from datetime import datetime

from . import config, pipeline, store


class DailyScheduler:
    def __init__(self, on_job=None):
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._on_job = on_job
        self.last_run_key = ""

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="daily-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _parse(self, hhmm: str) -> tuple[int, int]:
        try:
            h, m = hhmm.strip().split(":")
            return int(h), int(m)
        except Exception:
            return 15, 5

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # 定时任务不允许把进程带崩
                store.set_meta("scheduler_error", f"{datetime.now().isoformat(timespec='seconds')} {exc}"[:300])
            self._stop.wait(30)

    def tick(self, now: datetime | None = None) -> bool:
        now = now or datetime.now()
        if now.weekday() >= 5:  # 周末不跑
            return False
        hh, mm = self._parse(config.load().get("schedule") or "15:05")
        if (now.hour, now.minute) < (hh, mm):
            return False
        key = now.strftime("%Y-%m-%d")
        if self.last_run_key == key:
            return False
        self.last_run_key = key
        try:
            pipeline.sync_news()
            day = pipeline.collector.guess_trade_date(key)
            pipeline.run_review(day)
            store.set_meta("last_auto_run", datetime.now().isoformat(timespec="seconds"))
        finally:
            if key != datetime.now().strftime("%Y-%m-%d"):
                self.last_run_key = ""
        if self._on_job:
            try:
                self._on_job(key)
            except Exception:
                pass
        return True

    def next_run_hint(self) -> str:
        hh, mm = self._parse(config.load().get("schedule") or "15:05")
        return f"{hh:02d}:{mm:02d}"
