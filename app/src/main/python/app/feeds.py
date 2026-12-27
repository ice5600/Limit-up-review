"""补充快讯源：金十数据 / 华尔街见闻 / 东方财富 / 富途牛牛 / 央视新闻 / 第一财经 / 巨潮公告。

全部走 netlimit（伪装浏览器 + 按主机限速 + 失败退避），单源失败不影响其他源。
返回结构与 collector 一致：id / ts / date / title / summary / source / url / tags。
"""
from __future__ import annotations

import gzip
import html
import json
import re
from datetime import datetime

from . import netlimit

JIN10_API = "https://flash-api.jin10.com/get_flash_list?channel=-8200&vip=1"
WSCN_API = ("https://api-one-wscn.awtmt.com/apiv1/content/lives"
            "?channel=global-channel&limit=%d&client=pc")
EM_FLASH = "https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_%d_.html"
FUTU_API = "https://news.futunn.com/news-site-api/main/get-flash-list?pageSize=%d&lang=0"
EM_NOTICE = ("https://np-anotice-stock.eastmoney.com/api/security/ann"
             "?sr=-1&page_size=%d&page_index=1&ann_type=A&client_source=web&f_node=0")
CCTV_HOME = "https://news.cctv.com/"
CCTV_CHANNELS = ("", "china/", "world/", "finance/")
YICAI_LIST = "https://www.yicai.com/news/"

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\n\u3000]+")


def _clean(s) -> str:
    s = _TAG_RE.sub("", str(s or ""))
    s = html.unescape(s)
    return _WS_RE.sub(" ", s).strip()


def _ts(v) -> str:
    """多形态时间统一成 'YYYY-MM-DD HH:MM:SS'。"""
    if v in (None, "", 0, "0"):
        return ""
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
        try:
            n = float(v)
            if n > 1e12:
                n /= 1000.0
            return datetime.fromtimestamp(n).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return ""
    s = str(v).strip().replace("/", "-").replace("T", " ")
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})[ ]?(\d{1,2})?:?(\d{1,2})?:?(\d{1,2})?", s)
    if not m:
        return ""
    y, mo, d = m.group(1), m.group(2), m.group(3)
    hh, mm, ss = m.group(4) or "00", m.group(5) or "00", m.group(6) or "00"
    return "%s-%02d-%02d %02d:%02d:%02d" % (y, int(mo), int(d), int(hh), int(mm), int(ss))


def _item(sid, ts, title, summary, source, url="", tags=None) -> dict | None:
    ts = _ts(ts)
    title = _clean(title)
    summary = _clean(summary)
    if not title and summary:
        title = summary[:120]
    if not ts or not title:
        return None
    if len(title) < 6:
        return None
    return {
        "id": "%s:%s" % (sid, abs(hash((title, ts))) % 10 ** 12),
        "ts": ts,
        "date": ts[:10],
        "title": title[:160],
        "summary": summary if len(summary) > 0 else "",
        "source": source,
        "url": url or "",
        "tags": list(tags or []),
    }


def _get(url, ref="", extra=None, timeout=10):
    try:
        return netlimit.get_text(url, referer=ref, timeout=timeout, extra=extra)
    except Exception:
        return ""


def _post(url, data: bytes, ref="", extra=None, timeout=12) -> str:
    """伪装浏览器的 POST（巨潮公告查询必须 POST：GET 一律 500）。"""
    import urllib.request

    def _fetch():
        h = netlimit.headers(url, referer=ref, extra=extra)
        req = urllib.request.Request(url, data=data, headers=h)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return raw

    try:
        raw = netlimit.call(_fetch, url, retries=1, timeout=timeout)
    except Exception:
        return ""
    return raw.decode("utf-8", "replace") if raw else ""


# ---------------------------------------------------------------- 金十数据
def jin10(limit: int = 60) -> list[dict]:
    txt = _get(JIN10_API, "https://www.jin10.com/",
               {"x-app-id": "bVBF4FyRTn5NJF5n", "x-version": "1.0.0"})
    if not txt:
        return []
    try:
        rows = json.loads(txt).get("data") or []
    except Exception:
        return []
    out = []
    for r in rows[:max(1, limit)]:
        d = r.get("data") or {}
        if not isinstance(d, dict):
            continue
        body = _clean(d.get("content") or "")
        title = _clean(d.get("title") or "") or body
        if not body and not title:
            continue
        # 内容里的【标题】优先做标题，其余做摘要
        m = re.match(r"【([^】]{4,60})】(.*)", body, re.S)
        if m:
            title, body = m.group(1), m.group(2)
        it = _item("jin10", r.get("time"), title, body, "金十数据")
        if it:
            if r.get("important"):
                it["tags"] = ["重点"]
            out.append(it)
    return out


# ---------------------------------------------------------------- 华尔街见闻
def wallstreetcn(limit: int = 40) -> list[dict]:
    txt = _get(WSCN_API % max(1, limit), "https://wallstreetcn.com/")
    if not txt:
        return []
    try:
        rows = (json.loads(txt).get("data") or {}).get("items") or []
    except Exception:
        return []
    out = []
    for r in rows:
        body = _clean(r.get("content_text") or r.get("content") or "")
        title = _clean(r.get("title") or "") or body
        m = re.match(r"【([^】]{4,60})】(.*)", body, re.S)
        if m:
            title, body = m.group(1), m.group(2)
        it = _item("wscn", r.get("display_time"), title, body, "华尔街见闻",
                   r.get("uri") or "")
        if it:
            out.append(it)
    return out


# ---------------------------------------------------------------- 东方财富快讯
def eastmoney_flash(pages: int = 2) -> list[dict]:
    out = []
    for pg in range(1, max(1, pages) + 1):
        txt = _get(EM_FLASH % pg, "https://kuaixun.eastmoney.com/")
        if not txt:
            continue
        m = re.search(r"ajaxResult\s*=\s*(\{.*\})\s*;?\s*$", txt, re.S)
        if not m:
            continue
        try:
            rows = json.loads(m.group(1)).get("LivesList") or []
        except Exception:
            continue
        for r in rows:
            body = _clean(r.get("digest") or "")
            title = _clean(r.get("title") or "") or body
            mm = re.match(r"【([^】]{4,80})】(.*)", body, re.S)
            if mm:
                title, body = mm.group(1), mm.group(2)
            it = _item("emkx", r.get("showtime"), title, body,
                       "东方财富", r.get("url_w") or "")
            if it:
                out.append(it)
    return out


# ---------------------------------------------------------------- 富途牛牛
def futu(limit: int = 60) -> list[dict]:
    txt = _get(FUTU_API % max(1, limit), "https://news.futunn.com/")
    if not txt:
        return []
    try:
        rows = ((json.loads(txt).get("data") or {}).get("data") or {}).get("news") or []
    except Exception:
        return []
    out = []
    for r in rows:
        body = _clean(r.get("content") or "")
        title = _clean(r.get("title") or "") or body
        m = re.match(r"【([^】]{4,60})】(.*)", body, re.S)
        if m:
            title, body = m.group(1), m.group(2)
        it = _item("futu", r.get("time"), title, body, "富途牛牛", r.get("detailUrl") or "")
        if it:
            out.append(it)
    return out


# ---------------------------------------------------------------- 巨潮资讯（交易所披露原文）
CNINFO_QUERY = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
CNINFO_REF = "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search"


def _cninfo_page(column: str, page: int = 1, size: int = 30) -> list[dict]:
    import urllib.parse
    payload = urllib.parse.urlencode({
        "pageNum": str(page), "pageSize": str(size), "column": column,
        "tabName": "fulltext", "plate": "", "stock": "", "searchkey": "",
        "secid": "", "category": "", "trade": "", "seDate": "",
        "sortName": "", "sortType": "", "isHLtitle": "true",
    }).encode()
    txt = _post(CNINFO_QUERY, payload, ref=CNINFO_REF, extra={
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Origin": "https://www.cninfo.com.cn",
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*",
    })
    if not txt:
        return []
    try:
        return json.loads(txt).get("announcements") or []
    except Exception:
        return []


def cninfo_notice(limit: int = 40) -> list[dict]:
    """巨潮资讯：深市 + 沪市最新公告（交易所指定披露原文）。"""
    out: list[dict] = []
    seen: set[str] = set()
    for column in ("szse", "sse"):
        for row in _cninfo_page(column, 1, max(20, limit)):
            aid = str(row.get("announcementId") or "")
            if not aid or aid in seen:
                continue
            seen.add(aid)
            code = _clean(row.get("secCode") or "")
            name = _clean(row.get("secName") or "")
            title = _clean(row.get("announcementTitle") or row.get("shortTitle") or "")
            if not title:
                continue
            if name and name not in title:
                title = "%s(%s)：%s" % (name, code, title)
            ts = ""
            try:
                ts = datetime.fromtimestamp(int(row.get("announcementTime") or 0) / 1000.0
                                            ).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                ts = ""
            adj = str(row.get("adjunctUrl") or "")
            url = ("http://static.cninfo.com.cn/" + adj) if adj else ""
            it = _item("cninfo", ts, title, "", "巨潮资讯", url)
            if it:
                out.append(it)
            if len(out) >= limit:
                return out
    return out


# ---------------------------------------------------------------- 老虎资讯
LAOHU_NEWS = "https://stock-news.laohu8.com/news/list?count=%d&lang=zh_cn"


def laohu(limit: int = 40) -> list[dict]:
    """老虎社区资讯（lang=zh_cn 时返回中文流，含老虎资讯综合/同花顺/蓝鲸等转载）。"""
    txt = _get(LAOHU_NEWS % max(10, limit), "https://www.laohu8.com/news/")
    if not txt:
        return []
    try:
        rows = json.loads(txt).get("items") or []
    except Exception:
        return []
    out = []
    for r in rows:
        title = _clean(r.get("title") or r.get("translate_title") or "")
        body = _clean(r.get("summary") or "")
        m = re.match(r"【([^】]{4,80})】(.*)", body, re.S)
        if m:
            title, body = title or m.group(1), m.group(2)
        it = _item("laohu", r.get("pubTime") or r.get("pubTimestamp"), title, body,
                   "老虎资讯", r.get("url") or "")
        if not it:
            continue
        media = _clean(r.get("media") or "")
        if media:
            it["tags"] = [media]
        out.append(it)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- 央视新闻
_CCTV_ART = re.compile(
    r'href="(https?://[a-z0-9.]*cctv\.com/(\d{4}/\d{2}/\d{2}/ARTI[^"]+\.shtml))"'
    r'[^>]*>\s*([^<>]{6,80}?)\s*<')


def cctv(limit: int = 40) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for ch in CCTV_CHANNELS:
        txt = _get(CCTV_HOME + ch, "https://news.cctv.com/", timeout=8)
        if not txt:
            continue
        for full, path, title in _CCTV_ART.findall(txt):
            if path in seen:
                continue
            seen.add(path)
            # 2026/12/11/ARTIxxx261211.shtml → 链接里只有日期，时分补当前时刻
            m = re.match(r"(\d{4})/(\d{2})/(\d{2})/", path)
            if not m:
                continue
            now = datetime.now()
            ts = "%s-%s-%s %s" % (m.group(1), m.group(2), m.group(3),
                                  now.strftime("%H:%M:%S")
                                  if m.group(2) == now.strftime("%m") and m.group(3) == now.strftime("%d")
                                  else "09:00:00")
            it = _item("cctv", ts, title, "", "央视新闻", full)
            if it:
                out.append(it)
        if len(out) >= limit:
            break
    return out[:max(1, limit)]


# ---------------------------------------------------------------- 第一财经
_YICAI_A = re.compile(r'<a href="(/news/\d{6,}\.html)"[^>]*class="[^"]*f-db[^"]*"[^>]*>(.*?)</a>',
                      re.S)
_YICAI_T = re.compile(r'class="f-toe"[^>]*>([^<]{6,120})<')
_YICAI_D = re.compile(r"(2026-\d{2}-\d{2}[ ]?\d{2}:\d{2})")
_YICAI_REL = re.compile(r"\s*(?:\d+\s*(?:秒|分钟|小时|天)前|刚刚|昨天|前天|\d{1,2}-\d{1,2})\s*$")


def yicai(limit: int = 40) -> list[dict]:
    txt = _get(YICAI_LIST, "https://www.yicai.com/", timeout=12)
    if not txt:
        return []
    out = []
    for href, block in _YICAI_A.findall(txt)[:max(1, limit) * 2]:
        tm = _YICAI_T.search(block)
        title = _YICAI_REL.sub("", _clean(tm.group(1) if tm else _TAG_RE.sub("", block)))
        dm = _YICAI_D.search(block)
        ts = dm.group(1) + ":00" if dm else ""
        if not ts:
            # 首页没带时间：用今天日期兜住，排序时不会跑到最前面
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        it = _item("yicai", ts, title, "", "第一财经", "https://www.yicai.com" + href)
        if it:
            out.append(it)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- 汇通网（首页 7x24 直播流）
_FX_HOME = "https://www.fx678.com/"
_FX_A = re.compile(
    r'<span>\s*(\d{1,2}:\d{2})\s*</span>\s*<a href="(https://news\.fx678\.com/(\d{8})\d+\.shtml)"'
    r'[^>]*>(.*?)</a>', re.S)


def fx678(limit: int = 40) -> list[dict]:
    txt = _get(_FX_HOME, "https://www.fx678.com/", timeout=12)
    if not txt:
        return []
    out = []
    for hm, url, ymd, body in _FX_A.findall(txt):
        body = _clean(body)
        if not body:
            continue
        m = re.match(r"【([^】]{4,80})】(.*)", body, re.S)
        title, summary = (m.group(1), m.group(2)) if m else (body, "")
        ts = "%s-%s-%s %s:00" % (ymd[:4], ymd[4:6], ymd[6:8],
                                 hm if len(hm) == 5 else hm.zfill(5))
        it = _item("fx678", ts, title, summary, "汇通网", url)
        if it:
            out.append(it)
        if len(out) >= limit:
            break
    return out


SINA_ROLL = ("https://feed.mix.sina.com.cn/api/roll/get?pageid=153&lid=2509"
             "&num=%d&page=%d")
EM_NEWS = ("https://np-listapi.eastmoney.com/comm/web/getNewsByColumns?"
           "client=web&biz=web_news_col&column=350&order=1&needInteractData=0"
           "&page_index=1&page_size=%d&req_trace=1")


def sina_roll(limit: int = 40) -> list[dict]:
    """新浪财经滚动新闻（媒体解读/深度稿，和 7x24 快讯互补）。"""
    out = []
    for page in (1, 2):
        txt = _get(SINA_ROLL % (min(limit, 50), page), "https://finance.sina.com.cn/", timeout=10)
        if not txt:
            break
        try:
            data = json.loads(txt)
        except Exception:
            break
        rows = ((data.get("result") or {}).get("data") or [])
        if not rows:
            break
        for r in rows:
            it = _item("sinaroll", r.get("ctime"), r.get("title"),
                       r.get("intro") or r.get("summary") or "", "新浪财经",
                       r.get("url") or "", ["滚动"])
            if it:
                out.append(it)
        if len(out) >= limit:
            break
    return out[:limit]


def eastmoney_news(limit: int = 40) -> list[dict]:
    """东方财富要闻（编辑精选，覆盖 7x24 快讯之外的政策/产业稿）。"""
    txt = _get(EM_NEWS % min(limit, 50), "https://finance.eastmoney.com/", timeout=10)
    if not txt:
        return []
    try:
        data = json.loads(txt)
    except Exception:
        return []
    rows = ((data.get("data") or {}).get("list") or [])
    out = []
    for r in rows:
        it = _item("emnews", r.get("showTime"), r.get("title"), r.get("summary") or "",
                   "东方财富要闻", r.get("uniqueUrl") or r.get("url") or "", ["要闻"])
        if it:
            out.append(it)
        if len(out) >= limit:
            break
    return out


ALL_FETCHERS = (
    ("金十数据", jin10),
    ("华尔街见闻", wallstreetcn),
    ("东方财富", eastmoney_flash),
    ("富途牛牛", futu),
    ("巨潮资讯", cninfo_notice),
    ("央视新闻", cctv),
    ("第一财经", yicai),
    ("汇通网", fx678),
    ("老虎资讯", laohu),
    ("新浪财经滚动", sina_roll),
    ("东方财富要闻", eastmoney_news),
)


def collect(light: bool = False) -> list[dict]:
    """并发拉一遍所有补充源；任何一个源失败都只是少几条。"""
    from . import parallel
    from . import providers as _pv

    tasks = []
    for p in _pv.enabled_providers("news", group="feeds"):
        if light and p.light_skip:
            continue
        tasks.append(p)

    def run(i):
        try:
            return tasks[i].fetch("news")
        except Exception:
            return []

    try:
        lists = parallel.run_all(run, list(range(len(tasks))),
                                 workers=min(7, len(tasks)), budget=18.0, timeout=12.0)
    except Exception:
        lists = [run(i) for i in range(len(tasks))]
    out = []
    for lst in lists or []:
        out.extend(lst or [])
    return out
