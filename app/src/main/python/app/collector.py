"""爬虫层：东财涨停池/炸板池 + 新浪7x24 / 同花顺 快讯。全部免费接口，不需要 token。"""
from __future__ import annotations

import gzip
import json
import re
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date as _date, datetime, timedelta

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
EM_UT = "7eea3edcaed734bea9cbfc24409ed989"
EM_BASE = "https://push2ex.eastmoney.com"
SINA_FEED = "https://zhibo.sina.com.cn/api/zhibo/feed"
THS_FEED = "https://news.10jqka.com.cn/tapp/news/push/stock/"
CLS_TELEGRAPH = "https://m.cls.cn/telegraph"
# 新浪全文库（搜索 API，不带 __NEXT_DATA__ 的滚动流覆盖不到的历史稿件）
SINA_SEARCH = "https://search.sina.com.cn/api/search?q=%s&c=news&sort=1&page=1&size=%d"
# 研报列表（新浪财经研报中心）
RESEARCH_LIST = ("https://vip.stock.finance.sina.com.cn/q/go.php/vReport_List/kind/lastest/index.phtml")

# 抓取深度：sina 每页 100 条，20 页≈覆盖 24 小时；ths 每页约 30 条
SINA_PAGES_FULL = 20      # 手动刷新 / 定时回补：翻到时间窗口起点为止
SINA_PAGES_MAX = 70       # 时间覆盖上限：约 3 天（100 条/页 ≈ 1 小时，按需翻）
SINA_PAGES_LIGHT = 8      # 后台 20 秒一轮：只补最近这一段（约 8 小时）
THS_PAGES_FULL = 20
THS_PAGES_LIGHT = 5

# ---------------------------------------------------------------- 数据源分级
# L1 财联社电报（最快，主力）
# L2 新浪两套：7×24 滚动快讯 + 全文库兜底扫描（滚动流容易漏重大海外事件）
# L3 推演补充：财新 / 第一财经 / 研报（滞后，带【信号滞后风险】）
TIER_L1, TIER_L2, TIER_L3 = "L1", "L2", "L3"
SOURCE_META = {
    "财联社电报": (TIER_L1, "cls"),
    "新浪财经7x24": (TIER_L2, "sina_flash"),
    "同花顺财经": (TIER_L2, "ths"),
    "新浪全文": (TIER_L2, "sina_full"),
    "金十数据": (TIER_L2, "jin10"),
    "华尔街见闻": (TIER_L2, "wscn"),
    "东方财富": (TIER_L2, "eastmoney"),
    "富途牛牛": (TIER_L2, "futu"),
    "央视新闻": (TIER_L2, "cctv"),
    "巨潮资讯": (TIER_L2, "cninfo"),
    "汇通网": (TIER_L2, "fx678"),
    "老虎资讯": (TIER_L2, "laohu"),
    "研报": (TIER_L3, "research"),
    "财新": (TIER_L3, "caixin"),
    "第一财经": (TIER_L3, "yicai"),
    "证监会": (TIER_L1, "csrc"),
    "上交所": (TIER_L1, "sse"),
    "深交所": (TIER_L1, "szse"),
    "北交所": (TIER_L1, "bse"),
    # 外媒（L2 权威转载）：统一走 wallstreet 通道
    "Barron's": (TIER_L2, "wallstreet"), "BusinessInsider": (TIER_L2, "wallstreet"),
    "Fortune": (TIER_L2, "wallstreet"), "Forbes": (TIER_L2, "wallstreet"),
    "Economist": (TIER_L2, "wallstreet"), "CNNBusiness": (TIER_L2, "wallstreet"),
    "FoxBusiness": (TIER_L2, "wallstreet"), "YahooFinance": (TIER_L2, "wallstreet"),
    "Nasdaq": (TIER_L2, "wallstreet"), "NYTimes": (TIER_L2, "wallstreet"),
    "WashingtonPost": (TIER_L2, "wallstreet"), "Guardian": (TIER_L2, "wallstreet"),
    "BBCBusiness": (TIER_L2, "wallstreet"), "NikkeiAsia": (TIER_L2, "wallstreet"),
    "SCMP": (TIER_L2, "wallstreet"), "StraitsTimes": (TIER_L2, "wallstreet"),
    "ZeroHedge": (TIER_L2, "wallstreet"), "TheStreet": (TIER_L2, "wallstreet"),
    "Investopedia": (TIER_L2, "wallstreet"), "MNI": (TIER_L2, "wallstreet"),
    "CoinDesk": (TIER_L2, "wallstreet"), "OilPrice": (TIER_L2, "wallstreet"),
    "Mining": (TIER_L2, "wallstreet"), "TechCrunch": (TIER_L2, "wallstreet"),
    "VentureBeat": (TIER_L2, "wallstreet"),
    "共同社": (TIER_L2, "wallstreet"), "日本经济新闻": (TIER_L2, "wallstreet"),
    "韩联社": (TIER_L2, "wallstreet"), "印度经济时报": (TIER_L2, "wallstreet"),
}
# 全文库兜底要扫的关键词：这些都是滚动快讯最容易一闪而过的
SCAN_KEYWORDS = (
    # 宏观 / 海外
    "美联储", "非农", "CPI", "美债", "关税", "OPEC", "原油", "纳斯达克", "中东", "俄乌",
    "黄金", "比特币", "央行", "降准", "证监会", "国常会", "政治局", "特朗普",
    # 科技 / 算力
    "半导体", "芯片", "算力", "人工智能", "机器人", "光模块", "CPO", "存储芯片",
    "数据中心", "云计算", "6G", "卫星互联网", "量子计算", "脑机接口", "低空经济",
    # 制造 / 能源
    "商业航天", "卫星导航", "无人驾驶", "核电", "电网", "军工", "新能源", "光伏",
    "锂电池", "固态电池", "风电", "储能", "汽车", "无人机",
    # 资源 / 金融 / 消费
    "石油", "天然气", "有色", "铜", "稀土", "银行", "券商", "保险", "房地产",
    "医药", "创新药", "消费", "白酒", "食品", "家电", "传媒", "游戏", "农业", "种业",
    # 公司
    "英伟达", "台积电", "华为", "苹果", "特斯拉", "小米",
)
# 国际 / 国内 市场归属
OVERSEAS_WORDS = ("美联储", "美股", "纳指", "纳斯达克", "道指", "标普", "非农", "cpi", "美债",
                  "美元", "特朗普", "白宫", "欧盟", "欧元区", "日本", "日经", "韩国", "英国",
                  "德国", "俄乌", "俄罗斯", "中东", "以色列", "伊朗", "opec", "欧佩克",
                  "英伟达", "台积电", "苹果", "特斯拉", "关税", "制裁", "比特币", "原油",
                  "布伦特", "伦敦", "纽约", "香港", "恒生")

_TAG_MAP = {
    "半导体": ["半导体", "芯片", "晶圆", "光刻", "封测", "存储", "光模块", "国产替代", "积塔", "中芯"],
    "算力": ["算力", "大模型", "数据中心", "英伟达", "GPU", "服务器", "液冷", "AI"],
    "机器人": ["机器人", "减速器", "伺服", "灵巧手", "人形"],
    "固态电池": ["固态电池", "锂电", "电解液", "电池", "正极", "负极"],
    "稀土": ["稀土", "永磁", "磁材"],
    "军工": ["军工", "国防", "导弹", "航空发动机", "大飞机"],
    "创新药": ["创新药", "医保", "集采", "ADC", "临床", "药企", "医药"],
    "黄金": ["黄金", "金价", "白银", "贵金属"],
    "光伏": ["光伏", "硅料", "组件", "逆变器", "BC电池"],
    "风电": ["风电", "海上风电", "叶片"],
    "储能": ["储能", "电网侧", "工商业储能"],
    "核电": ["核电", "核聚变", "可控核聚变", "铀"],
    "电力": ["电力", "电价", "火电", "水电", "虚拟电厂"],
    "汽车": ["汽车", "整车", "智驾", "智能驾驶", "车企", "销量"],
    "券商": ["券商", "证券", "并购重组", "注册制", "两融"],
    "地产": ["地产", "楼市", "房地产", "限购", "城中村"],
    "白酒": ["白酒", "茅台", "酒企"],
    "消费": ["消费", "以旧换新", "补贴", "零售", "免税"],
    "农业": ["农业", "种业", "生猪", "粮食", "转基因"],
    "有色": ["有色", "铜", "铝", "锡", "镍", "锂矿"],
    "煤炭": ["煤炭", "动力煤", "焦煤"],
    "钢铁": ["钢铁", "特钢", "粗钢"],
    "化工": ["化工", "化纤", "磷矿", "制冷剂", "钛白粉"],
    "环保": ["环保", "固废", "污水", "碳中和", "节能"],
    "软件": ["软件", "信创", "国产软件", "操作系统", "数据要素", "数字经济"],
    "通信": ["通信", "5G", "6G", "卫星", "北斗", "海缆"],
    "传媒": ["传媒", "短剧", "游戏", "影视", "IP"],
    "教育": ["教育", "职业教育", "教培"],
    "航运": ["航运", "集运", "港口", "运价"],
    "航空": ["航空", "机场", "机票", "旅游"],
    "外贸": ["出口", "关税", "贸易", "汇率", "人民币"],
    "美联储": ["美联储", "降息", "加息", "非农", "CPI", "美债"],
    "地缘": ["冲突", "制裁", "中东", "俄乌", "台海", "关税"],
    "大宗": ["原油", "布伦特", "铜价", "金价", "铁矿石", "天然气"],
}

SECTOR_TAG_RULES = [
    ("半导体", ("半导体", "芯片", "集成电路", "电子元", "光学光电", "消费电子")),
    ("算力", ("算力", "通信设备", "计算机设备", "互联网", "云")),
    ("软件", ("软件", "计算机应用", "IT服务", "信创")),
    ("机器人", ("机器人", "自动化", "通用设备", "专用设备", "机械")),
    ("固态电池", ("电池", "能源金属", "锂")),
    ("光伏", ("光伏", "风电", "电源设备", "新能源")),
    ("电力", ("电力", "电网", "燃气", "公用事业")),
    ("核电", ("核电", "核")),
    ("军工", ("军工", "航天", "航空装备", "船舶")),
    ("创新药", ("医药", "医疗", "生物制品", "中药", "化学制药")),
    ("黄金", ("黄金", "贵金属", "小金属")),
    ("有色", ("有色", "工业金属", "金属新材")),
    ("煤炭", ("煤炭", "焦炭")),
    ("钢铁", ("钢铁", "特钢")),
    ("化工", ("化工", "化学", "化纤", "塑料", "橡胶", "农药", "化肥")),
    ("环保", ("环保", "水务", "节能")),
    ("券商", ("证券", "保险", "银行", "多元金融")),
    ("地产", ("房地产", "地产", "装修建材", "建筑")),
    ("汽车", ("汽车", "整车", "零部件")),
    ("白酒", ("白酒", "酿酒", "食品饮料")),
    ("消费", ("商业百货", "零售", "旅游", "酒店", "家电", "纺织", "服装", "食品")),
    ("农业", ("农业", "种植", "养殖", "饲料", "农产品")),
    ("传媒", ("传媒", "游戏", "影视", "出版", "广告")),
    ("通信", ("通信", "电信")),
    ("航运", ("航运", "港口", "物流", "交通")),
    ("航空", ("航空", "机场", "旅游")),
]


class FetchError(RuntimeError):
    pass


def _http(url: str, ref: str | None = None, timeout: int = 15, retries: int = 2) -> bytes:
    """统一取数入口：浏览器伪装（UA 轮换 + 全量请求头）+ 按域名限流 + 抖动退避。"""
    try:
        from . import netlimit as _nl
    except Exception:
        _nl = None

    def _fetch() -> bytes:
        hdrs = (_nl.headers(url, referer=ref or "") if _nl else
                {"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "gzip, deflate",
                 "Referer": ref or ""})
        req = urllib.request.Request(url, headers=hdrs)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            enc = (resp.headers.get("Content-Encoding") or "").lower()
            if "gzip" in enc or raw[:2] == b"\x1f\x8b":
                try:
                    raw = gzip.decompress(raw)
                except Exception:
                    pass
            return raw

    if _nl:
        try:
            return _nl.call(_fetch, url, retries=retries, timeout=timeout + 5)
        except Exception as exc:
            raise FetchError(f"{url} 请求失败: {exc}")
    last = None
    for i in range(retries + 1):
        try:
            return _fetch()
        except Exception as exc:
            last = exc
            time.sleep(0.6 * (i + 1))
    raise FetchError(f"{url} 请求失败: {last}")


def _json(url: str, ref: str | None = None, timeout: int = 15) -> dict:
    raw = _http(url, ref=ref, timeout=timeout)
    text = raw.decode("utf-8", "replace").strip()
    # 东财偶发 JSONP 包裹
    if text.startswith("(") or text.startswith("cb("):
        text = text[text.find("(") + 1 : text.rfind(")")]
    return json.loads(text)



# ---------------------------------------------------------------- 消息权重分级（S/A/B/C）
# S 官方核实公告 / 重大监管突发：监管与交易所官网、指定披露报刊、境外通讯社已核实公告
# A 权威快讯 / 上市公司重大公告 / 核实后的产业突发：财联社、e公司、新华社、第一财经、FT/WSJ/CNBC/Benzinga/FinancialJuice/Investing
# B 券商研报点评 / 机构晨会纪要 / 正规产业媒体评述：研究所、36氪、Seeking Alpha
# C 传闻 / 旧闻翻炒 / 自媒体二次转述：股吧、雪球、抖音财经、微信群、论坛、普通个人博主
SRC_POOL = (
    # S 官方核实：监管/交易所官网、指定披露报刊、境外通讯社已核实的重大公告
    ("S", "官方公告", ("证监会", "中国证监会", "上交所", "上海证券交易所", "深交所", "深圳证券交易所",
                   "北交所", "北京证券交易所", "交易所公告",
                   "中国证券报", "上海证券报", "证券时报", "证券日报", "经济参考报", "中国日报",
                   "国务院", "国常会", "政治局", "人民银行", "央行", "发改委", "工信部",
                   "财政部", "商务部", "国资委", "统计局", "海关总署", "网信办")),
    ("S", "境外通讯社", ("路透", "reuters", "彭博", "bloomberg", "美联社", "associated press",
                    "ap news", "apnews")),
    # A 权威快讯 / 上市公司重大公告 / 核实后的产业突发
    ("A", "权威快讯", ("金十数据", "富途牛牛", "央视新闻", "东方财富", "老虎资讯", "汇通网",
                   "财联社", "e公司", "新华社", "新华财经", "经济信息社", "第一财经",
                   "财闻要鉴", "同花顺", "新浪财经", "新浪全文", "华尔街见闻", "云财经", "选股宝")),
    ("A", "境外权威", ("金融时报", "ft.com", "financial times", "华尔街日报", "wsj", "cnbc",
                   "benzinga", "financialjuice", "financial juice", "investing.com", "investing",
                   "marketwatch", "巴伦", "barrons", "barron", "雅虎财经", "yahoo finance",
                   "yahoo", "googlenews", "google news", "mni", "mining",
                   "businessinsider", "fortune", "forbes", "economist", "cnnbusiness",
                   "foxbusiness", "nasdaq", "nytimes", "washingtonpost", "guardian",
                   "bbc", "nikkeiasia", "scmp", "straitstimes", "zerohedge", "thestreet",
                   "investopedia", "coindesk", "oilprice", "mining.com", "techcrunch",
                   "venturebeat", "共同社", "日本经济新闻", "韩联社", "印度经济时报")),
    # B 上市公司公告（巨潮/交易所披露） / 券商研报点评 / 正规产业媒体评述
    ("B", "上市公司公告", ("巨潮资讯", "公告")),
    # B 券商研报点评 / 机构晨会纪要 / 正规产业媒体评述
    ("B", "券商研报", ("研报", "券商", "研究所", "证券研究", "晨会", "纪要", "中金", "中信证券",
                   "国泰君安", "华泰", "招商证券", "广发", "海通", "申万", "东吴", "天风",
                   "国盛", "民生证券", "国信证券", "兴业证券", "长江证券", "华西证券", "浙商证券")),
    ("B", "产业媒体", ("36氪", "36kr", "seeking alpha", "seekingalpha", "虎嗅", "钛媒体",
                   "财新", "界面", "澎湃", "经济观察报", "每日经济新闻", "21世纪经济报道")),
    # C 传闻 / 旧闻翻炒 / 自媒体二次转述
    ("C", "自媒体传闻", ("股吧", "东方财富股吧", "雪球", "抖音", "快手", "微博", "微信", "公众号",
                    "论坛", "贴吧", "知乎", "博客", "小红书", "自媒体", "博主", "大V", "V认证",
                    "淘股吧", "韭研公社", "社群", "群聊", "聊天记录", "个人号", "刷屏")),
)
SRC_POOL_LABEL = {"官方公告": "S·官方公告", "境外通讯社": "S·境外通讯社", "权威快讯": "A·权威快讯",
                  "境外权威": "A·境外权威", "券商研报": "B·券商研报", "产业媒体": "B·产业媒体",
                  "上市公司公告": "B·上市公司公告", "自媒体传闻": "C·自媒体传闻"}


def src_grade(src: str) -> tuple[str, str]:
    """按来源池判定等级：返回 (grade, pool)。命中不到返回 ("", "")。"""
    v = str(src or "").strip().lower()
    if not v:
        return ("", "")
    for grade, pool, keys in SRC_POOL:
        for k in keys:
            if k.lower() in v:
                return (grade, pool)
    return ("", "")


# 内容层面出现这些词：即便源是权威的，只要在转述小道消息，也只能按 C/B 处理
C_CONTENT_WORDS = ("网传", "据传", "传闻", "群友", "群里", "网友称", "贴吧", "股吧热议",
                   "雪球用户", "抖音号", "小红书", "公众号称", "自媒体", "博主称",
                   "小道消息", "内部消息", "聊天记录", "据说")

# 事件强度：真正落地的重大事项，可把 A 抬到 S、B 抬到 A
GRADE_S_WORDS = ("监会", "立案", "行政处罚", "问询函", "关注函", "停牌", "退市", "批复",
                 "国常会", "政治局", "央行", "降准", "降息", "重大资产重组", "要约收购",
                 "证监会公告", "招股说明书", "注册生效", "重大合同", "中标公告", "业绩预增",
                 "股权激励", "回购公告", "分红派息", "发行可转债", "控制权变更")
GRADE_A_WORDS = ("中标", "签约", "订单", "涨价", "提价", "扩产", "获批", "投产", "量产",
                 "增持", "回购", "业绩预告", "预增", "扭亏", "签订", "合作", "定点", "验证通过")
# 境外通讯社专用：英文重大事件词（宏观/地缘/系统性风险），命中即按 S 处理
GRADE_S_EN = (
    "fomc", "federal reserve", "fed decision", "rate decision", "rate cut", "rate hike",
    "cuts rates", "raises rates", "powell", "interest rate", "cpi", "ppi", "pce",
    "nonfarm", "payrolls", "jobs report", "unemployment rate", "gdp", "inflation data",
    "recession", "stagflation", "emergency", "circuit breaker", "trading halt", "market halt",
    "war", "invasion", "military strike", "missile", "ceasefire", "nuclear",
    "sanctions", "sanction", "tariff", "trade war", "export controls", "embargo",
    "default", "bankruptcy", "bailout", "contagion", "sovereign debt",
    "central bank", "ecb", "boj", "bank of japan", "pboc", "opec",
    "crude output", "production cut", "resigns", "ousted", "coup",
)

def _foreign_names() -> tuple:
    try:
        from . import wallstreet as _ws
        return tuple(_ws.FOREIGN_SOURCES)
    except Exception:
        return ()


_FOREIGN_NAMES = _foreign_names()

_GRADE_S_EN_RE = re.compile(
    r"(?<![a-z])(?:" + "|".join(re.escape(w) for w in sorted(GRADE_S_EN, key=len, reverse=True)) + r")(?![a-z])"
)

RUMOR_WORDS = ("传闻", "网传", "据传", "知情人士", "小道", "未证实", "坊间", "市场消息称")
# 境内能上 S 的只有国家级重大事件 / 官方原文（公司层面的中标、定增、回购一律 A）
DOMESTIC_S_WORDS = ("国常会", "国务院常务会议", "政治局", "中央经济工作会议", "两会",
                    "降准", "降息", "印花税", "全面注册制", "IPO暂停", "暂缓IPO",
                    "证监会立案", "证监会公告", "交易所公告", "证监会主席", "央行行长",
                    "特别国债", "中央汇金", "平准基金", "国新办发布会", "中央金融工作会议")
# 社会民生 / 花边类：与二级市场无关，按 C（低价值）处理
C_SOFT_WORDS = ("天气", "气温", "降雨", "台风", "暴雨", "降雪", "高速", "车祸", "事故",
                "爆炸", "火灾", "救援", "伤亡", "死亡", "遇难", "失联", "地震", "洪水",
                "美食", "旅游", "景区", "酒店", "餐厅", "电影", "票房", "演唱会", "明星",
                "球员", "比赛", "奥运", "世界杯", "综艺", "直播带货", "网红", "宠物",
                "学校", "考试", "招生", "医院", "就诊", "疫苗", "健康", "养生", "减肥",
                "菜价", "猪肉价", "鸡蛋", "水果", "咖啡", "奶茶", "快递", "外卖")
# 重点事件 / 关键人物：影响面大，不分等级都要快速推送（警报至少 🟠，动量不打折）
KEY_EVENT_WORDS = (
    "美联储", "FOMC", "议息", "利率决议", "点阵图", "非农", "CPI", "PPI", "GDP", "PMI",
    "降准", "降息", "加息", "中央政治局", "国常会", "两会", "中央经济工作会议",
    "证监会主席", "央行行长", "财政部长", "鲍威尔", "特朗普", "习近平", "普京",
    "关税", "制裁", "出口管制", "稀土管制", "停火", "开战", "战争", "地缘",
    "熔断", "暂停交易", "重大资产重组", "全面注册制", "印花税", "IPO 暂停",
)
DEBUNK_WORDS = ("辟谣", "不实", "否认", "澄清", "系谣言", "纯属虚构", "无此事")
STALE_WORDS = ("去年", "此前", "曾于", "旧闻", "回顾", "重温")


def pool_label_of(it: dict) -> str:
    """来源池标签 = 消息等级 + 来源池名，例如 S·官方公告 / A·权威快讯 / C·自媒体传闻。"""
    src = str(it.get("source") or "")
    base, pool = src_grade(src)
    grade = str(it.get("grade") or base or "")
    if not pool:
        pool = {"S": "官方公告", "A": "权威快讯", "B": "券商研报", "C": "自媒体传闻"}.get(
            {"S": "A", "A": "B", "B": "C"}.get(grade, grade), "")
    if not pool:
        return ""
    if grade == "C":                     # 传闻/转述一律落到自媒体池，不借用权威源的名头
        pool = "自媒体传闻"
    return "%s·%s" % (grade or base, pool)


def grade_of(it: dict) -> dict:
    """返回 {grade, flags, alert, momentum, extra}（S/A/B/C + 附加标记）。"""
    title = str(it.get("title") or "")
    summary = str(it.get("summary") or "")
    src = str(it.get("source") or "")
    blob = title + " " + summary
    flags: list[str] = []
    momentum = 1.0

    # 1) 基础分级：来源池优先，其次事件强度
    base, pool = src_grade(src)
    strong = any(w in blob for w in GRADE_S_WORDS)
    # 英文重大事件：只对境外通讯社生效（路透/彭博/美联社），
    # 中文词表匹配不到英文标题，不加这一条外媒就永远上不了 S
    low = blob.lower()
    # 必须整词匹配：「war」不能命中 warning / software / toward
    strong_en = bool(_GRADE_S_EN_RE.search(low)) if low else False
    mid = any(w in blob for w in GRADE_A_WORDS)
    if base == "C":
        grade = "C"                      # 自媒体源永远到不了 A/S
    elif base == "B":
        # 券商研报 / 产业媒体：即便正文提到"央行""立案"这类词，也不能升到 S/A，
        # 最多到 B（S 只给官方落地公告与监管突发）
        grade = "B"
    elif base == "S" and pool == "境外通讯社" and not (strong or strong_en):
        # 路透/彭博/美联社的日常快讯按 A 级权威快讯处理，
        # 只有命中重大事件词（立案、重组、停牌这类核实过的公告）才升到 S
        grade = "A"
        pool = "境外权威"
    elif base == "S" or strong or strong_en:
        grade = "S"
    elif base == "A" or mid:
        grade = "A"
    else:
        grade = "C"
    if not pool:
        pool = {"S": "官方公告", "A": "权威快讯", "B": "券商研报", "C": "自媒体传闻"}.get(grade, "权威快讯")
    # 内容本身就是二手转述 / 小道消息：压到 C（官方公告原文除外）
    if base == "C" or (any(w in blob for w in C_CONTENT_WORDS) and not (base == "S" and strong)):
        if grade != "C":
            grade = "C"
            pool = "自媒体传闻"

    # 【已按要求删除】传闻打折 / 辟谣降动量 / 旧闻重复打折 这三条附加子规则，不再生效。
    # 只保留：重点事件 / 关键人物 → 不分等级快速推送
    if any(w in blob for w in KEY_EVENT_WORDS):
        flags.append("key")

    # 5) 警报分级：S 级 + 板块共振才 RED；A 级 + 明确方向 + 板块命中才 ORANGE
    boards = list(it.get("boards") or [])
    pol = it.get("polarity") or "neutral"
    if grade == "S" and boards and pol == "bull" and not flags:
        alert = "red"
    elif grade == "A" and boards and pol in ("bull", "bear") and not flags:
        alert = "orange"
    elif grade in ("S", "A", "B") and (boards or pol in ("bull", "bear")):
        alert = "yellow"
    else:
        alert = "green"
    # 重点事件 / 关键人物：不分等级，警报至少 🟠
    if "key" in flags and alert in ("green", "yellow"):
        alert = "orange"

    # 境外资讯一律按 S：外媒（含 Seeking Alpha 这类原本 B 级的产业媒体）统一给 S
    if pool in ("境外通讯社", "境外权威") or str(it.get("market") or "") == "ovs" or src in _FOREIGN_NAMES:
        grade = "S"
    else:
        # 境内分级（推送配比 S≥5成 / A 3成 / B 1成 / C 1成 需要四个档位都有货）：
        #   S = 国家级重大事件 / 官方原文（国常会、政治局、降准降息、印花税、证监会立案、交易所原文）
        #   A = 权威快讯 / 上市公司重大事项（中标、业绩预增、涨价、获批…）
        #   B = 券商研报、上市公司例行公告、产业媒体评述
        #   C = 传闻 / 自媒体二次转述 / 无主体花边
        if base == "S" and pool == "官方公告":
            grade = "S"
        elif any(w in blob for w in DOMESTIC_S_WORDS):
            grade = "S"
        elif base == "C":
            grade = "C"
        elif base == "B":
            grade = "B"
        elif mid:
            grade = "A"
        else:
            grade = "A"
        # 低价值杂讯 → C（社会民生/花边/没有板块落点的流水快讯）：
        # 推送配比里 C 占 1 成，靠这一档把无关市场的条目沉下去
        if grade == "A" and not any(w in blob for w in GRADE_A_WORDS):
            _boards = list(it.get("boards") or [])
            _soft = any(w in blob for w in C_SOFT_WORDS)
            if _soft or _boards == ["市场"]:
                grade = "C"
                pool = "自媒体传闻"
    it["grade"] = grade
    it["pool"] = pool
    it["pool_label"] = SRC_POOL_LABEL.get(pool, pool)
    it["grade_base"] = base or "内容"
    it["flags"] = flags
    it["alert"] = alert
    it["momentum"] = round(momentum, 2)
    return it


FLAG_TEXT = {"key": "重点事件·快速推送"}   # 其余标记已随附加规则删除


def mark_dup(items: list[dict], existing: set[str]) -> None:
    """【已按要求删除】不再识别重复推送、不再给旧消息打【重复推送｜刺激衰减】、不再降动量。

    函数保留为空实现，调用方无需改动。
    """
    return None


def market_of(text: str, source: str = "") -> str:
    """国内 / 国外市场：命中海外词、或源本身是外盘就是 ovs。"""
    blob = f"{text} {source}".lower()
    for w in OVERSEAS_WORDS:
        if w.lower() in blob:
            return "ovs"
    if source in ("华尔街日报", "MarketWatch", "CNBC", "Yahoo财经", "Investing", "GoogleNews",
                  "金融时报", "路透", "彭博", "美联社", "Benzinga", "FinancialJuice", "Seeking Alpha",
                  "Barron's", "BusinessInsider", "Fortune", "Forbes", "Economist", "CNNBusiness",
                  "FoxBusiness", "YahooFinance", "Nasdaq", "NYTimes", "WashingtonPost", "Guardian",
                  "BBCBusiness", "NikkeiAsia", "SCMP", "StraitsTimes", "ZeroHedge", "TheStreet",
                  "Investopedia", "MNI", "CoinDesk", "OilPrice", "Mining", "TechCrunch",
                  "VentureBeat", "共同社", "日本经济新闻", "韩联社", "印度经济时报"):
        return "ovs"
    return "dom"


def _hhmmss(v) -> str:
    if not v:
        return ""
    s = str(int(v)).zfill(6)
    return f"{s[0:2]}:{s[2:4]}:{s[4:6]}"


def _yi(v, nd=2) -> float:
    try:
        return round(float(v) / 1e8, nd)
    except Exception:
        return 0.0


def normalize_stock(row: dict) -> dict:
    zttj = row.get("zttj") or {}
    days, ct = zttj.get("days") or 0, zttj.get("ct") or 0
    stat = f"{days}天{ct}板" if days and ct else ""
    return {
        "code": str(row.get("c") or ""),
        "name": row.get("n") or "",
        "sector": row.get("hybk") or "其他",
        "price": round(float(row.get("p") or 0) / 1000, 2),
        "pct": round(float(row.get("zdp") or 0), 2),
        "amount": _yi(row.get("amount")),
        "float_mv": _yi(row.get("ltsz")),
        "turnover": round(float(row.get("hs") or 0), 2),
        "streak": int(row.get("lbc") or 1),
        "first_seal": _hhmmss(row.get("fbt")),
        "last_seal": _hhmmss(row.get("lbt")) or _hhmmss(row.get("fbt")),
        "broken_times": int(row.get("zbc") or 0),
        "seal_amount": _yi(row.get("fund")),
        "stat": stat,
    }


def normalize_broken(row: dict) -> dict:
    return {
        "code": str(row.get("c") or ""),
        "name": row.get("n") or "",
        "sector": row.get("hybk") or "其他",
        "pct": round(float(row.get("zdp") or 0), 2),
        "amount": _yi(row.get("amount")),
        "float_mv": _yi(row.get("ltsz")),
        "turnover": round(float(row.get("hs") or 0), 2),
        "first_seal": _hhmmss(row.get("fbt")),
        "broken_times": int(row.get("zbc") or 0),
        "amplitude": round(float(row.get("zf") or 0), 2),
    }


def fetch_zt_pool(date: str) -> tuple[list[dict], int]:
    """date: YYYYMMDD。返回 (集合, 当日涨停总数)。"""
    url = (
        f"{EM_BASE}/getTopicZTPool?ut={EM_UT}&dpt=wz.ztzt&Pageindex=0&pagesize=320"
        f"&sort=fbt%3Aasc&date={date}"
    )
    data = _json(url, ref="https://quote.eastmoney.com/")
    payload = data.get("data") or {}
    pool = payload.get("pool") or []
    total = int(payload.get("tc") or len(pool))
    return [normalize_stock(r) for r in pool], total


def fetch_zb_pool(date: str) -> list[dict]:
    url = (
        f"{EM_BASE}/getTopicZBPool?ut={EM_UT}&dpt=wz.ztzt&Pageindex=0&pagesize=320"
        f"&sort=fbt%3Aasc&date={date}"
    )
    data = _json(url, ref="https://quote.eastmoney.com/")
    return [normalize_broken(r) for r in ((data.get("data") or {}).get("pool") or [])]


def to_em_date(d: str) -> str:
    return d.replace("-", "").strip()


def to_iso_date(d: str) -> str:
    d = d.strip().replace("/", "-")
    if len(d) == 8 and d.isdigit():
        return f"{d[0:4]}-{d[4:6]}-{d[6:8]}"
    return d


def guess_trade_date(cfg_date: str | None = None, max_back: int = 12) -> str:
    """从给定日期（默认今天）往回找最近一个有涨停数据/或最近的工作日。"""
    if cfg_date:
        base = datetime.strptime(to_iso_date(cfg_date), "%Y-%m-%d").date()
    else:
        base = _date.today()
    for i in range(max_back):
        d = base - timedelta(days=i)
        if d.weekday() >= 5:
            continue
        iso = d.isoformat()
        try:
            stocks, total = fetch_zt_pool(to_em_date(iso))
            if stocks or total:
                return iso
        except FetchError:
            continue
    return base.isoformat()


_HEX_ENT = {"&nbsp;": " ", "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'"}


def _strip_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", "", s or "")
    for k, v in _HEX_ENT.items():
        s = s.replace(k, v)
    return re.sub(r"\s+", " ", s).strip()


def concept_tags(text: str) -> list[str]:
    t = text or ""
    hits = []
    for tag, words in _TAG_MAP.items():
        if any(w in t for w in words):
            hits.append(tag)
    return hits


def sectors_to_tags(sectors: list[str]) -> set[str]:
    out: set[str] = set()
    for sec in sectors:
        sec = sec or ""
        out.add(sec)
        for tag, keys in SECTOR_TAG_RULES:
            if any(k in sec for k in keys):
                out.add(tag)
        out.update(concept_tags(sec))
    return out


def _sina_page(page: int, page_size: int = 100) -> list[dict]:
    """抓新浪 7x24 的某一页（供并发调用）。"""
    q = urllib.parse.urlencode(
        {"page": page, "page_size": page_size, "zhibo_id": 152, "tag_id": 0, "dire": "f", "dpc": 1}
    )
    try:
        data = _json(f"{SINA_FEED}?{q}", ref="https://finance.sina.com.cn/7x24/")
    except FetchError:
        return []
    return (((data.get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []


def fetch_sina_news(pages: int = SINA_PAGES_FULL, page_size: int = 100,
                    cutoff: str = "", max_pages: int = 0) -> list[dict]:
    """新浪 7x24 滚动快讯：按「时间覆盖」翻页。

    给了 cutoff（一般是昨天 00:00）就一直翻到最早一条早于它为止，
    保证 24 小时每个时段都有货；没给就只翻 pages 页。
    一页 100 条 ≈ 1 小时左右，所以 20 页只够 19 小时 —— 这是以前
    早上 5 点到 10 点那段资讯缺失的原因。
    """
    cap = max(1, int(max_pages or pages))
    page_lists: list[list] = []
    try:
        from . import parallel
        pg = 1
        while pg <= cap:
            batch = list(range(pg, min(pg + 12, cap + 1)))
            pg = batch[-1] + 1
            got = 0
            hit_end = False
            lists = parallel.run_all(lambda n: _sina_page(n, page_size), batch,
                                     workers=len(batch), budget=22.0, timeout=9.0)
            for lst in lists or []:
                if not lst:
                    continue
                got += len(lst)
                page_lists.append(lst)
                if cutoff and str(lst[-1].get("create_time") or "") < cutoff:
                    hit_end = True
            if got == 0 or not cutoff or hit_end:
                break
    except Exception:
        page_lists = [_sina_page(pg, page_size) for pg in range(1, cap + 1)]
    items: list[dict] = []
    for lst in page_lists:
        if not lst:
            continue
        for it in lst:
            ts = it.get("create_time") or ""
            text = _strip_html(it.get("rich_text") or "")
            if not ts or not text:
                continue
            tags = [t.get("name") for t in (it.get("tag") or []) if isinstance(t, dict) and t.get("name")]
            items.append(
                {
                    "id": f"sina:{it.get('id')}",
                    "ts": ts,
                    "date": ts[:10],
                    "title": text[:120],
                    "summary": text if len(text) > 120 else "",
                    "source": "新浪财经7x24",
                    "url": it.get("docurl") or "",
                    "tags": tags,
                }
            )
    return items


def _ths_page(page: int) -> list[dict]:
    try:
        data = _json(f"{THS_FEED}?page={page}&tag=&track=website",
                     ref="https://news.10jqka.com.cn/")
    except FetchError:
        return []
    return (data.get("data") or {}).get("list") or []


def fetch_ths_news(pages: int = THS_PAGES_FULL) -> list[dict]:
    """同花顺快讯：多页并发抓，按时间倒序返回。"""
    items: list[dict] = []
    try:
        from . import parallel
        page_lists = parallel.run_all(_ths_page, list(range(1, pages + 1)),
                                      workers=max(1, pages), budget=20.0, timeout=9.0)
    except Exception:
        page_lists = [_ths_page(pg) for pg in range(1, pages + 1)]
    for lst in page_lists:
        if not lst:
            continue
        for it in lst:
            try:
                ts = datetime.fromtimestamp(int(it.get("ctime") or 0)).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                ts = ""
            title = _strip_html(it.get("title") or "")
            if not ts or not title:
                continue
            tags = [t.get("name") for t in (it.get("tags") or []) if isinstance(t, dict) and t.get("name")]
            items.append(
                {
                    "id": f"ths:{it.get('id')}",
                    "ts": ts,
                    "date": ts[:10],
                    "title": title,
                    "summary": _strip_html(it.get("digest") or "")[:400],
                    "source": "同花顺财经",
                    "url": it.get("url") or "",
                    "tags": tags,
                }
            )
    return items


def fetch_cls_news(limit: int = 20) -> list[dict]:
    """财联社电报：m.cls.cn 的页面里带着 __NEXT_DATA__（SSR），不用签名接口。"""
    items: list[dict] = []
    try:
        raw = _http(CLS_TELEGRAPH, ref="https://www.cls.cn/telegraph", timeout=15, retries=1)
    except FetchError:
        return items
    text = raw.decode("utf-8", "replace")
    marker = "__NEXT_DATA__ = "
    pos = text.find(marker)
    if pos < 0:
        return items
    try:
        data, _ = json.JSONDecoder().raw_decode(text[pos + len(marker):])
    except ValueError:
        return items
    initial = (data.get("props") or {}).get("initialState") or {}
    roll = initial.get("roll_data") or []
    for it in roll[:limit]:
        if not isinstance(it, dict):
            continue
        ctext = _strip_html(it.get("content") or it.get("brief") or "")
        if not ctext:
            continue
        try:
            when = int(it.get("ctime") or it.get("modified_time") or 0)
            ts = datetime.fromtimestamp(when).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            continue
        title = _strip_html(it.get("title") or "") or ctext[:120]
        plates = [
            q.get("name")
            for q in (it.get("plate_list") or [])
            if isinstance(q, dict) and q.get("name")
        ]
        items.append(
            {
                "id": f"cls:{it.get('id')}",
                "ts": ts,
                "date": ts[:10],
                "title": title,
                "summary": ctext if len(ctext) > 120 else "",
                "source": "财联社电报",
                "url": it.get("shareurl") or "",
                "tags": plates,
            }
        )
    return items



def _tag_source(it: dict) -> dict:
    """补上分级与通道标签（L1 财联社 / L2 新浪 / L3 研报…）。"""
    src = str(it.get("source") or "")
    tier, chan = SOURCE_META.get(src, (TIER_L2, "other"))
    it.setdefault("tier", tier)
    it.setdefault("channel", chan)
    it.setdefault("market", market_of((it.get("title") or "") + " " + (it.get("summary") or ""), src))
    it.setdefault("lag_risk", bool(it.get("lag_risk")))
    return it


# 全文检索返回的是新浪全站新闻，混着招聘/社会/娱乐稿：必须带这些财经/产业词才算
_FULLTEXT_BIZ = (
    "股", "涨停", "跌停", "亿元", "万元", "美元", "营收", "净利", "利润", "业绩", "订单",
    "中标", "合同", "产能", "量产", "出口", "进口", "关税", "上市", "融资", "并购", "收购",
    "重组", "牌照", "批准", "许可", "专利", "报价", "价格", "市占", "销量", "产量", "财报",
    "亏损", "基金", "债券", "利率", "汇率", "券商", "保险", "银行", "投资", "证券", "监管",
    "招标", "研发", "IPO", "增发", "配股", "回购", "分红", "市值", "估值", "目标价", "评级",
    "涨", "跌", "股价", "开工", "投产", "签署", "产线", "客户", "供应链", "市场份额",
)
# 全站新闻里明显不是财经资讯的稿子（招聘/校园/社会/文体）直接丢
_FULLTEXT_NOISE = ("招聘", "启事", "实习", "学生", "校园", "大学", "学院", "组图", "视频", "直播",
                   "图集", "网友", "记者", "访谈", "纪实", "散文", "诗词", "旅游", "美食",
                   "足球", "篮球", "赛事", "演唱会", "电影", "电视剧", "海报", "征文")


def _fulltext_biz(title: str, summary: str) -> bool:
    """只按标题判断：标题里没有财经/商业词的全站稿（地方办公/招聘/社会）不要。"""
    t = str(title or "")
    if any(w in t for w in _FULLTEXT_NOISE):
        return False
    if not any(w in t for w in _FULLTEXT_BIZ):
        return False
    return True


def _fulltext_one(kw: str, size: int, cutoff: float) -> list[dict]:
    """单个关键词的新浪全文检索结果（失败返回空）。"""
    try:
        data = _json(SINA_SEARCH % (urllib.parse.quote(kw), size),
                     ref="https://search.sina.com.cn/")
    except FetchError:
        return []
    out = []
    for it in ((data.get("data") or {}).get("list") or []):
        try:
            when_ts = int(it.get("ctime") or 0)
        except Exception:
            continue
        if when_ts < cutoff:
            continue
        title = _strip_html(it.get("title") or "")
        summary = _strip_html(it.get("intro") or "")[:400]
        if not title or not _fulltext_biz(title, summary):
            continue
        ts = datetime.fromtimestamp(when_ts).strftime("%Y-%m-%d %H:%M:%S")
        out.append({
            "id": "sinafull:%s" % (it.get("dataid") or news_key(title)[:20]),
            "ts": ts,
            "date": ts[:10],
            "title": title,
            "summary": summary,
            "source": "新浪全文",
            "url": it.get("url") or "",
            "tags": [kw],
            "scan_kw": kw,
        })
    return out


def fetch_sina_fulltext(hours: int = 18, size: int = 30, keywords=None) -> list[dict]:
    """L2 兜底扫描：新浪全文库按关键词检索，捞滚动快讯一闪而过/漏掉的重大事件。

    关键词覆盖各产业（算力/芯片/机器人/6G/卫星/核电/医药/消费/资源/金融…），
    并发查（以前逐词串行，词一多就太慢）。返回的条目 channel=sina_full，前端显示「新浪全文」。
    """
    cutoff = time.time() - hours * 3600
    kws = list(keywords or SCAN_KEYWORDS)
    try:
        from . import parallel
        parts = parallel.run_all(lambda kw: _fulltext_one(kw, size, cutoff), kws,
                                 workers=6, budget=45.0, timeout=12.0)
    except Exception:
        parts = []
    out: dict[str, dict] = {}
    for rows in parts or []:
        for it in rows or []:
            key = news_key(it["title"])
            if not key or key in out:
                continue
            out[key] = it
    return sorted(out.values(), key=lambda x: x["ts"], reverse=True)


def fetch_research(limit: int = 12) -> list[dict]:
    """L3 研报：新浪财经研报中心最新列表，标题即观点，标记【信号滞后风险】。"""
    items: list[dict] = []
    try:
        raw = _http(RESEARCH_LIST, ref="https://finance.sina.com.cn/", timeout=15, retries=1)
    except FetchError:
        return items
    text = ""
    for enc in ("gbk", "gb18030", "utf-8"):
        try:
            text = raw.decode(enc)
            break
        except Exception:
            continue
    if not text:
        return items
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S):
        cells = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) < 5:
            continue
        title = cells[1]
        day = cells[3] if re.match(r"\d{4}-\d{2}-\d{2}", cells[3] or "") else ""
        org = cells[4] if len(cells) > 4 else ""
        if not title or not day:
            continue
        link = re.search(r'href="([^"]+)"', row)
        href = link.group(1) if link else ""
        if href.startswith("//"):
            href = "https:" + href
        rpt = re.search(r"rptid/(\d+)", href)
        items.append({
            "id": "rpt:%s" % (rpt.group(1) if rpt else news_key(title)),
            "ts": day + " 09:05:00",
            "date": day,
            "title": title,
            "summary": ("机构研报 · %s" % org) if org else "机构研报",
            "source": "研报",
            "url": href,
            "tags": ["研报"],
            "lag_risk": True,
            "org": org,
        })
        if len(items) >= limit:
            break
    return items


def fetch_l3_extra(limit: int = 8) -> list[dict]:
    """L3 财新 / 第一财经：两站都有反爬，本机往往取不到。

    这里做一次轻量尝试（拿到就并入，拿不到静默跳过），并在 LAST_ERROR 里留痕，
    保证调度链不断——真正的 L3 推演补充主力是研报。
    """
    items: list[dict] = []
    for name, url, ref in (
        ("财新", "https://search.caixin.com/search/search.jspa?keyword=%E7%BE%8E%E8%81%94%E5%82%A8&sort=time",
         "https://www.caixin.com/"),
        ("第一财经", "https://www.yicai.com/api/ajax/getlist?page=1&pagesize=20&type=news",
         "https://www.yicai.com/"),
    ):
        try:
            text = _http(url, ref=ref, timeout=10, retries=0).decode("utf-8", "replace")
        except Exception:
            continue
        titles = re.findall(r"<a[^>]+href=\"(https?://[^\"]+)\"[^>]*>([^<>]{10,60})</a>", text)
        for href, title in titles[:limit]:
            title = _strip_html(title)
            if not title or "版权" in title or len(title) < 10:
                continue
            items.append({
                "id": "%s:%s" % (SOURCE_META[name][1], news_key(title)),
                "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "date": datetime.now().strftime("%Y-%m-%d"),
                "title": title,
                "summary": "%s · 推演补充" % name,
                "source": name,
                "url": href,
                "tags": [name],
                "lag_risk": True,
            })
    return items


def news_key(title: str) -> str:
    """去重键：剥掉「财联社X月X日电，」「【xxx】」这类前缀和标点，跨源同一条只留一条。"""
    t = str(title or "")
    t = re.sub(r"^财联社\s*\d+月\d+日电[，,：:]?", "", t)
    t = re.sub(r"^【[^】]{0,40}】", "", t)
    t = re.sub(r"^\[[^\]]{0,40}\]", "", t)
    t = re.sub(r"\s+", "", t)
    t = re.sub(r"[，。！？、；：“”‘’…（）()【】\[\]《》<>!?,.;:\"'\-—_|/\\]", "", t)
    return t[:36]


def _news_key(item: dict) -> str:
    return news_key(item.get("title") or "")


def _fingerprint(title: str) -> str:
    """指纹：剥掉「财联社X日电」「【xx】」前缀与标点后的标题（保留数字与量词，避免误合并）。"""
    return news_key(title)[:24]


_GRADE_RANK = {"S": 3, "A": 2, "B": 1, "C": 0}

# 等级上调一档：按需求把所有资讯整体抬一级 —— A（含快讯）→ S，B → A，C → B。
# 只影响展示等级，来源池（S·官方公告 / A·权威快讯…）保持原样以便溯源。
GRADE_UP = {"A": "S", "B": "A", "C": "B", "S": "S"}


# 停牌 / 复牌这类纯流程公告：不留资讯流（股票、基金都算）
SUSPEND_WORDS = ("停牌", "暂停上市", "暂缓上市", "暂停交易", "恢复交易", "复牌",
                 "停复牌", "临时停牌", "停牌核查", "暂停转让")
SUSPEND_FUND_WORDS = ("基金停牌", "ETF停牌", "LOF停牌", "基金暂停", "暂停申购", "暂停赎回")

# 按需求屏蔽的三类资讯：首购 / 逆回购 / 退市，一律不进资讯流
DROP_WORDS = ("首购", "逆回购", "终止上市决定", "终止上市并摘牌", "退市整理期",
              "被摘牌", "实施退市")
# 注意：「退市风险警示」属于风险提示、不是退市本身，不能一刀切，
# 只有出现「终止上市 / 摘牌 / 退市整理」这类确定性表述才屏蔽


def drop_suspended(items: list[dict]) -> list[dict]:
    """剔除不进资讯流的条目：停牌/复牌流程公告 + 首购/逆回购/退市类。"""
    out = []
    for it in items or []:
        blob = str(it.get("title") or "") + " " + str(it.get("summary") or "")
        if any(w in blob for w in SUSPEND_WORDS) or any(w in blob for w in SUSPEND_FUND_WORDS):
            continue
        if any(w in blob for w in DROP_WORDS):      # 首购 / 逆回购 / 退市 之类不进资讯流
            continue
        out.append(it)
    return out


def only_new(items: list[dict]) -> list[dict]:
    """规则 2：只保留库里没有写过的条目（重复推送不再入库）。"""
    return [it for it in (items or []) if not it.get("_already_saved")]


_BIGRAM_STOP = set("的了和是在有为与及等也就都而并或但如若则因此其该这那一个我你他它"
                   "上下前后中内外部份次月日年间元万亿点%％")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?%?")


def _plain_title(text: str) -> str:
    """只去前缀和标点、保留正文的标题（news_key 会把【】里的内容一起剥掉，
    新浪那种「【标题】正文」整条都在括号里，用它取关键词会得到空集）。"""
    t = str(text or "")
    t = re.sub(r"^财联社\s*\d+月\d+日电[，,：:]?", "", t)
    m = re.match(r"^【([^】]{2,})】", t)
    if m:
        t = m.group(1) + " " + t[m.end():]
    t = re.sub(r"\s+", "", t)
    t = re.sub(r"[，。！？、；：\"\"''…（）()【】\[\]《》<>!?,.;:\"'\-—_|/\\]", "", t)
    return t[:60]


def _keywords(text: str) -> set[str]:
    """标题关键词集合：中文双字词 + 数字/金额 + 英文词。

    双字切片比单字区分度高得多（"国常会稳市" vs "国常会定调" 不会互相误判成重复），
    又能容忍原标题被不同媒体改写过。
    """
    v = _plain_title(text)
    if not v:
        return set()
    out: set[str] = set()
    # 英文词 / 缩写
    for w in re.findall(r"[A-Za-z]{2,}", v):
        out.add(w.lower())
    # 数字与金额（涨跌幅、亿元、BP 这些）
    for w in _NUM_RE.findall(v):
        out.add(w)
    # 中文双字词
    cjk = "".join(re.findall(r"[\u4e00-\u9fa5]", v))
    for i in range(len(cjk) - 1):
        bg = cjk[i:i + 2]
        if bg[0] in _BIGRAM_STOP and bg[1] in _BIGRAM_STOP:
            continue
        out.add(bg)
    return out


def _completeness(it: dict) -> tuple:
    """「信息更全」的排序键：正文长度优先，其次等级高、时间新。"""
    body = len(str(it.get("summary") or "")) + len(str(it.get("title") or ""))
    return (_GRADE_RANK.get(str(it.get("grade") or ""), 0), body,
            str(it.get("ts") or ""))


def _entity(text: str) -> str:
    """标题里的主体（公司名 / 指数名）：冒号前那一段，只留汉字字母（数字不要，
    否则「宁德时代拟20亿」和「宁德时代拟25亿」会被当成两个主体）。"""
    t = _plain_title(text)
    seg = re.split(r"[：:]", t, maxsplit=1)[0]
    # 砍掉「拟/将/发布/中标/调整…」这类动词及其后的内容，只留主体名
    seg = re.split(r"拟|将|计划|发布|公布|中标|调整|宣布|获得|收到|实现|完成", seg, maxsplit=1)[0]
    cjk = "".join(re.findall(r"[\u4e00-\u9fa5A-Za-z]", seg))
    return cjk[:8]


def _numbers(text: str) -> set[str]:
    return set(_NUM_RE.findall(_plain_title(text)))


def _same_event(a: dict, b: dict, cover: float, jac: float, ratio: float) -> bool:
    """是不是同一件事：先看关键词覆盖率，再用「主体 + 数字」把不同公司的同类公告挡掉。"""
    if cover < ratio and jac < ratio * 0.75:
        return False
    ta, tb = str(a.get("title") or ""), str(b.get("title") or "")
    ea, eb = _entity(ta), _entity(tb)
    # 主体不同（互不包含）→ 不同公司/不同指数，绝不能合并
    if ea and eb and len(ea) >= 2 and len(eb) >= 2 and ea not in eb and eb not in ea:
        if cover < 0.9:
            return False
    # 两边都带数字却没有一个相同 → 金额/股数/比例都对不上，属于不同公告
    na, nb = _numbers(ta), _numbers(tb)
    if na and nb and not (na & nb) and cover < 0.9:
        return False
    return True


# ── 同一事件限流：同一件事最多留 2~3 次（进展类），其余丢弃 ──
_EVENT_KINDS = (
    ("回购", ("回购", "buyback", "repurchase")),
    ("增持", ("增持", "increase stake")),
    ("减持", ("减持", "cut stake", "stake sale")),
    ("中标", ("中标", "wins order", "wins contract")),
    ("立案调查", ("立案", "调查", "probe", "investigation")),
    ("财报", ("财报", "业绩", "earnings", "quarterly results", "q1", "q2", "q3", "q4")),
    ("停牌退市", ("停牌", "退市", "halt", "delist")),
    ("并购重组", ("重组", "收购", "并购", "merger", "acquisition", "takeover")),
    ("指数调样", ("指数", "样本", "index rebalance", "index review")),
    ("政策会议", ("国常会", "政治局", "会议", "fomc", "meeting")),
    ("数据发布", ("cpi", "ppi", "pmi", "gdp", "非农", "社融", "payrolls")),
)


def _event_sig(it: dict) -> str:
    """事件签名 = 主体 + 事件类型。同签名视为「同一件事的不同进展」。"""
    title = str(it.get("title") or "")
    low = title.lower()
    ent = _entity(title)
    kind = ""
    for k, words in _EVENT_KINDS:
        if any(w in low for w in words):
            kind = k
            break
    if not ent and not kind:
        return ""
    return "%s|%s" % (ent, kind or "通用")


def _impact(it: dict) -> tuple:
    """「影响大」的排序键：等级 > 有板块 > 方向明确 > 正文长 > 时间新。"""
    return (_GRADE_RANK.get(str(it.get("grade") or ""), 0),
            1 if it.get("boards") else 0,
            1 if str(it.get("polarity") or "") in ("bull", "bear") else 0,
            len(str(it.get("summary") or "")) + len(str(it.get("title") or "")),
            str(it.get("ts") or ""))


def cap_repeats(items: list[dict], per_event: int = 3) -> list[dict]:
    """同一事件最多留 per_event 条（默认 3）：只保留影响最大的那几次。"""
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for it in items or []:
        sig = _event_sig(it)
        if not sig:
            order.append("")
            groups.setdefault("", []).append(it)
            continue
        if sig not in groups:
            groups[sig] = []
            order.append(sig)
        groups[sig].append(it)

    out: list[dict] = []
    for sig in dict.fromkeys(order):
        rows = groups.get(sig) or []
        if not sig or len(rows) <= per_event:
            out.extend(rows)
            continue
        rows = sorted(rows, key=_impact, reverse=True)[:per_event]
        rows.sort(key=lambda x: str(x.get("ts") or ""), reverse=True)
        out.extend(rows)
    return out


def _norm_title(text: str) -> str:
    """标题归一化：去来源前缀、【】、空白与标点（只为算相似度）。"""
    t = str(text or "")
    t = re.sub(r"^财联社\s*\d+月\d+日电[，,：:]?", "", t)
    t = re.sub(r"^【([^】]{1,60})】", r"\1", t)
    t = re.sub(r"\s+", "", t)
    t = re.sub(r"[，。！？、；：“”‘’…（）()【】\[\]《》<>!?,.;:\"'\-—_|/\\]", "", t)
    return t


def _title_sim(a: str, b: str) -> float:
    """两条标题的相似度（0~1，SequenceMatcher）。"""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a, b).ratio()


def dedupe_news(items: list[dict], ratio: float = 0.70) -> list[dict]:
    """重复资讯合并：标题相似度 >= 70% 就算同一条，只留「信息最全」的那一条。

    （以前是关键词覆盖率判定，容易把同一主体、不同事件的新闻误合并；
      现在改成整条标题的相似度，阈值 0.70。）
    保留：正文更长／等级更高／时间更新的那一条；被合并掉的来源记到 also，条数记到 dup。
    性能：倒排索引只比对「共享关键词」的候选，几千条仍是秒级。
    """
    kept: list[dict] = []
    index: dict[str, list[int]] = {}       # 关键词 -> kept 下标
    kw_of: dict[int, set[str]] = {}
    nt_of: dict[int, str] = {}             # kept 下标 -> 归一化标题
    cc_of: dict[int, Counter] = {}         # kept 下标 -> 字符计数（O(n) 上界预筛）

    for it in sorted(items, key=lambda x: (_GRADE_RANK.get(str(x.get("grade") or ""), 0),
                                           str(x.get("ts") or "")), reverse=True):
        title = str(it.get("title") or "")
        if not title.strip():
            continue
        nt = _norm_title(title)
        if not nt:
            continue
        kws = _keywords(title)
        fp = _fingerprint(title)
        cc = Counter(nt)
        ln = len(nt)

        # 候选：共享关键词的桶（没关键词的用标题指纹前缀兜底）
        cand: dict[int, int] = {}
        for kw in list(kws)[:8]:
            for idx in index.get(kw, ()):
                cand[idx] = cand.get(idx, 0) + 1
        rank = sorted(cand.items(), key=lambda kv: -kv[1])[:12]

        dup_at = -1
        for idx, _hit in rank:
            knt = nt_of.get(idx) or ""
            if not knt:
                continue
            # SequenceMatcher 很贵：先用长度和字符多重集重合度做上界预筛。
            # 两道上界都低于阈值时一定不可能相似，绝不影响合并结果。
            lb = len(knt)
            if 2 * min(ln, lb) / (ln + lb) < ratio:
                continue
            kcc = cc_of.get(idx)
            if kcc is not None:
                inter = sum((cc & kcc).values())
                if 2 * inter / (ln + lb) < ratio:
                    continue
            if _title_sim(nt, knt) >= ratio:
                dup_at = idx
                break

        if dup_at >= 0:
            keep = kept[dup_at]
            # 更全的那条留下：把原来的降级成「被合并」
            if _completeness(it) > _completeness(keep):
                merged = dict(it)
                also = list(keep.get("also") or [])
                src = keep.get("source")
                if src and src != merged.get("source") and src not in also:
                    also.append(src)
                merged["also"] = also
                merged["dup"] = int(keep.get("dup") or 0) + 1
                old_kws = kw_of.get(dup_at) or set()
                for kw in old_kws:
                    lst = index.get(kw)
                    if lst and dup_at in lst:
                        lst.remove(dup_at)
                kept[dup_at] = merged
                kw_of[dup_at] = kws
                nt_of[dup_at] = nt
                cc_of[dup_at] = cc
                for kw in kws:
                    index.setdefault(kw, []).append(dup_at)
            else:
                also = keep.setdefault("also", [])
                src = it.get("source")
                if src and src not in also and src != keep.get("source"):
                    also.append(src)
                keep["dup"] = int(keep.get("dup") or 0) + 1
            continue

        kept.append(it)
        pos = len(kept) - 1
        kw_of[pos] = kws
        nt_of[pos] = nt
        cc_of[pos] = cc
        for kw in kws:
            index.setdefault(kw, []).append(pos)
    return kept


def collect_news(pages_sina: int = SINA_PAGES_FULL, pages_ths: int = THS_PAGES_FULL, cutoff: str = "",
                 fulltext: bool = False, research: bool = True) -> list[dict]:
    """按分级合并去重，按时间倒序。

    顺序即优先级：L1 财联社 → L2 新浪滚动 → L2 同花顺 → L2 新浪全文兜底 → L3 研报。
    同一条标题跨源出现时，保留先出现的（更高一级）那条，但会把低级的溯源记到 also 里。
    """
    seen: dict[str, dict] = {}
    # 数据源清单来自 providers.py（可在 设置 → 资讯数据源 里禁用某个源）
    from . import providers as _pv
    from . import feeds as _feeds
    ctx = {"pages_sina": pages_sina, "pages_ths": pages_ths, "cutoff": cutoff,
           "max_pages": max(pages_sina, SINA_PAGES_MAX) if cutoff else 0}
    batches = []
    feeds_done = False
    for p in _pv.enabled_providers("news"):
        if p.group == "wallstreet":
            continue          # 外媒走 wallstreet.fetch_all（pipeline.sync_wallstreet）
        if p.group == "feeds":
            if feeds_done:
                continue
            feeds_done = True
            try:
                batches.append(_feeds.collect(light=pages_sina <= SINA_PAGES_LIGHT))
            except Exception:
                pass
            continue
        if p.name == "sina_fulltext" and not fulltext:
            continue
        if p.name == "research" and not research:
            continue
        try:
            batches.append(p.fetch("news", **ctx))
        except Exception:
            pass
    for batch in batches:
        for it in batch:
            key = _news_key(it)
            if not key:
                continue
            if key in seen:
                seen[key].setdefault("also", []).append(it.get("source"))
                continue
            tags = list(dict.fromkeys((it.get("tags") or []) + concept_tags(it["title"] + it.get("summary", ""))))
            it["tags"] = tags
            seen[key] = _tag_source(it)
    return dedupe_news(sorted(seen.values(), key=lambda x: x["ts"], reverse=True))


def mark_related(news: list[dict], sectors: list[str], existing_keys=None) -> list[dict]:
    """给资讯打上 related 标记 + 利好/利空归类。"""
    from .wallstreet import classify  # 本地导入，避免循环依赖

    tagset = sectors_to_tags(sectors)
    out = []
    for it in news:
        tags = set(it.get("tags") or [])
        hit = sorted(tags & tagset)
        it = dict(it)
        it["tags"] = sorted(tags)
        title = it.get("title") or ""
        it["related"] = bool(hit) or bool(set(concept_tags(title)) & tagset)
        it["hit"] = hit
        cls = classify(title, it.get("summary") or "")
        it["polarity"] = cls["polarity"]
        it["score"] = cls["score"]
        it["hits"] = cls["hits"]
        it["conflict"] = cls["conflict"]
        # 板块 / 概念 + 国内市场还是国外市场：利好利空都要落到具体方向上
        try:
            from .wallstreet import impact_boards
            it["boards"] = impact_boards(title + " " + (it.get("summary") or ""))
        except Exception:
            it["boards"] = []
        if not it["boards"]:
            # 兜底：每条资讯都要落到板块/概念上，宁可粗分类也不留空
            _blob = title + " " + (it.get("summary") or "")
            if any(w in _blob for w in ("指数", "期货", "汇率", "国债", "收益率", "逆回购",
                                        "净回笼", "非农", "CPI", "PMI", "美联储")):
                it["boards"] = ["宏观"]
            elif any(w in _blob for w in ("公告", "重组", "收购", "停牌", "复牌", "问询", "立案",
                                          "处罚", "退市", "回购", "增持", "减持", "中标", "合同")):
                it["boards"] = ["公司公告"]
            else:
                it["boards"] = ["市场"]
        it["market"] = it.get("market") or market_of(title + " " + (it.get("summary") or ""),
                                                     it.get("source") or "")
        it = _tag_source(it)
        # 消息权重分级 + 传闻/辟谣/旧闻 + 警报电平
        it = grade_of(it)
        # 规则 2（保留，改为入库筛选）：库里已经写过的同一条，不再重复写入；
        # 不再打【重复推送｜刺激衰减】标签、不再降动量、不再把 S 降成 A。
        key = news_key(title)
        it["_already_saved"] = bool(existing_keys and key in existing_keys)
        out.append(it)
    return out


def collect_day(day: str, with_news: bool = True) -> dict:
    """采集某交易日：涨停池 + 炸板池 + 相关资讯。返回原始素材，不含评分。"""
    iso = to_iso_date(day)
    em = to_em_date(iso)
    stocks, total = fetch_zt_pool(em)
    broken = fetch_zb_pool(em)
    sectors = sorted({s["sector"] for s in stocks})
    news = []
    if with_news:
        news = mark_related(collect_news(), sectors)
    return {
        "date": iso,
        "stocks": stocks,
        "broken": broken,
        "limit_up_total": total,
        "sectors": sectors,
        "news": news,
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
    }


def pick_news_for_day(news: list[dict], day: str, lookback_hours: int = 6) -> list[dict]:
    """取某交易日复盘窗口的资讯：当日 00:00 到收盘，加上前一交易日晚上（18:00 起）。"""
    iso = to_iso_date(day)
    try:
        base = datetime.strptime(iso, "%Y-%m-%d")
    except Exception:
        return news
    start = (base - timedelta(days=1)).strftime("%Y-%m-%d 18:00:00")
    end = base.strftime("%Y-%m-%d 15:10:00")
    picked = [n for n in news if start <= (n.get("ts") or "") <= end]
    if picked:
        return picked
    # 历史补跑：资讯源拿不到当天快讯时，退化为"最新相关资讯"，由前端/复盘标注来源时间
    return [n for n in news if n.get("related")][:60] or news[:30]

# ---------------------------------------------------------------- 推送配比
PUSH_MIX = (("S", 0.50), ("A", 0.30), ("B", 0.10), ("C", 0.10))
NEWS_PUSH_CAP = 160


def push_mix(items: list[dict], cap: int = NEWS_PUSH_CAP,
             max_source_share: float = 0.38) -> list[dict]:
    """按推送配比组流：S ≥5成、A 3成、B 1成、C 1成。

    某个档位不够时，缺口按 S → A → B → C 的顺序用下一档补，
    保证条数不被削掉，同时尽量贴近配比。返回 S→A→B→C、同级时间从新到旧。
    """
    if not items:
        return []
    rank = {"S": 0, "A": 1, "B": 2, "C": 3}
    pool: dict[str, list[dict]] = {"S": [], "A": [], "B": [], "C": []}
    for it in items:
        g = str(it.get("grade") or "").upper()[:1]
        pool[g if g in pool else "A"].append(it)
    total = min(len(items), max(1, int(cap or NEWS_PUSH_CAP)))
    want = []
    for g, share in PUSH_MIX:
        n = int(round(total * share))
        if g == "S":
            n = int(total * 0.5 + 0.4999)      # S 只多不少：5 成以上
        want.append((g, n))
    # 单一来源不能霸屏：同一个源最多占 max_source_share（默认 38%），
    # 超出的条目先让位给其他源，实在凑不够再放回来
    src_cap = max(6, int(total * max_source_share))
    picked: dict[str, list[dict]] = {"S": [], "A": [], "B": [], "C": []}
    deferred: list[dict] = []
    used = 0
    per_src: dict[str, int] = {}
    cursor = {g: 0 for g in pool}
    for g, n in want:
        rows = pool[g]
        while cursor[g] < len(rows) and len(picked[g]) < n:
            it = rows[cursor[g]]
            cursor[g] += 1
            src = str(it.get("source") or "")
            if per_src.get(src, 0) >= src_cap:
                deferred.append(it)
                continue
            picked[g].append(it)
            per_src[src] = per_src.get(src, 0) + 1
            used += 1
    # 某档不够：缺口依次用 S → A → B → C 的余量补
    order = ("S", "A", "B", "C")
    for g in order:
        if used >= total:
            break
        rows = pool[g]
        while cursor[g] < len(rows) and used < total:
            it = rows[cursor[g]]
            cursor[g] += 1
            src = str(it.get("source") or "")
            if per_src.get(src, 0) >= src_cap:
                deferred.append(it)
                continue
            picked[g].append(it)
            per_src[src] = per_src.get(src, 0) + 1
            used += 1
    # 还是不够（说明全库就这几个源）：把让位的条目放回来
    for it in deferred:
        if used >= total:
            break
        g = str(it.get("grade") or "").upper()[:1]
        picked[g if g in picked else "A"].append(it)
        used += 1
    out: list[dict] = []
    for g in order:
        rows = sorted(picked[g], key=lambda x: str(x.get("ts") or ""), reverse=True)
        out.extend(rows)
    return out


def mix_stats(items: list[dict]) -> dict:
    """当前资讯流里各等级的条数与占比（前端/日志用）。"""
    n = len(items) or 1
    cnt: dict[str, int] = {"S": 0, "A": 0, "B": 0, "C": 0}
    for it in items:
        g = str(it.get("grade") or "").upper()[:1]
        cnt[g if g in cnt else "A"] += 1
    return {k: {"n": v, "pct": round(v * 100.0 / n, 1)} for k, v in cnt.items()}
