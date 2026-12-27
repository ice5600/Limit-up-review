"""SQLite 存储：复盘快照 + 资讯流 + 元信息。纯标准库。"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

from .config import DATA_DIR

DB_PATH = DATA_DIR / "zt.db"
_lock = threading.RLock()
_conn: sqlite3.Connection | None = None


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _init(_conn)
            for col, ddl in (("sentiment", "TEXT DEFAULT ''"), ("score", "INTEGER DEFAULT 0"),
                             ("hits", "TEXT DEFAULT ''"), ("conflict", "INTEGER DEFAULT 0"),
                             ("tier", "TEXT DEFAULT ''"), ("channel", "TEXT DEFAULT ''"),
                             ("market", "TEXT DEFAULT ''"), ("lag_risk", "INTEGER DEFAULT 0"),
                             ("grade", "TEXT DEFAULT ''"), ("flags", "TEXT DEFAULT ''"),
                             ("alert", "TEXT DEFAULT ''"), ("momentum", "REAL DEFAULT 1.0")):
                try:
                    _conn.execute(f"ALTER TABLE news ADD COLUMN {col} {ddl}")
                    _conn.commit()
                except Exception:
                    pass
        return _conn


def _init(c: sqlite3.Connection) -> None:
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS reviews (
            date TEXT PRIMARY KEY,
            payload TEXT NOT NULL,
            generated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS news (
            id TEXT PRIMARY KEY,
            date TEXT NOT NULL,
            ts TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT,
            source TEXT,
            url TEXT,
            tags TEXT,
            related INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_news_date ON news(date, ts DESC);
        CREATE TABLE IF NOT EXISTS ext_snapshots (
            symbol TEXT NOT NULL,
            session TEXT NOT NULL,
            date TEXT NOT NULL,
            price REAL,
            pct REAL,
            ts TEXT,
            PRIMARY KEY (symbol, session, date)
        );
        CREATE TABLE IF NOT EXISTS ws_news (
            id TEXT PRIMARY KEY,
            date TEXT NOT NULL,
            ts TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT,
            source TEXT,
            url TEXT,
            tags TEXT,
            polarity TEXT DEFAULT 'neutral',
            score INTEGER DEFAULT 0,
            hits TEXT,
            conflict INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_ws_news_ts ON ws_news(ts DESC);
        CREATE TABLE IF NOT EXISTS translations (
            key TEXT PRIMARY KEY,
            src TEXT DEFAULT '',
            zh TEXT DEFAULT '',
            ts TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        """
    )
    c.commit()


def save_review(date: str, payload: dict) -> None:
    with _lock:
        c = conn()
        c.execute(
            "INSERT INTO reviews(date, payload, generated_at) VALUES(?,?,?) "
            "ON CONFLICT(date) DO UPDATE SET payload=excluded.payload, generated_at=excluded.generated_at",
            (date, json.dumps(payload, ensure_ascii=False), payload.get("generated_at") or _now()),
        )
        c.commit()


def get_review(date: str) -> dict | None:
    c = conn()
    row = c.execute("SELECT payload FROM reviews WHERE date=?", (date,)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["payload"])
    except Exception:
        return None


def list_dates(limit: int = 60) -> list[str]:
    c = conn()
    rows = c.execute("SELECT date FROM reviews ORDER BY date DESC LIMIT ?", (limit,)).fetchall()
    return [r["date"] for r in rows]


def recent_news_index(days: int = 3) -> dict:
    """最近 N 天已入库的「标题指纹 -> 最早入库时间」，用来判「重复推送｜刺激衰减」。

    只有真的隔了一段时间又被推一遍才算重复；同一轮抓取里正常刷新不算。
    """
    try:
        c = conn()
        rows = c.execute(
            "SELECT title, ts FROM news WHERE date >= date('now','-%d day')" % max(1, int(days))
        ).fetchall()
        out: dict = {}
        for r in rows:
            if not r["title"]:
                continue
            k = _title_key(r["title"])
            ts = str(r["ts"] or "")
            if k and (k not in out or ts < out[k]):
                out[k] = ts
        return out
    except Exception:
        return {}


def recent_news_keys(days: int = 3) -> set:
    return set(recent_news_index(days).keys())


def get_news_by_channel(channel: str, limit: int = 10) -> list[dict]:
    """按通道取（研报这类低频源要单独捞，否则会被快讯的时间排序挤掉）。"""
    try:
        c = conn()
        rows = c.execute(
            "SELECT * FROM news WHERE channel=? ORDER BY date DESC, ts DESC LIMIT ?",
            (channel, int(limit)),
        ).fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        out.append({
            "id": r["id"], "date": r["date"], "ts": r["ts"], "title": r["title"],
            "summary": r["summary"], "source": r["source"], "url": r["url"],
            "tags": json.loads(r["tags"] or "[]"), "related": bool(r["related"]),
            "polarity": _col(r, "sentiment") or "neutral", "score": _col(r, "score") or 0,
            "hits": json.loads(_col(r, "hits") or "[]"), "conflict": bool(_col(r, "conflict")),
            "tier": _col(r, "tier") or "", "channel": _col(r, "channel") or "",
            "market": _col(r, "market") or "", "lag_risk": bool(_col(r, "lag_risk")),
            "grade": _col(r, "grade") or "", "flags": json.loads(_col(r, "flags") or "[]"),
            "alert": _col(r, "alert") or "", "momentum": float(_col(r, "momentum") or 1.0),
        })
    return out


def save_news(items: Iterable[dict]) -> int:
    """按 id upsert，返回新增条数。"""
    c = conn()
    added = 0
    with _lock:
        for it in items:
            if not it.get("id") or not it.get("title"):
                continue
            # 同一天里标题一样就算同一条（换源的重复快讯不再入库）
            day = it.get("date") or (it.get("ts") or "")[:10]
            dup = c.execute(
                "SELECT id FROM news WHERE date=? AND (title=? OR substr(title,1,40)=substr(?,1,40)) LIMIT 1",
                (day, it["title"], it["title"]),
            ).fetchone()
            if dup and str(dup["id"]) != str(it["id"]):
                continue
            cur = c.execute(
                "INSERT INTO news(id,date,ts,title,summary,source,url,tags,related,sentiment,score,hits,conflict,"
                "tier,channel,market,lag_risk,grade,flags,alert,momentum) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "tags=excluded.tags, related=excluded.related, summary=excluded.summary, "
                "sentiment=excluded.sentiment, score=excluded.score, hits=excluded.hits, conflict=excluded.conflict, "
                "tier=excluded.tier, channel=excluded.channel, market=excluded.market, lag_risk=excluded.lag_risk, "
                "grade=excluded.grade, flags=excluded.flags, alert=excluded.alert, momentum=excluded.momentum",
                (
                    str(it["id"]),
                    it.get("date") or (it.get("ts") or "")[:10],
                    it.get("ts") or "",
                    it["title"],
                    it.get("summary") or "",
                    it.get("source") or "",
                    it.get("url") or "",
                    json.dumps(it.get("tags") or [], ensure_ascii=False),
                    1 if it.get("related") else 0,
                    it.get("polarity") or "",
                    int(it.get("score") or 0),
                    json.dumps(it.get("hits") or [], ensure_ascii=False),
                    1 if it.get("conflict") else 0,
                    it.get("tier") or "",
                    it.get("channel") or "",
                    it.get("market") or "",
                    1 if it.get("lag_risk") else 0,
                    it.get("grade") or "",
                    json.dumps(it.get("flags") or [], ensure_ascii=False),
                    it.get("alert") or "",
                    float(it.get("momentum") or 1.0),
                ),
            )
            added += cur.rowcount if cur.rowcount > 0 else 0
        c.commit()
    return added


def _title_key(title: str) -> str:
    """和 collector.news_key 同一套规则：去前缀、去标点、取前 36 字。"""
    t = str(title or "")
    t = re.sub(r"^财联社\s*\d+月\d+日电[，,：:]?", "", t)
    t = re.sub(r"^【[^】]{0,40}】", "", t)
    t = re.sub(r"^\[[^\]]{0,40}\]", "", t)
    t = re.sub(r"\s+", "", t)
    t = re.sub(r"[，。！？、；：“”‘’…（）()【】\[\]《》<>!?,.;:\"'\-—_|/\\]", "", t)
    return t[:36]


def get_news(date: str | None = None, limit: int = 200) -> list[dict]:
    c = conn()
    if date:
        rows = c.execute(
            "SELECT * FROM news WHERE date=? ORDER BY ts DESC LIMIT ?", (date, limit)
        ).fetchall()
    else:
        rows = c.execute("SELECT * FROM news ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    need_cls = []  # 老数据没有情绪标签，读的时候补一次
    # 读出去重：老的重复数据也别再显示两遍
    uniq: list = []
    seen: set[str] = set()
    for r in rows:
        k = _title_key(r["title"])
        if k and k in seen:
            continue
        if k:
            seen.add(k)
        uniq.append(r)
    rows = uniq
    out = []
    for r in rows:
        pol = _col(r, "sentiment") or ""
        if pol not in ("bull", "bear", "neutral"):
            need_cls.append(r)
        out.append(
            {
                "id": r["id"],
                "date": r["date"],
                "ts": r["ts"],
                "title": r["title"],
                "summary": r["summary"],
                "source": r["source"],
                "url": r["url"],
                "tags": json.loads(r["tags"] or "[]"),
                "related": bool(r["related"]),
                "polarity": pol or "neutral",
                "score": _col(r, "score") or 0,
                "hits": json.loads(_col(r, "hits") or "[]"),
                "conflict": bool(_col(r, "conflict")),
                "tier": _col(r, "tier") or "",
                "channel": _col(r, "channel") or "",
                "market": _col(r, "market") or "",
                "lag_risk": bool(_col(r, "lag_risk")),
                "grade": _col(r, "grade") or "",
                "flags": json.loads(_col(r, "flags") or "[]"),
                "alert": _col(r, "alert") or "",
                "momentum": float(_col(r, "momentum") or 1.0),
            }
        )
    if need_cls:
        _backfill_sentiment(out, rows)
    return out


def _backfill_sentiment(out: list[dict], rows: list) -> None:
    """老库里的资讯没有 polarity：读的时候用同一套规则算一遍并回写。"""
    try:
        from .wallstreet import classify
    except Exception:
        return
    with _lock:
        c = conn()
        for rec, r in zip(out, rows):
            if rec.get("polarity") in ("bull", "bear", "neutral") and rec.get("score"):
                continue
            cls = classify(rec.get("title") or "", rec.get("summary") or "")
            rec["polarity"] = cls["polarity"]
            rec["score"] = cls["score"]
            rec["hits"] = cls["hits"]
            rec["conflict"] = cls["conflict"]
            try:
                c.execute(
                    "UPDATE news SET sentiment=?, score=?, hits=?, conflict=? WHERE id=?",
                    (cls["polarity"], cls["score"], json.dumps(cls["hits"], ensure_ascii=False),
                     1 if cls["conflict"] else 0, rec["id"]),
                )
            except Exception:
                pass
        try:
            c.commit()
        except Exception:
            pass


def _col(row, name, default=None):
    try:
        return row[name]
    except (IndexError, KeyError):
        return default


def news_for_date(date: str, limit: int = 400) -> list[dict]:
    """取该交易日盘前到收盘的资讯（用于复盘归因）。"""
    return get_news(date=date, limit=limit)


def save_ext_snapshot(symbol: str, session: str, date: str, price: float, pct: float, ts: str) -> None:
    """记一次盘前/盘后快照，供另一时段展示（服务在对应时段跑过才有数据）。"""
    if not symbol or session not in ("pre", "post") or not price:
        return
    c = conn()
    with _lock:
        c.execute(
            "INSERT INTO ext_snapshots(symbol,session,date,price,pct,ts) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(symbol,session,date) DO UPDATE SET price=excluded.price, "
            "pct=excluded.pct, ts=excluded.ts",
            (symbol.upper(), session, date, float(price), float(pct or 0), ts or _now()),
        )
        c.commit()


def get_ext_snapshots(symbols: list[str], keep_days: int = 4) -> dict:
    """返回 {symbol: {"pre": {...}, "post": {...}}}，只取最近 keep_days 天。"""
    out: dict[str, dict] = {}
    if not symbols:
        return out
    cutoff = (datetime.now() - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    c = conn()
    marks = ",".join("?" * len(symbols))
    rows = c.execute(
        f"SELECT * FROM ext_snapshots WHERE symbol IN ({marks}) AND date >= ? ORDER BY date DESC",
        (*[s.upper() for s in symbols], cutoff),
    ).fetchall()
    for r in rows:
        slot = out.setdefault(r["symbol"], {})
        # 同日多次覆盖已由主键保证；跨日只保留最新一天
        if r["session"] in slot:
            continue
        slot[r["session"]] = {"price": round(r["price"], 2), "pct": round(r["pct"], 2), "ts": r["ts"][:16]}
    return out


def set_meta(key: str, value: str) -> None:
    c = conn()
    with _lock:
        c.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        c.commit()


def get_meta(key: str, default: str = "") -> str:
    c = conn()
    row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row and row["value"] is not None else default


def stats() -> dict:
    c = conn()
    n_news = c.execute("SELECT COUNT(*) n FROM news").fetchone()["n"]
    n_rev = c.execute("SELECT COUNT(*) n FROM reviews").fetchone()["n"]
    return {"news": n_news, "reviews": n_rev, "db": str(DB_PATH)}


def save_ws_news(items: list[dict]) -> int:
    """华尔街资讯按标题去重后入库，返回新增条数。"""
    added = 0
    c = conn()
    with _lock:
        for it in items:
            if not it.get("title"):
                continue
            dup = c.execute(
                "SELECT id FROM ws_news WHERE substr(title,1,60)=substr(?,1,60) LIMIT 1",
                (it["title"],),
            ).fetchone()
            if dup:
                continue
            c.execute(
                "INSERT OR REPLACE INTO ws_news(id,date,ts,title,summary,source,url,tags,polarity,score,hits,conflict) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    str(it.get("id") or f"ws:{abs(hash(it['title'])) % 10**12}"),
                    it.get("date") or (it.get("ts") or "")[:10],
                    it.get("ts") or "",
                    it["title"],
                    it.get("summary") or "",
                    it.get("source") or "",
                    it.get("url") or "",
                    json.dumps(it.get("tags") or [], ensure_ascii=False),
                    it.get("polarity") or "neutral",
                    int(it.get("score") or 0),
                    json.dumps(it.get("hits") or [], ensure_ascii=False),
                    1 if it.get("conflict") else 0,
                ),
            )
            added += 1
        c.commit()
    return added


def get_ws_news(limit: int = 120, polarity: str = "") -> list[dict]:
    c = conn()
    if polarity in ("bull", "bear", "neutral"):
        rows = c.execute(
            "SELECT * FROM ws_news WHERE polarity=? ORDER BY ts DESC LIMIT ?", (polarity, limit)
        ).fetchall()
    else:
        rows = c.execute("SELECT * FROM ws_news ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    return [
        {
            "id": r["id"],
            "date": r["date"],
            "ts": r["ts"],
            "title": r["title"],
            "summary": r["summary"],
            "source": r["source"],
            "url": r["url"],
            "tags": json.loads(r["tags"] or "[]"),
            "polarity": r["polarity"] or "neutral",
            "score": r["score"] or 0,
            "hits": json.loads(r["hits"] or "[]"),
            "conflict": bool(r["conflict"]),
        }
        for r in rows
    ]


def ws_stats() -> dict:
    c = conn()
    row = c.execute(
        "SELECT COUNT(*) n, SUM(polarity='bull') bull, SUM(polarity='bear') bear FROM ws_news"
    ).fetchone()
    return {"total": row["n"] or 0, "bull": row["bull"] or 0, "bear": row["bear"] or 0}


# 资讯保留 3 天（今天 + 昨天 + 前天）；三天前的那天整段删掉
NEWS_KEEP_DAYS = 3


def prune(keep_days: int = NEWS_KEEP_DAYS) -> dict:
    """只留最近 keep_days 天（含今天），更早的资讯、复盘、外盘快照一起清掉。

    当前设定 keep_days=3：保留今天、昨天和前天，三天前的那天开始自动删除。
    """
    keep = max(1, int(keep_days))
    cutoff = (datetime.now() - timedelta(days=keep - 1)).strftime("%Y-%m-%d")
    c = conn()
    deleted: dict = {"cutoff": cutoff, "keep_days": keep}
    with _lock:
        for table in ("news", "ws_news", "reviews", "ext_snapshots"):
            try:
                cur = c.execute("DELETE FROM %s WHERE date < ?" % table, (cutoff,))
                deleted[table] = cur.rowcount
            except Exception as exc:
                deleted[table] = "err:%s" % type(exc).__name__
        try:
            c.commit()
        except Exception:
            pass
    return deleted


def recent_titles(limit: int = 400) -> list[str]:
    """最近两天资讯 + 外盘的标题（给后台批量翻译用）。"""
    out: list[str] = []
    with _lock:
        for sql in ("SELECT title FROM news ORDER BY ts DESC LIMIT ?",
                    "SELECT title FROM ws_news ORDER BY ts DESC LIMIT ?"):
            try:
                out.extend(str(r["title"] or "") for r in conn().execute(sql, (limit,)).fetchall())
            except Exception:
                pass
    return out


def get_translation(key: str) -> str:
    with _lock:
        row = conn().execute("SELECT zh FROM translations WHERE key = ?", (key,)).fetchone()
    return str(row["zh"]) if row else ""


def get_translations(keys: Iterable[str]) -> dict:
    """一次取出多个 key 的已有译文；接口只读库，不做任何翻译网络请求。"""
    want = []
    seen = set()
    for k in keys or ():
        k = str(k or "")
        if k and k not in seen:
            seen.add(k)
            want.append(k)
    out: dict = {}
    if not want:
        return out
    with _lock:
        c = conn()
        for i in range(0, len(want), 400):
            part = want[i:i + 400]
            marks = ",".join("?" for _ in part)
            try:
                rows = c.execute(
                    "SELECT key, zh FROM translations WHERE key IN (%s)" % marks, part
                ).fetchall()
            except Exception:
                rows = []
            for r in rows:
                if r["zh"]:
                    out[str(r["key"])] = str(r["zh"])
    return out


def set_translation(key: str, src: str, zh: str) -> None:
    with _lock:
        conn().execute(
            "INSERT OR REPLACE INTO translations(key, src, zh, ts) VALUES(?,?,?,?)",
            (key, src, zh, _now()))
        conn().commit()

def news_fingerprint() -> str:
    """资讯库的廉价指纹（条数 + 最新/最旧时间戳），含外盘表，不含翻译表。

    /api/news 拿它当缓存键的一部分：指纹没变就直接复用上次的处理结果，
    不用把 5000 条重新去重、重新分级（实测省 1.5~60 秒）。

    翻译每补一条都会变，若把它算进指纹，后台翻译线程每几秒就把
    5000 条资讯的缓存全部击穿；译文改为缓存命中后按需从库里补字段。
    """
    with _lock:
        try:
            row = conn().execute(
                "SELECT COUNT(*) AS n, MAX(ts) AS mx, MIN(ts) AS mn FROM news"
            ).fetchone()
            ws = conn().execute("SELECT COUNT(*) AS n, MAX(ts) AS mx FROM ws_news").fetchone()
            if row is None:
                return "0||"
            return "%s|%s|%s;%s|%s" % (
                row["n"], row["mx"] or "", row["mn"] or "",
                ws["n"] if ws else 0, (ws["mx"] if ws else "") or "",
            )
        except Exception:
            return ""
