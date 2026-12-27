# -*- coding: utf-8 -*-
"""App 内嵌启动器：把数据/网页目录指到 App 私有目录，然后在后台线程跑 HTTP 服务。

由 PanelService 通过 Python.getModule("boot") 触发（模块顶层代码即执行）。

启动顺序刻意改成「先起 HTTP，再起定时任务」：
  只要 Python 活着，面板就一定能打开；资讯/板块刷新失败只影响内容新鲜度，
  不会让 127.0.0.1:8770 一直 connection refused。
  现场信息全部追加写到 data/boot.log，手机打不开时把这段读出来就知道卡在哪。
"""
import os
import threading
import time
import traceback


def _home():
    try:
        from com.chaquo.python import Python
        ctx = Python.getPlatform().getApplication()
        return str(ctx.getFilesDir())
    except Exception:
        return os.environ.get("ZT_HOME") or os.getcwd()


_HOME = _home()
_DATA = os.environ.get("ZT_DATA_DIR") or os.path.join(_HOME, "data")
os.environ["ZT_DATA_DIR"] = _DATA
os.environ["ZT_WEB_DIR"] = os.environ.get("ZT_WEB_DIR") or os.path.join(_HOME, "web")
os.environ["ZT_NO_EXPORT"] = "1"   # App 内不跑 make_offline 子进程、不乱写 MT2
try:
    os.makedirs(_DATA, exist_ok=True)
except Exception:
    pass

LOG_PATH = os.path.join(_DATA, "boot.log")


LOG_ENABLED = False      # 启动/运行日志总开关：默认全静音，排查问题时改 True


def log(msg: str) -> None:
    if not LOG_ENABLED:
        return
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), str(msg).replace("\n", " | ")[:400])
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass
    try:
        print(line, flush=True)
    except Exception:
        pass


log("boot.py start · home=%s · port=%s" % (_HOME, os.environ.get("ZT_PORT") or 8770))

from app import server  # noqa: E402  必须在环境变量就绪后导入

PORT = int(os.environ.get("ZT_PORT") or 8770)
def _serve() -> None:
    """HTTP 服务：端口被上一轮残留占着就等一会儿重试，最多 10 次。"""
    for attempt in range(1, 11):
        try:
            httpd = server.make_server("127.0.0.1", PORT)
        except OSError as exc:
            log("bind %d 失败(%s)，第 %d 次重试" % (PORT, exc, attempt))
            time.sleep(2.0)
            continue
        except Exception:
            log("make_server 异常:\n" + traceback.format_exc())
            time.sleep(2.0)
            continue
        log("HTTP listening on 127.0.0.1:%d" % PORT)
        try:
            httpd.serve_forever()
        except Exception:
            log("serve_forever 退出:\n" + traceback.format_exc())
        return
    log("端口 %d 始终绑定失败，服务放弃启动" % PORT)


def _extras() -> None:
    """定时任务 + 动态刷新：失败只记日志，绝不影响面板本身。"""
    try:
        from app import pipeline
        pipeline._export_snapshot = lambda day=None: None
        pipeline._pack_snapshot = lambda day=None: None
    except Exception:
        log("pipeline 打桩失败:\n" + traceback.format_exc())
    try:
        from app.scheduler import DailyScheduler
        DailyScheduler().start()
        log("DailyScheduler started")
    except Exception:
        log("DailyScheduler 失败:\n" + traceback.format_exc())
    try:
        # 资讯保留 2 天：开 App 先清一次最早的那天（第 3 天删第 1 天）
        from app import store
        log("prune: %s" % (store.prune(store.NEWS_KEEP_DAYS),))
    except Exception:
        log("prune 失败:\n" + traceback.format_exc())
    try:
        from app import refresher
        refresher.start()
        log("refresher started")
    except Exception:
        log("refresher 失败:\n" + traceback.format_exc())


_http_thread = None


def ensure_http() -> bool:
    """端口没通就把 HTTP 线程补起来（PanelService 在 Python 活着但 8770 不监听时调用）。"""
    global _http_thread
    import socket
    try:
        s = socket.socket()
        s.settimeout(0.4)
        alive = s.connect_ex(("127.0.0.1", PORT)) == 0
        s.close()
        if alive:
            log("ensure_http: %d 已在监听" % PORT)
            return True
    except Exception:
        pass
    if _http_thread is not None and _http_thread.is_alive():
        log("ensure_http: 线程仍在跑，等它自己重试 bind")
        return False
    _http_thread = threading.Thread(target=_serve, name="zt-http", daemon=False)
    _http_thread.start()
    log("ensure_http: 已重新拉起 HTTP 线程")
    return True


_http_thread = threading.Thread(target=_serve, name="zt-http", daemon=False)
_http_thread.start()
threading.Thread(target=_extras, name="zt-extras", daemon=True).start()
