"""数据源 Provider 注册表（第一版，资讯能力）。

借 TSP「按能力声明数据源」的思路，但保持轻量：
  · 每个源是一个 Provider：name / label / datasets / group / fetch()
  · 列表顺序 = collect_news 的去重优先级（先抓到的优先保留）
  · 用户在「设置 → 资讯数据源」里取消勾选的源会被跳过（config.disabled_sources）
抓取函数还是原来那批（collector.*、feeds.*），字段口径不变。
"""
from __future__ import annotations

import hashlib

from . import config


class ProviderError(RuntimeError):
    pass


class Provider:
    """一个数据源。"""

    def __init__(self, name, label, fetch, *, datasets=("news",), group="feeds",
                 light_skip=False):
        self.name = name
        self.label = label
        self.datasets = tuple(datasets)
        self.group = group            # core / feeds
        self.light_skip = light_skip  # 轻量轮询时跳过（原 feeds.collect 的行为）
        self._fetch = fetch

    def available(self):
        """是否可用（不抛异常）。第一版：已注册就视为可用。"""
        return True, "ok"

    def enabled(self, disabled=None):
        if disabled is None:
            disabled = _disabled_names()
        return self.name not in disabled

    def fetch(self, dataset="news", **kwargs):
        if dataset not in self.datasets:
            raise ProviderError("%s 不支持数据集 %s" % (self.name, dataset))
        return self._fetch(**kwargs) or []


_PROVIDERS = None

# feeds.ALL_FETCHERS 的显示名 → 稳定的英文 id（写进 config.disabled_sources）
_FEED_IDS = {
    "金十数据": "jin10",
    "华尔街见闻": "wscn",
    "东方财富": "eastmoney_flash",
    "富途牛牛": "futu",
    "巨潮资讯": "cninfo",
    "央视新闻": "cctv",
    "第一财经": "yicai",
    "汇通网": "fx678",
    "老虎资讯": "laohu",
    "新浪财经滚动": "sina_roll",
    "东方财富要闻": "eastmoney_news",
}
_FEED_LIGHT_SKIP = ("央视新闻", "第一财经", "巨潮资讯")

# 每个可禁用 provider 对应的「资讯条目的 source 标签」：
# 库里的历史条目录的是中文来源名，屏蔽时要用它来从 /api/news 结果里滤掉
_PROVIDER_SOURCE_LABELS = {
    "cls_telegraph": ("财联社电报",),
    "sina_7x24": ("新浪财经7x24",),
    "ths_fast": ("同花顺财经",),
    "sina_fulltext": ("新浪全文",),
    "research": ("研报",),
    "jin10": ("金十数据",),
    "wscn": ("华尔街见闻",),
    "eastmoney_flash": ("东方财富",),
    "futu": ("富途牛牛",),
    "cninfo": ("巨潮资讯",),
    "cctv": ("央视新闻",),
    "yicai": ("第一财经",),
    "fx678": ("汇通网",),
    "laohu": ("老虎资讯",),
    "sina_roll": ("新浪财经",),
    "eastmoney_news": ("东方财富要闻",),
}


def disabled_source_labels():
    """被取消勾选的资讯源在 news.source 里的标签集合（给 /api/news 过滤历史库存用）。"""
    dis = _disabled_names()
    if not dis:
        return set()
    out = set()
    for p in providers():
        if p.name not in dis:
            continue
        if p.group == "wallstreet":
            out.add(p.label)          # 外媒条目的 source 就是源名
        else:
            out.update(_PROVIDER_SOURCE_LABELS.get(p.name, ()))
    return out


def _disabled_names():
    raw = str(config.load().get("disabled_sources") or "")
    return {x.strip() for x in raw.replace("，", ",").split(",") if x.strip()}


def disabled_names():
    """当前被取消勾选的资讯源 provider 名单（设置页/缓存用）。"""
    return _disabled_names()


def _build():
    from . import collector
    from . import feeds

    ps = collector.SINA_PAGES_FULL
    pt = collector.THS_PAGES_FULL

    def _sina(**kw):
        return collector.fetch_sina_news(
            kw.get("pages_sina") or ps,
            cutoff=kw.get("cutoff") or "",
            max_pages=kw.get("max_pages") or 0,
        )

    def _ths(**kw):
        return collector.fetch_ths_news(kw.get("pages_ths") or pt)

    out = [
        Provider("cls_telegraph", "财联社电报",
                 lambda **kw: collector.fetch_cls_news(), group="core"),
        Provider("sina_7x24", "新浪财经7x24", _sina, group="core"),
        Provider("ths_fast", "同花顺快讯", _ths, group="core"),
    ]

    # 补充快讯源：原封不动沿用 feeds.ALL_FETCHERS（顺序就是优先级）
    for label, fn in getattr(feeds, "ALL_FETCHERS", ()):
        name = _FEED_IDS.get(label) or ("feed_" + hashlib.md5(label.encode("utf-8")).hexdigest()[:8])
        out.append(Provider(name, label, (lambda f: (lambda **kw: f()))(fn),
                            group="feeds", light_skip=label in _FEED_LIGHT_SKIP))

    out.append(Provider("sina_fulltext", "新浪全文搜索",
                        lambda **kw: collector.fetch_sina_fulltext(), group="core"))
    out.append(Provider("research", "机构研报",
                        lambda **kw: collector.fetch_research(), group="core"))

    # 外媒（SCMP / Forbes / 路透 …）：来自 wallstreet.FEEDS 的全部源，
    # 在设置 → 资讯源 里可以单独勾选/取消；wallstreet.fetch_all 按同样清单过滤。
    try:
        from . import wallstreet as _ws
        for src in sorted(getattr(_ws, "FOREIGN_SOURCES", ())):
            out.append(Provider("ws_" + str(src), str(src),
                                (lambda n=src: _ws.fetch_source(n) or []),
                                datasets=("news",), group="wallstreet"))
    except Exception:
        pass
    return out


def providers():
    """全部资讯源（含被禁用的，按去重优先级排序）。"""
    global _PROVIDERS
    if _PROVIDERS is None:
        try:
            _PROVIDERS = _build()
        except Exception:
            _PROVIDERS = []
    return list(_PROVIDERS)


def get(name):
    for p in providers():
        if p.name == name:
            return p
    return None


def enabled_providers(dataset="news", group=None):
    dis = _disabled_names()
    return [p for p in providers()
            if dataset in p.datasets and (group is None or p.group == group)
            and p.name not in dis]


def has_dataset(name, dataset="news"):
    p = get(name)
    return bool(p and dataset in p.datasets)


def status():
    """给设置页用：每个源的 id / 显示名 / 能力 / 是否启用 / 可用性。"""
    out = []
    dis = _disabled_names()
    for p in providers():
        ok, reason = p.available()
        out.append({
            "name": p.name, "label": p.label, "group": p.group,
            "datasets": list(p.datasets), "enabled": p.name not in dis,
            "available": bool(ok), "reason": str(reason or ""),
        })
    return out
