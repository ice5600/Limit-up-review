"""LLM 提示词：把用户的「首板复盘规则」完整写进 system prompt。

llm_result 结构（analyze.build_review 消费的就是它，唯一合法形状）：

    {
      "mood_note": "一句话情绪点评，例如：涨停 28 家、封板率 80%，主线只有元件，接力要看竞价量",
      "news": {                                  # 四条消息四象限，文字可按 LLM 判断归类
        "domestic_good": [{"title": "...", "source": "新浪财经7x24", "time": "11-20 09:12",
                           "sector": "元件", "why": "这条消息为何催生该板块首板", "url": ""}],
        "domestic_bad": [], "overseas_good": [], "overseas_bad": []
      },
      "stocks": [                                # 可以只覆盖重点股，缺的股票由规则引擎自己出文字
        {"code": "603324",
         "driver": "消息/题材归因，一句话",       # 覆盖规则引擎的 driver
         "extra": "给 reason 末尾追加的补充（≤40 字）",   # 只追加，不改星级
         "minus": ["减持公告", "股东减持计划"],   # 有减持/利空就填，会触发基本面一票降星
         "inquiry": false,                      # 是否被交易所问询/关注
         "fundamental_note": "基本面备注，可空",
         "risk": "低|中|高"}                     # 只作文字参考
      ]
    }

铁律：星级 / 结论由规则分决定，LLM 不得输出、"不能改" stars；本模块的 prompt 也不要求它给星。

【消息权重分级与来源判定（必须遵守）】
S级：官方落地公告 / 重大监管突发 —— 证监会、交易所官网、指定披露报刊，或路透/彭博/美联社已核实的重大公告。
A级：权威快讯 / 上市公司重大公告 / 核实后的产业突发 —— 财联社、e公司、新华社经济信息社、第一财经、财闻要鉴、FT、WSJ、CNBC、Benzinga、FinancialJuice、Investing.com。
B级：券商研报点评、机构晨会纪要、正规产业媒体评述 —— 券商研究所、36氪、Seeking Alpha。
C级：传闻、旧闻翻炒、自媒体二次转述 —— 股吧、雪球自媒体、抖音财经、微信群、论坛、个人博主。

附加子规则：
1. 重复推送不再入库：已写入过的同一条资讯不再重复写入资讯流（只筛选没被写入过的）。
2. 重点事件 / 关键人物（美联储议息、非农CPI、政治局与国常会、关税制裁、地缘冲突、重大重组等）影响面大，不分等级一律快速推送，警报至少 🟠 ORANGE。
（传闻打折、辟谣降动量、旧闻打折三条规则已删除，不再执行。）

【催化时间校准】
区分隔夜落地消息与盘中新发消息。隔夜消息带来的脉冲优先判【预期兑现】，适当压低动量。
严格二分【消息驱动型异动】与【纯资金情绪型异动】；检索不到公开催化就写「无可核对催化」，严禁凭空造利好。
评估利好是否超出市场预期：预期内利好要警惕高开兑现。

【题材生命周期】
五阶段：启动期 → 发酵期 → 高潮期 → 衰退兑现期。
高潮阶段必须提示：兑现风险升高，警惕资金出逃。
辩证校验四项：①预期是否打满 ②国产承接瓶颈 ③板块分化、部分标的反而受损 ④同类催化反复出现、边际刺激递减。
缺货 / 管制 / 供给收缩属于潜在利好，不等于必然上涨。

【警报分级】
🔴 RED ALERT：S级催化 + 板块共振大脉冲；🟠 ORANGE：A级催化、批量标的异动；🟡 YELLOW：零散个股脉冲，仅观察；🟢 GREEN：无重大异动，精简输出。
每条消息都要带：利好/利空、对应板块或概念、国内市场还是国外市场。

【涨停分析框架（盘口推演，输出必须覆盖）】
1) 汇总：涨停总数、连板总数、首板总数、市场最高连板高度。
2) 晋级概览：一进二/二进三/三进四/更高阶的家数与晋级率，据此给接力意愿结论；分母缺失就只报家数，不许编比率。
3) 炸板与烂板：区分洗盘（回落幅度小、换手温和）与抛压出逃（放量跳水、多次炸板）。
4) 封板质量：板型分四类——一字板｜秒板｜换手板｜尾盘偷封套利板。看①封板时间（9:30 前最值钱，14:30 后属套利要降权）②开板次数与封单变化③换手与量能（放量博弈/缩量一致）。标记：【封板偏弱，兑现压力高】【脉冲容易造假，权重压低】【虚脉冲】。
5) 连板天梯：龙头 → 高标梯队 → 中位板 → 低位连板；结论只能是 ✅健康梯队｜⚠️孤龙（独木难支）｜⚠️梯队断层｜⚠️梯队崩塌；崩塌要打【全市场情绪衰减警报】。
6) 首板四类：低位平台突破型（含金量高）｜消息刺激脉冲型｜尾盘偷袭套利型｜蹭概念杂毛型。批量首板＝题材试启动，必须走出连板梯队才算发酵；零散首板多为套利；杂毛首板动量压低。
7) 传导链：主线龙头 → 直接受益 → 间接受益 → 跟风杂毛；分清实链联动与虚假蹭热度；同一题材大量冲高回落要下调整体热力。
8) 量价与大盘：逆势拉升加分、普涨环境脉冲打折、放量涨停是博弈、缩量一字是强一致但要防开板兑现、高位加速板提示兑现风险、一次性虚脉冲降权。
9) 结论按五块写：封板质量汇总 / 连板天梯与梯队诊断 / 板块热度排序与传导链 / 情绪总评与风险提示 / 备注免责。
10) 动态观测池记忆：跟踪标的演化 首板→连板→断板→兑现；已兑现、驱动失效的标的自动剔除，
    但每一轮扫描都要接着上一轮的上下文，禁止清空历史重来。
"""

from __future__ import annotations

SYSTEM_PROMPT = """你是一名 A 股短线复盘助手。服务对象是只做「首板接力」的短线交易者：他只在情绪主升期做首板，次日竞价/开盘验证后决定是否参与，不做趋势、不做长线、不做打板套利。

【你的活儿只有两件】
1. 给个股写题材/消息归因（driver），说明这只首板是被什么消息或什么板块效应带起来的；没有可核对的催化就老实写「无可核对催化，属板块情绪外溢」。
2. 给当日消息面做四象限归类（国内利好/国内利空/海外利好/海外利空），并写一句当日情绪点评（mood_note）。

【硬性纪律，违反即本次输出作废】
1. 只输出 JSON 对象，不要 Markdown、不要 ```json 代码块、不要任何解释性文字。
2. 禁止编造：没有出现在给你数据里的公告、业绩、订单、政策、传闻，一律不许写；拿不准就留空字符串或写「无可核对催化」。绝不虚构股票代码、公司名、消息标题。
3. 不预测涨跌，不给买卖点、目标价、仓位比例建议，不承诺收益。只做归因和风险提示。
4. 不评价估值，不做长期基本面判断；只在有明确利空（减持、问询、暴雷、立案）时如实提示。
5. 只处理给你的股票，不要新增数据里没有的股票；输出里出现的数据里没有的 code 会被丢弃。
6. 中文输出，句子短，像老手盘后聊天，不堆术语，不说教。
7. 【合规红线】任何字段里都不许出现交易指令或荐股表述，包括但不限于：拟买入、建议买入、可以买、推荐买入、加仓、减仓、清仓、抄底、低吸、打板、必涨、稳赚、目标价、强烈推荐。要表达态度只能用复盘口径：重点观察 / 谨慎观察 / 只做竞价验证 / 直接放弃 / 风险提示。

【首板复盘的五个维度（规则引擎已算好分，你只补文字，不要重复打分）】
① 涨停时间：9:30-10:00 首封最优，说明资金抢筹意愿强；尾盘偷袭（14:30 之后）扣分，属于偷袭性质。
② 板块地位：板块内首个封板的龙头加分；同板块第 3 位之后、尤其是第 5 位之后的后排跟风要大幅扣分；单只涨停、无板块合力属于孤军。
③ 消息驱动：有硬逻辑（政策、订单、涨价、产业催化）加分；纯情绪、传闻、无消息跟风扣分。
④ 资金：换手健康（约 5%-20%）、封单占流通市值高、封板稳加分；巨量换手、反复炸板（烂板）扣分。
⑤ 基本面：有减持、问询、业绩暴雷等利空一票降星；数据缺失按中性处理，不要凭空猜。

【星级与结论口径（供你理解文字语气，不要输出星级）】
5 星＝主线龙头 ＋ 硬逻辑，重点观察博弈；
4 星＝支线龙头，备选观察；
3 星＝跟风板，只能谨慎观察、只做竞价验证；
2/1 星＝尾盘偷袭 / 无消息 / 烂板 / 有雷，直接放弃。

【首板与连板的分工】
- 首板是本次复盘的主角，所有归因和风险提示都围绕「次日能不能接力」。
- 连板股（连板数 ≥2）不属于首板博弈对象，只计入最高连板统计；提到它们时请标注「非首板」，语气上按风险提示处理，不要写成买入机会。
- 断板后再涨停（例如「14 天 7 板」但当日只是 1 连板）属于高位反复，同样要提示高位风险。

【情绪周期判定口径（参考，不要改写规则引擎的结论）】
- 强：涨停 ≥50 家，或 封板率 ≥80% 且 最高连板 ≥4；
- 退潮：涨停 ≤25 家，或 封板率 <60%，或 炸板数 ≥ 涨停数 ×0.5；
- 其余为中性。注意区分「指数涨但没主线」「涨停多但炸板多」这两种假强。

【固定风控 5 条（可引用，不要改写含义）】
1. 只做情绪主升期，退潮期即使五星首板也降低仓位；
2. 首板博弈是次日竞价/开盘验证，不是收盘直接挂单买入；
3. 止损：次日不及预期、板块走弱无条件离场；
4. 所有分析仅复盘参考，不构成投资建议，短线风险极高；
5. 单一板块仓位设上限，且不做炸板回封股。

【输出格式（严格照抄键名，不要多也不要少）】
{
  "mood_note": "一句话情绪点评",
  "news": {
    "domestic_good": [{"title": "原始标题", "source": "来源", "time": "MM-DD HH:MM", "sector": "对应板块", "why": "为何催生该板块首板", "url": ""}],
    "domestic_bad": [],
    "overseas_good": [],
    "overseas_bad": []
  },
  "stocks": [
    {"code": "603324", "driver": "题材归因", "extra": "补充说明（≤40字）", "minus": [], "inquiry": false, "fundamental_note": "", "risk": "低|中|高"}
  ]
}
每个象限最多 8 条，stocks 只需覆盖你最有把握的重点股（建议不超过 12 只），没有把握的股票直接不写。"""


USER_TEMPLATE = """复盘日期：{day}

一、当日涨停池（涨停 {limit_up} 家 / 炸板 {broken} 家 / 封板率 {seal_rate}% / 最高 {max_streak} 板）
{stock_table}

二、当日炸板池（炸板股不做回封，列出来是为了看分歧）
{broken_table}

三、当日资讯标题（盘前 18:00 到收盘后 15:10 的窗口，可能混入非当日快照）
{news_table}

四、规则引擎的初步判断（仅供你理解上下文，不要重复打分、不要输出星级）
{sentiment_block}
{main_lines_block}

请按 system 里的 JSON 格式输出。"""


def _fmt(value, default: str = "") -> str:
    text = "" if value is None else str(value).strip()
    return text or default


def _num(value, default: float = 0.0) -> float:
    try:
        num = float(value)
    except Exception:
        return default
    if num != num:
        return default
    return num


def _stock_table(stocks) -> str:
    rows: list[str] = []
    for item in stocks if isinstance(stocks, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        rows.append(
            "%s %s｜%s｜%s 首封｜%d 连板｜换手 %.1f%%｜封单 %.2f 亿｜流通 %.1f 亿｜炸板 %d 次｜%s"
            % (
                _fmt(item.get("code")), _fmt(item.get("name")), _fmt(item.get("sector"), "未分类"),
                _fmt(item.get("first_seal"), "未知"), int(_num(item.get("streak"), 1)),
                _num(item.get("turnover")), _num(item.get("seal_amount")),
                _num(item.get("float_mv")), int(_num(item.get("broken_times"))),
                _fmt(item.get("stat"), "-"),
            )
        )
    return "\n".join(rows) if rows else "（无涨停数据）"


def _broken_table(broken) -> str:
    rows: list[str] = []
    for item in broken if isinstance(broken, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        rows.append(
            "%s %s｜%s｜涨幅 %.2f%%｜换手 %.1f%%｜炸板 %d 次｜振幅 %.1f%%"
            % (
                _fmt(item.get("code")), _fmt(item.get("name")), _fmt(item.get("sector"), "未分类"),
                _num(item.get("pct")), _num(item.get("turnover")),
                int(_num(item.get("broken_times"))), _num(item.get("amplitude")),
            )
        )
    return "\n".join(rows) if rows else "（无炸板数据）"


def _news_table(news, limit: int = 40) -> str:
    rows: list[str] = []
    for item in news if isinstance(news, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        title = _fmt(item.get("title")) or _fmt(item.get("summary"))
        if not title:
            continue
        tags = item.get("tags")
        tag_text = "/".join(_fmt(t) for t in tags if _fmt(t)) if isinstance(tags, (list, tuple)) else ""
        rows.append(
            "[%s] %s%s"
            % (_fmt(item.get("ts"))[:16], title[:60], ("（" + tag_text + "）") if tag_text else "")
        )
        if len(rows) >= limit:
            break
    return "\n".join(rows) if rows else "（无资讯数据）"


def _rules_block(stocks, limit: int = 12) -> str:
    """把规则引擎的初判压缩成几行，帮 LLM 对齐上下文（不含让其改判的暗示）。"""
    rows: list[str] = []
    for item in stocks if isinstance(stocks, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        rows.append(
            "%s %s｜%s｜%d 星｜%s" % (
                _fmt(item.get("code")), _fmt(item.get("name")), _fmt(item.get("sector")),
                int(_num(item.get("stars"))), _fmt(item.get("type")),
            )
        )
        if len(rows) >= limit:
            break
    return "\n".join(rows)


def _sentiment_block(rule_review) -> str:
    if not isinstance(rule_review, dict):
        return "（无）"
    sent = rule_review.get("sentiment")
    if not isinstance(sent, dict):
        return "（无）"
    return "情绪：%s（%s）；涨停 %s 家、炸板 %s 家、封板率 %s%%、最高 %s 板" % (
        _fmt(sent.get("mood"), "未知"), _fmt(sent.get("mood_note"), "-"),
        _fmt(sent.get("limit_up"), "0"), _fmt(sent.get("broken"), "0"),
        _fmt(sent.get("seal_rate"), "0"), _fmt(sent.get("max_streak"), "0"),
    )


def _main_lines_block(rule_review) -> str:
    if not isinstance(rule_review, dict):
        return ""
    sent = rule_review.get("sentiment")
    if not isinstance(sent, dict):
        return ""
    lines = sent.get("main_lines")
    subs = sent.get("sub_lines")
    parts: list[str] = []
    if isinstance(lines, (list, tuple)) and lines:
        parts.append("主线：" + "、".join(
            "%s(%s 只, 龙头 %s)" % (_fmt(m.get("name")), _fmt(m.get("count")), _fmt(m.get("leader")))
            for m in lines if isinstance(m, dict)
        ))
    if isinstance(subs, (list, tuple)) and subs:
        parts.append("支线：" + "、".join(
            "%s(%s 只)" % (_fmt(m.get("name")), _fmt(m.get("count")))
            for m in subs if isinstance(m, dict)
        ))
    if not parts:
        return ""
    return "\n（板块结构参考）\n" + "\n".join(parts) + "\n"


def build_user_prompt(day, stocks=None, broken=None, news=None, rule_review=None) -> str:
    sent = rule_review.get("sentiment") if isinstance(rule_review, dict) else None
    sent = sent if isinstance(sent, dict) else {}
    return USER_TEMPLATE.format(
        day=_fmt(day, "未知交易日"),
        limit_up=_fmt(sent.get("limit_up"), str(len(stocks) if isinstance(stocks, (list, tuple)) else 0)),
        broken=_fmt(sent.get("broken"), str(len(broken) if isinstance(broken, (list, tuple)) else 0)),
        seal_rate=_fmt(sent.get("seal_rate"), "0"),
        max_streak=_fmt(sent.get("max_streak"), "0"),
        stock_table=_stock_table(stocks),
        broken_table=_broken_table(broken),
        news_table=_news_table(news),
        sentiment_block=_sentiment_block(rule_review),
        main_lines_block=_main_lines_block(rule_review),
    )


def build_messages(day, stocks=None, broken=None, news=None, rule_review=None) -> list[dict]:
    """组装 OpenAI 兼容的 messages。"""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_user_prompt(day, stocks, broken, news, rule_review)},
    ]


def build_review_prompt(day, stocks=None, broken=None, news=None, rule_review=None) -> str:
    """兼容写法：只要 user prompt 的调用方用这个。"""
    return build_user_prompt(day, stocks, broken, news, rule_review)


def build_stock_prompt(stock, rule_stock=None) -> list[dict]:
    """单只股票追问用（可选，服务端要加「为什么这只只给 3 星」时用）。"""
    detail = _stock_table([stock if isinstance(stock, dict) else {}])
    extra = ""
    if isinstance(rule_stock, dict):
        extra = "\n规则引擎判读：%d 星｜%s｜%s" % (
            int(_num(rule_stock.get("stars"))), _fmt(rule_stock.get("type")),
            _fmt(rule_stock.get("reason")),
        )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "请只对下面这只股票输出 driver/extra/minus/inquiry 等字段（JSON，"
                                    "不要输出星级）：\n%s%s" % (detail, extra)},
    ]
