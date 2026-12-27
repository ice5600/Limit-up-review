# -*- coding: utf-8 -*-
"""轻量并发：只用原生线程。

嵌入式 / Chaquopy 的解释器里，主线程返回后 atexit 已经跑过，
这时再创建 ThreadPoolExecutor 会抛 "can't register atexit after shutdown"，
整个任务直接失败。这里用线程分批代替，结果按输入顺序返回，失败给 None。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Iterable


def run_all(fn: Callable[[Any], Any], items: Iterable[Any], workers: int = 6,
            budget: float = 20.0, timeout: float = 12.0) -> list:
    items = list(items)
    if not items:
        return []
    results: list = [None] * len(items)
    lock = threading.Lock()
    started = time.time()

    def wrap(i: int, it: Any) -> None:
        try:
            value = fn(it)
        except Exception:
            value = None
        with lock:
            results[i] = value

    workers = max(1, int(workers))
    idx = 0
    while idx < len(items):
        left_budget = budget - (time.time() - started)
        if left_budget <= 0:
            break
        batch = []
        for i in range(idx, min(idx + workers, len(items))):
            t = threading.Thread(target=wrap, args=(i, items[i]), daemon=True)
            batch.append(t)
            t.start()
        for t in batch:
            left = min(timeout, max(0.2, budget - (time.time() - started)))
            t.join(left)
        idx += workers
    return results
