"""涨停复盘评分引擎：纯函数式规则引擎（无 IO / 无网络 / 无随机 / 不读 token）。

对外导出（签名固定，见 docs/CONTRACT.md）：
    build_review(date, stocks, broken, news, llm_result=None) -> dict
    score_stock(stock, ctx) -> dict
    RUBRIC -> dict

设计约束：
1. 只依赖标准库；不联网、不读写文件、不读环境变量。
2. 任何输入（None / 空 list / 畸形值 / 非 dict 元素）都不抛异常，返回结构完整的
   dict，字段可为空。
3. 星级与结论一律来自规则分；llm_result 只能覆盖文字（driver / news 四象限 /
   mood_note），以及在 reason 末尾追加「补充：…」。llm 给的 stars 一律忽略。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import store

CST = timezone(timedelta(hours=8))

# ---------------------------------------------------------------- RUBRIC 常量表

RUBRIC: dict = {
    "version": "1.0",
    # 五维权重：板块地位最重（龙头/跟风是首板博弈的核心分歧），时间次之
    "weights": {"time": 0.25, "position": 0.30, "news": 0.20, "money": 0.15, "fundamental": 0.10},
    "dims": {
        "time": {"label": "涨停时间", "hint": "9:30-10:00 首封优先，尾盘偷袭扣分"},
        "position": {"label": "板块地位", "hint": "板块内首封龙头加分，第 5 位之后的后排跟风大幅扣分"},
        "news": {"label": "消息驱动", "hint": "板块热度 + 催化标题命中；无催化只给到 3；缺数据给中性 3"},
        "money": {"label": "资金", "hint": "封单占流通市值比、换手是否健康、炸板次数"},
        "fundamental": {"label": "基本面", "hint": "减持/问询/暴雷一票降星；rule 模式无数据给 4（中性偏好）"},
    },
    # 加权总分 → 星级（总分区间 1.0-5.0）
    "star_thresholds": ((4.40, 5), (3.60, 4), (2.80, 3), (2.00, 2)),
    "stars": {
        5: {"tier": "重点观察博弈", "conclusion": "可观察博弈", "text": "主线龙头 + 硬逻辑，重点观察"},
        4: {"tier": "备选观察", "conclusion": "可观察博弈", "text": "支线龙头，备选观察"},
        3: {"tier": "谨慎观察", "conclusion": "谨慎", "text": "跟风板，只做竞价验证"},
        2: {"tier": "直接放弃", "conclusion": "直接放弃", "text": "尾盘偷袭 / 无消息 / 烂板 / 有雷"},
        1: {"tier": "直接放弃", "conclusion": "直接放弃", "text": "多重扣分项叠加，直接放弃"},
    },
    "types": ("换手板", "烂板", "尾盘板"),
    # 判定按优先级从上到下取第一个命中项
    "type_rules": (
        ("烂板", "broken_times >= 3，或 broken_times >= 2 且 turnover > 25，或 last_seal >= 14:30 且 broken_times >= 2（尾盘才回封）"),
        ("尾盘板", "first_seal >= 14:30（尾盘才封的偷袭板）"),
        ("换手板", "以上都不命中"),
    ),
    # 一票降星：命中即把星级压到对应上限
    "caps": {
        "fundamental_le2": 2,
        "fundamental_le1": 1,
        "broken_board": 2,
        "late_seal": 2,
        "no_news": 2,
        "follower_no_catalyst": 3,   # 板块地位<=第3位且无催化：跟风后排最高 3 星
    },
    # 结论门槛：可观察博弈要求 stars>=4 且板块地位>=4（后排跟风不给可观察）
    "conclusion_position_min": 4,
    # 连板股不压星级，只在 tier/conclusion 上作降级标注
    "non_first_board_min_stars": 3,
    "sentiment": {
        "strong": "涨停>=50，或 (涨停>=40 且 封板率>=80% 且 最高连板>=4)",
        "ebb": "涨停<=25，或 封板率<60%，或 炸板数>=涨停数*0.5",
        "neutral": "其余情况（按 强 → 退潮 → 中性 的顺序判定）",
        "strong_limit_up": 50,
        "strong_combo_min_limit_up": 40,
        "strong_combo_seal_rate": 80.0,
        "strong_combo_max_streak": 4,
        "ebb_limit_up": 25,
        "ebb_seal_rate": 60.0,
        "ebb_broken_ratio": 0.5,
        "main_line_min": 3,      # 成分>=3 的板块算主线
        "main_line_top": 3,      # 主线最多取 3 条
        "sub_line_size": 2,      # 成分==2 算支线
        "sub_line_top": 2,       # 支线最多取 2 条
    },
    "risk_rules": (
        "只做情绪主升期，退潮期即使五星首板也降低仓位",
        "首板博弈是次日竞价/开盘验证，不是收盘直接挂单买入",
        "止损：次日不及预期、板块走弱无条件离场",
        "提示：所有分析仅复盘参考，不构成投资建议，短线风险极高",
        "补充：单一板块仓位设上限，且不做炸板回封股",
    ),
    "disclaimer": "所有分析仅复盘参考，不构成投资建议，短线风险极高",
}

NEUTRAL_DIM = 3
UNKNOWN_SECTOR = "未分类"
_EMPTY_NO_SECTOR = ("", "-", "None")


# ---------------------------------------------------------------- 基础安全取值

def _s(value, default: str = "") -> str:
    """安全转字符串：None/异常一律回落 default，去掉首尾空白。"""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return str(value)
    try:
        return str(value).strip()
    except Exception:
        return default


def _f(value, default: float = 0.0) -> float:
    """安全转 float：支持 "1,234"、"12.3%"、NaN/Inf 一律回落 default。"""
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        num = float(value)
    else:
        text = _s(value).replace(",", "").replace("%", "").replace("亿", "").strip()
        if not text:
            return default
        try:
            num = float(text)
        except Exception:
            return default
    if num != num or num in (float("inf"), float("-inf")):
        return default
    return num


def _i(value, default: int = 0, lo: int | None = None, hi: int | None = None) -> int:
    num = _f(value, float(default))
    out = int(num)
    if lo is not None and out < lo:
        out = lo
    if hi is not None and out > hi:
        out = hi
    return out


def _secs(value) -> int | None:
    """把 "09:25:01" / "09:25" / 92501 / "92501" 统一成当日秒数；无法识别返回 None。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = int(value)
        if 0 <= num <= 235959:
            hh, mm, ss = num // 10000, (num // 100) % 100, num % 100
            if hh < 24 and mm < 60 and ss < 60:
                return hh * 3600 + mm * 60 + ss
        return None
    text = _s(value)
    if not text:
        return None
    if ":" in text:
        parts = text.split(":")
        if len(parts) < 2:
            return None
        try:
            hh = int(float(parts[0]))
            mm = int(float(parts[1]))
            ss = int(float(parts[2])) if len(parts) > 2 else 0
        except Exception:
            return None
    else:
        digits = "".join(ch for ch in text if ch.isdigit())
        if not digits:
            return None
        return _secs(int(digits)) if digits.isdigit() else None
    if 0 <= hh < 24 and 0 <= mm < 60 and 0 <= ss < 60:
        return hh * 3600 + mm * 60 + ss
    return None


def _hhmm(value) -> str:
    """统一输出 "09:25"；无法识别返回 ""。"""
    sec = value if isinstance(value, int) and not isinstance(value, bool) else _secs(value)
    if sec is None:
        return ""
    return "%02d:%02d" % (sec // 3600, (sec % 3600) // 60)


def _round_half_up(num: float) -> int:
    return int(num + 0.5) if num >= 0 else -int(-num + 0.5)


def _clamp_dim(num: float) -> int:
    val = _round_half_up(num)
    return 1 if val < 1 else (5 if val > 5 else val)


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


# ---------------------------------------------------------------- 涨停类型判定

def classify_type(stock: dict) -> str:
    """涨停类型判定，按优先级取第一个命中的（见 RUBRIC["type_rules"]）：

    ① broken_times >= 3，或 broken >= 2 且 turnover > 25 → 烂板
    ② first_seal >= 14:30 → 尾盘板（尾盘才封，偷袭板）
    ③ last_seal >= 14:30 且 broken >= 2 → 烂板（尾盘才回封，仍是烂板）
    ④ 其余 → 换手板

    先判炸板再看时间：早盘封板但炸了 4 次、尾盘才回封的票，是烂板不是尾盘板。
    """
    data = stock if isinstance(stock, dict) else {}
    first = _secs(data.get("first_seal"))
    last = _secs(data.get("last_seal"))
    broken = _i(data.get("broken_times"), 0, lo=0)
    turnover = _f(data.get("turnover"))
    late = 14 * 3600 + 30 * 60

    if broken >= 3 or (broken >= 2 and turnover > 25):
        return "烂板"
    if first is not None and first >= late:
        return "尾盘板"
    if last is not None and last >= late and broken >= 2:
        return "烂板"  # 尾盘才回封：本质仍是反复炸板的烂板
    return "换手板"


# ---------------------------------------------------------------- 五维打分

def _score_time(stock: dict, ctx: dict) -> tuple[int, str]:
    sec = _secs(stock.get("first_seal"))
    if sec is None:
        return NEUTRAL_DIM, "首封时间缺失(中性)"
    clock = _hhmm(sec)
    if sec <= 9 * 3600 + 35 * 60:
        return 5, f"{clock} 首封（竞价秒板）"
    if sec <= 10 * 3600:
        return 4, f"{clock} 首封（半小时内）"
    if sec <= 11 * 3600 + 30 * 60:
        return 3, f"{clock} 首封（上午）"
    if sec <= 14 * 3600 + 30 * 60:
        return 2, f"{clock} 首封（午后）"
    return 1, f"{clock} 首封（尾盘偷袭）"


def _score_position(stock: dict, ctx: dict) -> tuple[int, str]:
    raw_rank = ctx.get("sector_rank")
    raw_size = ctx.get("sector_size")
    if raw_rank is None or raw_size is None:
        return NEUTRAL_DIM, "板块地位缺数据(中性)"
    size = _i(raw_size, 0, lo=0)
    rank = _i(raw_rank, 0, lo=0)
    sector = _s(stock.get("sector"), UNKNOWN_SECTOR) or UNKNOWN_SECTOR
    if size <= 0 or rank <= 0:
        return NEUTRAL_DIM, "板块地位缺数据(中性)"
    if size <= 1:
        return 2, f"{sector} 仅1只，无板块合力"
    if size == 2:
        if rank == 1:
            return 4, f"{sector} 2只中最先封板"
        return 3, f"{sector} 2只中跟随"
    if rank == 1:
        return 5, f"{sector} {size}只居首龙头"
    if rank == 2:
        return 4, f"{sector} {size}只第2位次龙头"
    if rank <= 4:
        return 3, f"{sector} {size}只第{rank}位中军"
    return 2, f"{sector} {size}只第{rank}位后排跟风"


def _score_news(stock: dict, ctx: dict) -> tuple[int, str]:
    if ctx.get("news_available") is False:
        return NEUTRAL_DIM, "消息面缺数据(中性)"
    heat = _i(ctx.get("sector_size"), 0, lo=0)
    hits = ctx.get("news_hits")
    count = len(hits) if isinstance(hits, (list, tuple)) else 0
    if count >= 2:
        if heat >= 3:
            return 5, f"{count}条催化命中、板块{heat}只"
        return 4, f"{count}条催化命中但板块联动弱"
    if count == 1:
        if heat >= 3:
            return 4, "1条催化命中、板块有联动"
        return 3, "1条催化命中但板块零星"
    if heat >= 4:
        return 3, "板块有热度、无催化标题"
    if heat >= 2:
        return 2, "仅板块联动、无催化"
    return 1, "无板块效应、无催化"


def _score_money(stock: dict, ctx: dict) -> tuple[int, str]:
    turnover = _f(stock.get("turnover"))
    seal = _f(stock.get("seal_amount"))
    float_mv = _f(stock.get("float_mv"))
    broken = _i(stock.get("broken_times"), 0, lo=0)
    amount = _f(stock.get("amount"))

    points = 3.0
    ratio = 0.0
    if seal > 0 and float_mv > 0:
        ratio = seal / float_mv * 100.0
        if ratio >= 3:
            points += 1.5
        elif ratio >= 1.5:
            points += 0.8
        elif ratio >= 0.6:
            points += 0.3
        elif ratio < 0.2:
            points -= 0.4
    if turnover > 0:
        if 5 <= turnover <= 20:
            points += 0.8
        elif 3 <= turnover < 5:
            points += 0.4
        elif 20 < turnover <= 25:
            points += 0.0
        elif turnover > 25:
            points -= 0.8
        else:
            points += 0.0
    if broken == 0:
        points += 0.7
    elif broken == 1:
        points += 0.2
    elif broken == 2:
        points -= 0.5
    else:
        points -= 1.2
    if 0 < amount < 1.5:
        points -= 0.4
    elif 1.5 <= amount < 3:
        points -= 0.2

    note = "换手%s%%、封单%s%%、炸板%d次" % (_fmt_num(turnover, 1), _fmt_num(ratio, 2), broken)
    return _clamp_dim(points), note


def _fmt_num(num: float, digits: int) -> str:
    try:
        text = ("%." + str(digits) + "f") % num
    except Exception:
        return "0"
    return text.rstrip("0").rstrip(".") if "." in text else text


_FATAL_WORDS = ("暴雷", "立案", "退市", "造假", "商誉", "亏损预告", "重大违规")


def _score_fundamental(stock: dict, ctx: dict) -> tuple[int, str]:
    llm = ctx.get("llm") if isinstance(ctx.get("llm"), dict) else {}
    minus_raw = llm.get("minus")
    minus: list[str] = []
    if isinstance(minus_raw, str):
        minus = [_s(minus_raw)] if _s(minus_raw) else []
    elif isinstance(minus_raw, (list, tuple)):
        minus = [t for t in (_s(x) for x in minus_raw) if t]
    inquiry = bool(llm.get("inquiry"))
    note_text = _s(llm.get("fundamental_note"))
    blob = " ".join(minus + [note_text])

    for word in _FATAL_WORDS:
        if word in blob:
            return 1, f"LLM 提示重大风险（{word}），一票降星"
    if minus or inquiry:
        tag = minus[0][:12] if minus else "交易所问询"
        return 2, f"LLM 提示{tag}，一票降星"
    return 4, "无减持/问询数据(available=False)中性4"


def _type_note(stock: dict, board_type: str) -> str:
    """把涨停类型的判定依据写进 reason，避免前端只看到一个类型标签。"""
    if board_type == "换手板":
        return ""
    data = stock if isinstance(stock, dict) else {}
    broken = _i(data.get("broken_times"), 0, lo=0)
    last_sec = _secs(data.get("last_seal"))
    late = 14 * 3600 + 30 * 60
    if board_type == "尾盘板":
        first = _hhmm(data.get("first_seal"))
        return f"{first} 才首封" if first else "尾盘才首封"
    if last_sec is not None and last_sec >= late and broken == 2:
        return f"{_hhmm(last_sec)} 尾盘回封"
    if broken >= 3:
        return "炸板次数过多"
    return "换手过大"


# ---------------------------------------------------------------- 星级 / 结论

def _stars_from_total(total: float) -> int:
    for threshold, star in RUBRIC["star_thresholds"]:
        if total >= threshold:
            return star
    return 1


def _apply_caps(stars: int, dims: dict, board_type: str) -> tuple[int, list[str]]:
    caps = RUBRIC["caps"]
    notes: list[str] = []
    limits: list[tuple[int, str]] = []
    fundamental = dims.get("fundamental", NEUTRAL_DIM)
    if fundamental <= 2:
        limits.append((caps["fundamental_le2"], "基本面扣分降档"))
    if fundamental <= 1:
        limits.append((caps["fundamental_le1"], "基本面重大风险降档"))
    if board_type == "烂板":
        limits.append((caps["broken_board"], "烂板降档"))
    if board_type == "尾盘板":
        limits.append((caps["late_seal"], "尾盘板降档"))
    if dims.get("news", NEUTRAL_DIM) <= 1:
        limits.append((caps["no_news"], "无消息驱动降档"))
    if dims.get("position", NEUTRAL_DIM) <= 3 and dims.get("news", NEUTRAL_DIM) <= 2:
        limits.append((caps["follower_no_catalyst"], "跟风且无催化降档"))
    for limit, label in limits:
        if stars > limit:
            notes.append(label)
            stars = limit
    return stars, notes


def _judge_tier(stars: int) -> tuple[str, str]:
    """星级 → (tier, conclusion)，一律取 RUBRIC["stars"]，保证表格口径唯一。

    「连板股不是首板博弈对象」这件事改由 score_stock 降一星 + reason 标注实现，
    不再另设档位覆盖，否则同一颗星会出现两种结论、前端无法排序。
    """
    info = RUBRIC["stars"].get(stars) or RUBRIC["stars"][1]
    return info["tier"], info["conclusion"]


# ---------------------------------------------------------------- 个股评分

def score_stock(stock: dict, ctx: dict | None = None) -> dict:
    """单只涨停股打分。契约字段全量返回，输入畸形也不抛异常。"""
    data = stock if isinstance(stock, dict) else {}
    context = ctx if isinstance(ctx, dict) else {}
    llm = context.get("llm") if isinstance(context.get("llm"), dict) else {}

    sector = _s(data.get("sector"), UNKNOWN_SECTOR) or UNKNOWN_SECTOR
    streak = _i(data.get("streak"), 1, lo=1)
    board_type = classify_type(data)

    dims: dict[str, int] = {}
    notes: dict[str, str] = {}
    for key, scorer in (
        ("time", _score_time),
        ("position", _score_position),
        ("news", _score_news),
        ("money", _score_money),
        ("fundamental", _score_fundamental),
    ):
        try:
            score, note = scorer(data, context)
        except Exception:
            score, note = NEUTRAL_DIM, "评分异常，按中性处理"
        dims[key] = _clamp_dim(score)
        notes[key] = note

    weights = RUBRIC["weights"]
    total = sum(weights[key] * dims[key] for key in weights)
    raw_stars = _stars_from_total(total)
    stars, cap_notes = _apply_caps(raw_stars, dims, board_type)

    downgrade_notes = list(cap_notes)
    days, boards = _stat_parts(data.get("stat"))
    is_first_board = streak < 2
    high_note = ""
    if not is_first_board:
        high_note = f"非首板 {streak} 连板，仅供观察最高板，不参与首板排序"
    elif boards >= 3 and days >= 5:
        high_note = f"{_s(data.get('stat'))} 高位反复，只提醒不加分"

    if not is_first_board:
        # 星级保留（用于横向比较龙头强弱），只在结论上降级，避免跟风板压过连板龙头
        downgrade_notes.append("非首板只降结论不压星")

    tier, conclusion = _judge_tier(stars)
    if conclusion == "可观察博弈" and dims.get("position", NEUTRAL_DIM) < RUBRIC["conclusion_position_min"]:
        conclusion = "谨慎"
        downgrade_notes.append("板块地位不足%d，结论降为谨慎" % RUBRIC["conclusion_position_min"])
    if not is_first_board:
        if stars >= RUBRIC["non_first_board_min_stars"]:
            tier, conclusion = "谨慎观察", "谨慎"
        else:
            tier, conclusion = "直接放弃", "直接放弃"
    total_text = _fmt_num(total, 2)
    if stars == raw_stars:
        verdict = "加权 %s → %d 星" % (total_text, stars)
    else:
        verdict = "%s，加权 %s → %d 星降为 %d 星" % (
            "、".join(downgrade_notes) or "降档", total_text, raw_stars, stars,
        )

    parts = [notes["time"], notes["position"], notes["news"], notes["money"], notes["fundamental"]]
    type_note = _type_note(data, board_type)
    if type_note:
        parts.append(type_note)
    parts.append(verdict)
    if high_note:
        parts.append(high_note)
    reason = "；".join(parts)
    llm_extra = _s(llm.get("extra")) or _s(llm.get("note"))
    if llm_extra:
        reason += "；补充：" + llm_extra[:60]

    driver = _s(llm.get("driver")) or _rule_driver(data, sector, context)

    return {
        "code": _s(data.get("code")),
        "name": _s(data.get("name")),
        "sector": sector,
        "stars": stars,
        "tier": tier,
        "type": board_type,
        "first_seal": _hhmm(data.get("first_seal")),
        "streak": streak,
        "is_first_board": is_first_board,
        "board": board_of(data.get("code")),
        "amount": round(_f(data.get("amount")), 2),
        "turnover": round(_f(data.get("turnover")), 1),
        "seal_amount": round(_f(data.get("seal_amount")), 2),
        "float_mv": round(_f(data.get("float_mv")), 1),
        "broken_times": _i(data.get("broken_times"), 0, lo=0),
        "driver": driver,
        "dims": dims,
        "reason": reason,
        "conclusion": conclusion,
    }



def _catalysis(news_list: list[dict]) -> dict:
    """催化时间校准：隔夜落地 vs 盘中新发；隔夜利好按预期兑现压动量。"""
    overnight, intraday = [], []
    for n in news_list or []:
        hm = str(n.get("ts") or "")[11:16]
        if not hm:
            continue
        (overnight if hm < "09:30" else intraday).append(n)
    grades = {}
    for n in news_list or []:
        g = n.get("grade") or "C"
        grades[g] = grades.get(g, 0) + 1
    expected = [n for n in overnight if n.get("polarity") == "bull"]
    notes = []
    if overnight:
        notes.append("隔夜 %d 条已落地，隔夜利好按【预期兑现】处理，不追高开" % len(overnight))
    if intraday:
        notes.append("盘中新发 %d 条，动能看午后能否延续" % len(intraday))
    if expected:
        notes.append("隔夜利好 %d 条，警惕高开兑现（预期内利好）" % len(expected))
    return {
        "overnight": len(overnight),
        "intraday": len(intraday),
        "expected_hit": len(expected),
        "grades": grades,
        "notes": notes,
    }


def _lifecycle(scored: list[dict], broken_list: list[dict]) -> list[dict]:
    """题材生命周期：启动期 → 发酵期 → 高潮期 → 衰退兑现期。"""
    secs: dict[str, dict] = {}
    for r in scored or []:
        k = r.get("sector") or "—"
        slot = secs.setdefault(k, {"n": 0, "broken": 0, "streak": 0, "first": 0})
        slot["n"] += 1
        slot["streak"] = max(slot["streak"], int(r.get("streak") or 0))
        if int(r.get("streak") or 0) <= 1:
            slot["first"] += 1
    for b in broken_list or []:
        k = b.get("sector") or "—"
        slot = secs.setdefault(k, {"n": 0, "broken": 0, "streak": 0, "first": 0})
        slot["broken"] += 1
    out = []
    for name, v in sorted(secs.items(), key=lambda kv: -kv[1]["n"])[:8]:
        n, br, st = v["n"], v["broken"], v["streak"]
        if n <= 0 and br <= 0:
            continue
        if br >= max(1, n):
            stage, note = "衰退兑现期", "炸板多于封板，兑现压力大"
        elif st >= 3 or (n >= 4 and br >= 2):
            stage, note = "高潮期", "兑现风险升高，警惕资金出逃"
        elif n >= 2 and br == 0:
            stage, note = "发酵期", "梯队成形，看次日晋级"
        else:
            stage, note = "启动期", "首日发酵，等板块共振"
        out.append({"sector": name, "stage": stage, "note": note,
                    "n": n, "broken": br, "streak": st})
    return out


WATCH_POOL_KEY = "zt_watch_pool"


def _load_watch_pool() -> dict:
    """读取上一轮的观测池记忆（不清空历史上下文）。"""
    try:
        import json as _json
        raw = store.get_meta(WATCH_POOL_KEY, "")
        if not raw:
            return {"updated": "", "items": {}}
        data = _json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
            return {"updated": "", "items": {}}
        return data
    except Exception:
        return {"updated": "", "items": {}}


def _save_watch_pool(pool: dict) -> None:
    try:
        import json as _json
        store.set_meta(WATCH_POOL_KEY, _json.dumps(pool, ensure_ascii=False)[:60000])
    except Exception:
        pass


def _watch_pool(day: str, scored: list[dict], broken_list: list[dict]) -> dict:
    """动态观测池记忆：首板→连板→断板→兑现，跨轮跟踪，不丢历史。

    - 上一轮在池里的票：这一轮还在涨停 → 晋级（首板→连板 / 连板→更高）；
      只出现在炸板池 → 断板；两处都没有 → 断板待观察（连续两轮没影就剔除）。
    - 驱动失效（掉出池且已兑现）的票自动剔除，但保留在 history 里。
    """
    old = _load_watch_pool()
    prev_items = old.get("items") or {}
    prev_day = old.get("updated") or ""
    cur_limit = {str(r.get("code")): r for r in scored if r.get("code")}
    cur_broken = {str(r.get("code")): r for r in broken_list if r.get("code")}

    items: dict[str, dict] = {}
    now_iso = datetime.now(CST).isoformat(timespec="seconds")

    # ① 今天涨停的票：判断是首板起还是从上一轮晋级
    for code, r in cur_limit.items():
        streak = int(r.get("streak") or 1)
        prev = prev_items.get(code)
        if streak <= 1:
            stage = "首板"
        elif streak >= 2 and prev:
            stage = "连板(晋级)"
        elif streak >= 2:
            stage = "连板"
        else:
            stage = "首板"
        first_at = (prev or {}).get("first_seen") or (day if stage == "首板" else "")
        items[code] = {
            "code": code, "name": r.get("name") or "",
            "sector": r.get("sector") or "", "stars": int(r.get("stars") or 0),
            "streak": streak, "stage": stage, "date": day,
            "first_seen": first_at or day, "last_seen": day,
            "history": ((prev or {}).get("history") or []) + [{"d": day, "s": stage, "k": streak}],
        }
        # 断板后重新涨停（上一轮在断板里）也算再起
        if prev and prev.get("stage") == "断板":
            items[code]["stage"] = "断板后回封"
            items[code]["history"][-1]["s"] = "断板后回封"

    # ② 今天炸板的票：上一轮在池 → 断板
    for code, r in cur_broken.items():
        prev = prev_items.get(code)
        base_hist = ((prev or {}).get("history") or [])
        items[code] = {
            "code": code, "name": r.get("name") or "",
            "sector": r.get("sector") or "", "stars": int(r.get("stars") or 0) if r.get("stars") else 0,
            "streak": int(prev.get("streak") or 0) if prev else 0,
            "stage": "断板", "date": day,
            "first_seen": (prev or {}).get("first_seen") or day, "last_seen": day,
            "history": base_hist + [{"d": day, "s": "断板", "k": int(prev.get("streak") or 0) if prev else 0}],
        }

    # ③ 上一轮有、这一轮两处都没有 → 兑现或淘汰
    for code, prev in prev_items.items():
        if code in items:
            continue
        miss = int(prev.get("miss") or 0) + 1
        stage = "兑现" if prev.get("stage") in ("连板", "连板(晋级)", "断板") else "掉队"
        hist = (prev.get("history") or []) + [{"d": day, "s": stage, "k": 0}]
        if miss >= 2:
            continue      # 连续两轮没人影，剔除出池（历史留在下面 evolution）
        items[code] = {
            "code": code, "name": prev.get("name") or "",
            "sector": prev.get("sector") or "", "stars": int(prev.get("stars") or 0),
            "streak": 0, "stage": stage, "date": day, "miss": miss,
            "first_seen": prev.get("first_seen") or "", "last_seen": day,
            "history": hist,
        }

    # 演化摘要：按阶段归堆，便于一眼看清
    evo = {}
    for it in items.values():
        evo.setdefault(it["stage"], []).append(it["name"])
    summary = " · ".join("%s %d" % (k, len(v)) for k, v in evo.items() if v)

    pool = {"updated": day, "prev_day": prev_day, "saved_at": now_iso, "items": items}
    _save_watch_pool(pool)

    # 对外输出（按星级+连板排序，取前 20）
    rows = sorted(items.values(), key=lambda x: (-int(x.get("stars") or 0), -int(x.get("streak") or 0)))[:20]
    return {
        "updated": day, "prev_day": prev_day, "summary": summary,
        "count": len(items), "items": rows,
    }


def _school_checks(news_list: list[dict], lifecycle: list[dict]) -> list[str]:
    """辩证四项校验：缺货/管制不等于必涨，必须逐条核对。"""
    checks = []
    hot = [x for x in lifecycle if x["stage"] == "高潮期"]
    if hot:
        checks.append("%s 已在高潮期：预期大概率打满，缺货/涨价类利好不再等于上涨" %
                      "、".join(x["sector"] for x in hot[:3]))
    graded = [n for n in news_list or [] if n.get("grade") in ("S", "A")]
    if graded:
        checks.append("S/A 级催化 %d 条，先看国产承接瓶颈（能否落到 A 股上市公司业绩）" % len(graded))
    split = [x for x in lifecycle if x["n"] >= 2 and x["broken"] >= 1]
    if split:
        checks.append("%s 板块分化：封板与炸板并存，部分标的反而受损" %
                      "、".join(x["sector"] for x in split[:3]))
    if len(lifecycle) >= 3:
        checks.append("同类催化反复出现时按边际刺激递减处理，不给第二次同等权重")
    return checks[:4]


def _alerts(news_list: list[dict]) -> dict:
    """警报分级：🔴 RED / 🟠 ORANGE / 🟡 YELLOW / 🟢 GREEN。"""
    out = {"red": [], "orange": [], "yellow": [], "green": []}
    for n in news_list or []:
        lvl = n.get("alert") or "green"
        if lvl not in out:
            continue
        if len(out[lvl]) >= 8:
            continue
        out[lvl].append({
            "title": str(n.get("title") or "")[:48],
            "grade": n.get("grade") or "",
            "source": n.get("source") or "",
            "flags": list(n.get("flags") or []),
            "market": n.get("market") or "",
            "boards": list(n.get("boards") or [])[:3],
        })
    return out


def _rule_driver(stock: dict, sector: str, ctx: dict) -> str:
    """rule 模式的题材归因：只用板块名 + 命中的消息标题，绝不编造利好。"""
    hits = ctx.get("news_hits")
    if isinstance(hits, (list, tuple)) and hits:
        first = hits[0]
        title = _s(first.get("title")) if isinstance(first, dict) else _s(first)
        # 溯源标签：这条驱动到底来自哪一级源（L1 财联社 / L2 新浪 / L3 研报）
        src = ""
        tier = ""
        lag = False
        if isinstance(first, dict):
            src = _s(first.get("source"))
            tier = _s(first.get("tier"))
            lag = bool(first.get("lag_risk"))
        tag = ""
        if tier or src:
            tag = "【%s%s】" % (tier or "", ("·" + src) if src else "")
            if lag:
                tag += "【信号滞后风险】"
        if title:
            return f"{sector}｜{tag}{title[:24]}"
    if _i(ctx.get("sector_size"), 0, lo=0) <= 1:
        return f"{sector}（独立个股，无板块联动）"
    return f"{sector} 板块联动（暂无可核对催化消息）"


BOARD_RULES = (
    ("北交所", ("43", "83", "87", "88", "92", "8")),
    ("科创板", ("688", "689")),
    ("创业板", ("30",)),
    ("沪主板", ("60",)),
    ("深主板", ("00",)),
)


def board_of(code) -> str:
    """按代码前缀判定所属板块（北交所 / 科创板 / 创业板 / 沪主板 / 深主板）。"""
    c = _s(code)
    if not c:
        return "未知"
    if c.startswith(("43", "83", "87", "88", "92")):
        return "北交所"
    if c.startswith(("688", "689")):
        return "科创板"
    if c.startswith("30"):
        return "创业板"
    if c.startswith("60"):
        return "沪主板"
    if c.startswith("00"):
        return "深主板"
    if c.startswith("8") and len(c) == 6:
        return "北交所"
    return "其他"


def _stat_parts(stat) -> tuple[int, int]:
    """"6天3板" -> (6, 3)；解析失败返回 (0, 0)。"""
    text = _s(stat)
    if not text or "天" not in text or "板" not in text:
        return 0, 0
    days_text, _, rest = text.partition("天")
    boards_text = rest.replace("板", "")
    try:
        return int(days_text.strip()), int(boards_text.strip())
    except Exception:
        return 0, 0


# ---------------------------------------------------------------- 板块结构

def _sector_stats(stocks: list[dict]) -> tuple[dict[str, list[int]], dict[int, int]]:
    """返回 (板块 -> 成员下标列表(已排序), 下标 -> 板块内地位排名)。"""
    groups: dict[str, list[int]] = {}
    for idx, item in enumerate(stocks):
        sector = _s(item.get("sector"), UNKNOWN_SECTOR) or UNKNOWN_SECTOR
        groups.setdefault(sector, []).append(idx)
    ranks: dict[int, int] = {}
    for indices in groups.values():
        def sort_key(i: int):
            sec = _secs(stocks[i].get("first_seal"))
            return (sec if sec is not None else 10 ** 6, -_i(stocks[i].get("streak"), 1, lo=1), _s(stocks[i].get("name")))

        indices.sort(key=sort_key)
        for rank, idx in enumerate(indices, 1):
            ranks[idx] = rank
    return groups, ranks


def _sector_keywords(sector) -> tuple[str, ...]:
    base = _s(sector)
    for suffix in ("Ⅲ", "Ⅱ", "Ⅰ", "III", "II", "I"):
        if base.endswith(suffix) and len(base) > len(suffix):
            base = base[: -len(suffix)]
            break
    base = base.strip()
    if not base or base == UNKNOWN_SECTOR:
        return ()
    words = [base]
    if len(base) >= 3:
        prefix = base[:2]
        if _has_cjk(prefix):
            words.append(prefix)
    out: list[str] = []
    for word in words:
        if len(word) >= 2 and word not in out:
            out.append(word)
    return tuple(out)


def _news_tags(item: dict) -> str:
    tags = item.get("tags")
    if isinstance(tags, (list, tuple)):
        return " ".join(t for t in (_s(x) for x in tags) if t)
    return _s(tags)


def _news_text(item: dict) -> str:
    """用于板块关键词命中的文本：标题 + collector 打的 tags（板块/概念词表）。"""
    return (_s(item.get("title")) + " " + _news_tags(item)).strip()


def _match_news(sector, news_list: list[dict], limit: int = 3) -> list[dict]:
    """按关键词在标题/tags 里找该板块的催化候选；找不到就返回空，绝不编造。"""
    keywords = _sector_keywords(sector)
    if not keywords:
        return []
    hits: list[dict] = []
    for item in news_list:
        text = _news_text(item)
        if not text:
            continue
        if any(word in text for word in keywords):
            title = _s(item.get("title")) or _s(item.get("summary"))
            if not title:
                continue
            hits.append({"title": title, "source": _s(item.get("source")), "url": _s(item.get("url"))})
            if len(hits) >= limit:
                break
    return hits


# ---------------------------------------------------------------- 消息四象限

_OVERSEAS_WORDS = ("隔夜", "美股", "纳指", "道指", "标普", "美联储", "欧股", "日经", "韩国", "港股",
                   "原油", "美元", "伦铜", "非农", "加息", "降息", "海外", "外盘", "COMEX",
                   "美国", "白宫", "特朗普", "欧洲", "欧盟", "日本", "英国", "印度", "越南",
                   "俄罗斯", "乌克兰", "以色列", "中东", "关税", "贸易战")
_BAD_WORDS = ("减持", "问询", "立案", "违规", "处罚", "退市", "跌停", "暴跌", "下调", "亏损",
              "爆雷", "监管", "警示", "调查", "停产", "召回", "风险提示", "商誉", "解禁")
_NEWS_LIMIT = 8


def _fmt_news_time(value) -> str:
    text = _s(value)
    if not text:
        return ""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M"):
        try:
            return datetime.strptime(text, fmt).strftime("%m-%d %H:%M")
        except Exception:
            continue
    return text[:16]


def _empty_news() -> dict:
    return {"domestic_good": [], "domestic_bad": [], "overseas_good": [], "overseas_bad": []}


def _dedupe_key(title: str) -> str:
    """同一件事常被两家快讯各发一次（还带【】前缀），去重靠标题主干。"""
    text = title.strip()
    for bracket in ("【", "】", "[", "]", "「", "」", "《", "》"):
        text = text.replace(bracket, " ")
    text = "".join(ch for ch in text if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    return text[:18]


def _pick_sector(item: dict, sector_counts: dict[str, int]) -> str:
    """给资讯找板块归属：优先全名命中标题/摘要/tags；两字前缀只在 tags 命中时才算。

    这样「美国向泰国销售汽车」不会被「汽车零部」这类板块名蹭成催化，
    而「元件下游需求回暖」（tags 带 元件）依然能对上。
    """
    title = _s(item.get("title")) or _s(item.get("summary"))
    body = title + " " + _s(item.get("summary"))
    tags = _news_tags(item)
    best = ""
    best_len = 0
    for name in sector_counts:
        if len(name) >= 2 and name in body or (len(name) >= 2 and name in tags):
            if len(name) > best_len:
                best, best_len = name, len(name)
    if best:
        return best
    for name in sector_counts:
        words = _sector_keywords(name)
        if len(words) > 1 and words[1] in tags:
            if len(name) > best_len:
                best, best_len = name, len(name)
    return best


def _rule_news(news_list: list[dict], sector_counts: dict[str, int]) -> dict:
    """rule 模式四象限：只收与涨停板块相关、或明显偏空的消息，绝不编造利好。"""
    quad = _empty_news()
    if not news_list:
        return quad
    seen: set[str] = set()
    for item in news_list:
        title = _s(item.get("title")) or _s(item.get("summary"))
        if not title:
            continue
        key = _dedupe_key(title)
        if key and key in seen:
            continue
        blob = title + " " + _s(item.get("summary")) + " " + _news_tags(item) + " " + _s(item.get("source"))
        sector = _pick_sector(item, sector_counts)
        bad = any(word in blob for word in _BAD_WORDS)
        if not sector and not bad:
            continue
        if key:
            seen.add(key)
        overseas = any(word in blob for word in _OVERSEAS_WORDS)
        if bad:
            why = "偏空消息，相关板块次日接力意愿要打折"
        elif sector:
            why = "%s 板块当日 %d 只涨停，标题可作为该板块的催化候选" % (sector, sector_counts.get(sector, 0))
        else:
            why = "与当日涨停板块无直接对应，仅作情绪面参考"
        bucket = ("overseas_" if overseas else "domestic_") + ("bad" if bad else "good")
        if len(quad[bucket]) >= _NEWS_LIMIT:
            continue
        quad[bucket].append({
            "title": title,
            "source": _s(item.get("source")) or "资讯",
            "time": _fmt_news_time(item.get("ts") or item.get("time") or item.get("datetime")),
            "sector": sector,
            "why": why,
            "url": _s(item.get("url")),
        })
    return quad


def _llm_news(raw) -> dict:
    quad = _empty_news()
    if not isinstance(raw, dict):
        return quad
    for key in quad:
        items = raw.get(key)
        if not isinstance(items, (list, tuple)):
            continue
        for item in items:
            if isinstance(item, str):
                item = {"title": item}
            if not isinstance(item, dict):
                continue
            title = _s(item.get("title"))
            if not title:
                continue
            if len(quad[key]) >= _NEWS_LIMIT:
                break
            quad[key].append({
                "title": title,
                "source": _s(item.get("source")) or "LLM",
                "time": _fmt_news_time(item.get("time")),
                "sector": _s(item.get("sector")),
                "why": _s(item.get("why")),
                "url": _s(item.get("url")),
            })
    return quad


def _news_window_note(news_list: list[dict], day: str) -> str:
    """资讯时间窗与复盘日不一致时给出说明（历史补跑回退场景），前端会显示。"""
    if not news_list:
        return ""
    offset = 0
    dated = 0
    for item in news_list:
        stamp = _s(item.get("date")) or _s(item.get("ts"))
        item_day = _norm_date(stamp)
        if not item_day:
            continue
        dated += 1
        if day and item_day != day:
            offset += 1
    if not day or not dated:
        return "资讯时间窗无法与复盘日核对，按最近快照参考"
    if offset == 0:
        return ""
    return "资讯为最近快照，非当日盘中：%d/%d 条资讯不属于 %s，仅作情绪参考" % (offset, dated, day)


# ---------------------------------------------------------------- 情绪总览

def _seal_rate(limit_up: int, broken: int) -> float:
    total = limit_up + broken
    if total <= 0:
        return 0.0
    return round(limit_up / total * 100.0, 1)


def _judge_mood(limit_up: int, broken: int, seal_rate: float, max_streak: int) -> tuple[str, str]:
    """情绪判定：强 / 退潮 / 中性。mood_note 要把命中的阈值讲清楚。"""
    rule = RUBRIC["sentiment"]
    if limit_up <= 0:
        return "退潮", "当日无涨停数据，按退潮处理，不参与首板博弈"
    if limit_up >= rule["strong_limit_up"]:
        return "强", "涨停 %d 只（阈值 ≥%d 家），宽度足够，情绪强" % (
            limit_up, rule["strong_limit_up"])
    combo_min = rule.get("strong_combo_min_limit_up", 40)
    if (limit_up >= combo_min and seal_rate >= rule["strong_combo_seal_rate"]
            and max_streak >= rule["strong_combo_max_streak"]):
        return "强", "涨停 %d 只（≥%d 家）、封板率 %.1f%%（≥%d%%）、最高 %d 板（≥%d），宽度和封板意愿都够，情绪强" % (
            limit_up, combo_min, seal_rate, rule["strong_combo_seal_rate"],
            max_streak, rule["strong_combo_max_streak"])
    if limit_up <= rule["ebb_limit_up"]:
        return "退潮", "涨停仅 %d 只（阈值 ≤%d 家），宽度不足，按退潮处理" % (limit_up, rule["ebb_limit_up"])
    if seal_rate < rule["ebb_seal_rate"]:
        return "退潮", "封板率仅 %.1f%%（阈值 <%d%%）、炸板 %d 只，接力意愿弱，按退潮处理" % (
            seal_rate, rule["ebb_seal_rate"], broken)
    if broken >= limit_up * rule["ebb_broken_ratio"]:
        return "退潮", "炸板 %d 只 ≥ 涨停 %d 只的一半，分歧过大，按退潮处理" % (broken, limit_up)
    return "中性", "涨停 %d 只（< %d 家，宽度不足）、封板率 %.1f%%、最高 %d 板，等宽度或高度走出来再动手" % (
        limit_up, rule["strong_limit_up"], seal_rate, max_streak)


# ---------------------------------------------------------------- 主流程

def _norm_date(value) -> str:
    text = _s(value)
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) >= 8:
        return "%s-%s-%s" % (digits[:4], digits[4:6], digits[6:8])
    return text


def _norm_stocks(raw) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    if not isinstance(raw, (list, tuple)):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        code = _s(item.get("code"))
        if code and code in seen:
            continue
        if code:
            seen.add(code)
        out.append(item)
    return out


def _llm_usable(llm_result) -> dict | None:
    if not isinstance(llm_result, dict):
        return None
    if llm_result.get("error") and not any(k in llm_result for k in ("stocks", "news", "mood_note")):
        return None
    return llm_result


# ---------------------------------------------------------------- 六段固定复盘（①~⑥）

def _pct_of(part: int, whole: int) -> float | None:
    if not whole:
        return None
    return round(part * 100.0 / whole, 1)


def _short(text, n: int = 44) -> str:
    t = _s(text)
    return t if len(t) <= n else t[: n - 1] + "…"


def _seg_sentiment(scored, broken, sentiment, prev_count: int) -> dict:
    up, broken_n = len(scored), len(broken)
    seal = float(sentiment.get("seal_rate") or 0)
    broken_rate = _pct_of(broken_n, up + broken_n)
    streak2 = sum(1 for r in scored if int(r.get("streak") or 0) >= 2)
    promote = _pct_of(streak2, prev_count) if prev_count else None
    amount = round(sum(float(r.get("amount") or 0) for r in scored), 1)
    max_streak = int(sentiment.get("max_streak") or 0)
    metrics = [
        {"k": "涨停", "v": str(up), "s": "收盘封板家数"},
        {"k": "炸板", "v": str(broken_n), "s": "封后打开"},
        {"k": "封板率", "v": "%.1f%%" % seal, "s": "封住 /（涨停+炸板）"},
        {"k": "炸板率", "v": ("%.1f%%" % broken_rate) if broken_rate is not None else "—", "s": "炸板 / 涨停池"},
        {"k": "连板晋级率", "v": ("%.1f%%" % promote) if promote is not None else "—", "s": "昨板今日再板比例"},
        {"k": "最高连板", "v": "%d 板" % max_streak, "s": "、".join(sentiment.get("max_streak_names") or [])[:20] or "—"},
        {"k": "涨停池成交", "v": "%.0f 亿" % amount, "s": "只算涨停股，不是两市量能"},
    ]
    lines = []
    if seal >= 80:
        lines.append("封板率 %.0f%%，封得住，接力环境偏暖。" % seal)
    elif seal < 60:
        lines.append("封板率 %.0f%%，封不住，接力容易亏钱。" % seal)
    else:
        lines.append("封板率 %.0f%%，中性偏弱，只碰最强的那一两只。" % seal)
    if broken_rate is not None and broken_rate >= 30:
        lines.append("炸板率 %.0f%%，分歧很大，尾盘偷袭板一律不接。" % broken_rate)
    if promote is not None:
        if promote >= 30:
            lines.append("晋级率 %.0f%%，昨天的板今天还在接着走，情绪没散。" % promote)
        elif promote < 15:
            lines.append("晋级率只有 %.0f%%，昨天的板今天大面积闷杀，退潮特征明确。" % promote)
    if max_streak >= 5:
        lines.append("最高 %d 板，高度还在，但越高越接近兑现窗口。" % max_streak)
    elif max_streak <= 2:
        lines.append("最高只有 %d 板，空间被压住，只做首板不做接力。" % max_streak)
    note = _s(sentiment.get("mood_note"))
    if note:
        lines.append(note)
    return {"mood": sentiment.get("mood") or "—", "metrics": metrics, "lines": lines[:5]}


def _seg_ladder(scored, groups) -> dict:
    max_streak = max((int(r.get("streak") or 0) for r in scored), default=0)
    dragons = [r for r in scored if max_streak >= 2 and int(r.get("streak") or 0) == max_streak]
    dragons.sort(key=lambda r: (-int(r.get("stars") or 0), _secs(r.get("first_seal")) or 10 ** 6))
    total = [{"name": r["name"], "code": r["code"], "sector": r["sector"], "streak": r["streak"],
              "note": "非首板，只当高度参照，不参与首板接力"} for r in dragons[:3]]
    leaders, mids, catchups = [], [], []
    for name, idxs in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:8]:
        if len(idxs) < 2:
            continue
        rows = [scored[i] for i in idxs]
        rows.sort(key=lambda r: (_secs(r.get("first_seal")) or 10 ** 6, -float(r.get("amount") or 0)))
        lead = rows[0]
        leaders.append({"name": lead["name"], "code": lead["code"], "sector": name,
                        "stars": lead["stars"], "note": "%d 家涨停，首封最早" % len(idxs)})
        rest = rows[1:]
        if rest:
            mid = max(rest, key=lambda r: float(r.get("amount") or 0))
            mids.append({"name": mid["name"], "code": mid["code"], "sector": name,
                         "stars": mid["stars"],
                         "note": "成交 %.0f 亿，板块中军" % float(mid.get("amount") or 0)})
            for r in rest:
                if r is mid:
                    continue
                catchups.append({"name": r["name"], "code": r["code"], "sector": name,
                                 "stars": r["stars"],
                                 "note": "板块内第 %d 位，补涨位置" % (rows.index(r) + 1)})
                if len(catchups) >= 6:
                    break
    noise = []
    for name, idxs in groups.items():
        if len(idxs) < 5:
            continue
        rows = [scored[i] for i in idxs]
        rows.sort(key=lambda r: (_secs(r.get("first_seal")) or 10 ** 6))
        for r in rows[4:]:
            noise.append({"name": r["name"], "sector": name, "note": "板块第 5 位之后，跟风杂毛"})
    for r in scored:
        idxs = groups.get(r["sector"]) or []
        if len(idxs) == 1:
            noise.append({"name": r["name"], "sector": r["sector"], "note": "孤军散板，无板块合力"})
    return {"total_dragon": total, "leaders": leaders[:6], "mids": mids[:6],
            "catch_up": catchups[:6], "noise": noise[:12]}


def _seg_ranking(scored) -> dict:
    buy, watch, drop = [], [], []
    for r in scored:
        why = _short(r.get("driver") or r.get("reason"), 46)
        item = {"name": r["name"], "code": r["code"], "sector": r["sector"],
                "stars": int(r.get("stars") or 0), "why": why,
                "seal": r.get("first_seal") or ""}
        stars = int(r.get("stars") or 0)
        if stars >= 4 and r.get("is_first_board"):
            buy.append(item)
        elif stars == 3:
            watch.append(item)
        else:
            drop.append(item)
    return {"buy": buy[:8], "watch": watch[:8], "drop": drop[:10]}


def _seg_first_boards(scored, news_block) -> list[dict]:
    if not isinstance(news_block, dict):
        news_block = {}
    bad, good = {}, {}
    for key in ("domestic_bad", "overseas_bad"):
        for it in news_block.get(key) or []:
            if isinstance(it, dict) and it.get("sector"):
                bad.setdefault(it["sector"], []).append(it)
    for key in ("domestic_good", "overseas_good"):
        for it in news_block.get(key) or []:
            if isinstance(it, dict) and it.get("sector"):
                good.setdefault(it["sector"], []).append(it)
    out = []
    for r in scored:
        if not r.get("is_first_board"):
            continue
        sec = r.get("sector") or ""
        source, stage, note = "无可核对催化", "纯情绪", "没有可对上的消息，属板块情绪外溢，次日只看竞价"
        if sec in bad:
            hit = bad[sec][0]
            source = "国内利空"
            stage = "利空未消化"
            note = "板块压着「%s」，还没反应到股价上，不碰" % _short(hit.get("title"), 20)
        elif sec in good:
            it = good[sec][0]
            source = "海外消息" if it.get("_overseas") else "国内消息"
            same = len([x for x in scored if x.get("sector") == sec])
            if same >= 3 or int(r.get("streak") or 0) >= 2:
                stage = "利好已兑现"
                note = "「%s」已发酵 %d 家涨停，防一日游" % (_short(it.get("title"), 18), same)
            else:
                stage = "还在发酵"
                note = "「%s」今天刚起，明天可能继续出板" % _short(it.get("title"), 18)
        stars = int(r.get("stars") or 0)
        verdict = "可观察" if stars >= 4 else ("观察竞价" if stars == 3 else "放弃")
        out.append({"code": r["code"], "name": r["name"], "sector": sec,
                    "driver": _short(r.get("driver"), 40), "source": source,
                    "stage": stage, "note": note, "verdict": verdict, "stars": stars})
        if len(out) >= 12:
            break
    return out



# ---------------------------------------------------------------- 涨停分析（盘口推演）
BOARD_TYPES = ("一字板", "秒板", "换手板", "尾盘偷封套利板")

MARK_WEAK = "封板偏弱，兑现压力高"
MARK_FAKE = "脉冲容易造假，权重压低"
MARK_HOLLOW = "虚脉冲"


def _board_type(st: dict) -> str:
    """板型：一字板｜秒板｜换手板｜尾盘偷封套利板。"""
    first = str(st.get("first_seal") or "")
    turnover = float(st.get("turnover") or 0)
    broken = int(st.get("broken_times") or 0)
    if first and first >= "14:30:00":
        return "尾盘偷封套利板"
    if first and first <= "09:31:00" and turnover <= 3 and broken == 0:
        return "一字板"
    if first and first <= "09:40:00" and turnover <= 12:
        return "秒板"
    return "换手板"


def _stock_marks(st: dict) -> list[str]:
    """封板质量标记：弱板 / 诱多 / 虚脉冲。"""
    marks = []
    broken = int(st.get("broken_times") or 0)
    seal = float(st.get("seal_amount") or 0)      # 亿元
    fmv = float(st.get("float_mv") or 0)
    turnover = float(st.get("turnover") or 0)
    amount = float(st.get("amount") or 0)
    first = str(st.get("first_seal") or "")
    if broken >= 2 or (fmv > 0 and seal < fmv * 0.01):
        marks.append(MARK_WEAK)
    if 0 < fmv <= 20 and turnover >= 25:
        marks.append(MARK_FAKE)
    if amount <= 3 and first >= "13:30:00":
        marks.append(MARK_HOLLOW)
    return marks


def _zt_summary(scored: list[dict], broken_list: list[dict], total: int) -> dict:
    limit_up = len(scored)
    lianban = [r for r in scored if int(r.get("streak") or 1) >= 2]
    shouban = [r for r in scored if int(r.get("streak") or 1) <= 1]
    max_streak = max((int(r.get("streak") or 1) for r in scored), default=0)
    tops = [r["name"] for r in scored if int(r.get("streak") or 1) == max_streak][:5]
    return {
        "limit_up": limit_up,
        "total": int(total or limit_up),
        "lianban": len(lianban),
        "shouban": len(shouban),
        "broken": len(broken_list),
        "max_streak": max_streak,
        "max_names": tops,
        "seal_rate": _seal_rate(limit_up, len(broken_list)),
    }


_PREV_POOL_CACHE: dict[str, list] = {}


def _prev_pool(day: str) -> list[dict]:
    """上一交易日的完整涨停池（晋级率的分母，不能用残缺快照）。"""
    if day in _PREV_POOL_CACHE:
        return _PREV_POOL_CACHE[day]
    try:
        from . import collector
        base = datetime.strptime(day, "%Y-%m-%d")
        for i in range(1, 9):
            d = (base - timedelta(days=i)).strftime("%Y-%m-%d")
            if datetime.strptime(d, "%Y-%m-%d").weekday() >= 5:
                continue
            try:
                stocks, _total = collector.fetch_zt_pool(collector.to_em_date(d))
            except Exception:
                continue
            if stocks:
                _PREV_POOL_CACHE[day] = stocks
                return stocks
    except Exception:
        pass
    _PREV_POOL_CACHE[day] = []
    return []


def _promotion(scored: list[dict], prev_stocks: list[dict] | None) -> dict:
    """晋级概览：一进二 / 二进三 / 三进四 / 更高阶；缺昨日池时只给家数。"""
    cur = {}
    for r in scored:
        k = int(r.get("streak") or 1)
        cur[k] = cur.get(k, 0) + 1
    prev = {}
    for r in (prev_stocks or []):
        if not isinstance(r, dict):
            continue
        k = int(r.get("streak") or 1)
        prev[k] = prev.get(k, 0) + 1
    rows = []
    for label, a, b in (("一进二", 1, 2), ("二进三", 2, 3), ("三进四", 3, 4), ("更高阶", 4, 99)):
        ok = sum(v for k, v in cur.items() if a < k <= b) if label != "更高阶" else cur.get(5, 0)
        base = prev.get(a, 0) if prev else 0
        # 东财历史池经常给不回来：分母缺失或小于分子时一律不算比率，只报家数
        rate = round(ok / base * 100, 1) if (base and ok <= base) else None
        rows.append({"label": label, "ok": ok, "base": base, "rate": rate})
    rates = [r["rate"] for r in rows if r["rate"] is not None]
    if rates:
        avg = sum(rates) / len(rates)
        note = ("接力意愿强，晋级率均值 %.0f%%" % avg) if avg >= 30 else (
            "接力意愿一般，晋级率均值 %.0f%%，只做龙头" % avg if avg >= 15 else
            "接力意愿弱，晋级率均值 %.0f%%，控制仓位" % avg)
    else:
        note = "上一交易日完整涨停池取不到，只给晋级家数，不猜比率"
    return {"rows": rows, "note": note}


def _ladder(scored: list[dict], broken_list: list[dict]) -> dict:
    """连板天梯 + 梯队诊断（健康 / 孤龙 / 断层 / 崩塌）。"""
    max_streak = max((int(r.get("streak") or 1) for r in scored), default=0)
    tiers = [
        ("龙头", [r for r in scored if int(r.get("streak") or 1) == max_streak and max_streak >= 2]),
        ("高标", [r for r in scored if 4 <= int(r.get("streak") or 1) < max_streak]),
        ("中位板", [r for r in scored if 2 <= int(r.get("streak") or 1) <= 3
                    and int(r.get("streak") or 1) != max_streak]),
        ("低位首板", [r for r in scored if int(r.get("streak") or 1) <= 1]),
    ]
    counts = {name: len(rows) for name, rows in tiers}
    high = [r for r in scored if int(r.get("streak") or 1) >= 3]
    broke_high = [r for r in broken_list if float(r.get("pct") or 0) < 5]
    broken_ratio = len(broken_list) / max(1, len(scored))
    mid, low = counts.get("中位板", 0), counts.get("低位首板", 0)
    if mid >= 2 and low >= 5 and max_streak <= 7:
        verdict = "✅健康梯队"
    elif max_streak >= 3 and counts.get("龙头", 0) == 1 and mid == 0:
        verdict = "⚠️孤龙（独木难支）"
    elif max_streak >= 4 and mid <= 1 and counts.get("高标", 0) <= 1:
        verdict = "⚠️梯队断层"
    elif broken_ratio >= 0.6 or (max_streak >= 3 and mid <= 1 and low < 5):
        verdict = "⚠️梯队崩塌"
    else:
        verdict = "⚠️梯队断层"
    alert = "【全市场情绪衰减警报】" if verdict == "⚠️梯队崩塌" else ""
    return {
        "max_streak": max_streak,
        "tiers": [{"name": name, "count": len(rows),
                   "stocks": [{"code": r.get("code"), "name": r.get("name"),
                               "streak": int(r.get("streak") or 1)} for r in rows[:6]]}
                  for name, rows in tiers],
        "verdict": verdict,
        "alert": alert,
    }


def _first_board_types(scored: list[dict], sector_counts: dict, news_by_sector: dict) -> dict:
    """首板四类：低位平台突破 / 消息刺激脉冲 / 尾盘偷袭套利 / 蹭概念杂毛。"""
    kinds = {"低位平台突破型": [], "消息刺激脉冲型": [], "尾盘偷袭套利型": [], "蹭概念杂毛型": []}
    for r in scored:
        if int(r.get("streak") or 1) > 1:
            continue
        first = str(r.get("first_seal") or "")
        sec = r.get("sector") or ""
        item = {"code": r.get("code"), "name": r.get("name"), "sector": sec}
        turnover = float(r.get("turnover") or 0)
        has_news = bool(news_by_sector.get(sec))
        has_ladder = any(int(x.get("streak") or 1) >= 2 and (x.get("sector") or "") == sec
                         for x in scored)
        if first >= "14:30:00":
            kinds["尾盘偷袭套利型"].append(item)
        elif has_news:
            kinds["消息刺激脉冲型"].append(item)
        elif has_ladder and first and first <= "10:30:00" and 3 <= turnover <= 20:
            kinds["低位平台突破型"].append(item)
        else:
            kinds["蹭概念杂毛型"].append(item)
    total = sum(len(v) for v in kinds.values())
    note = ""
    if total:
        if len(kinds["低位平台突破型"]) + len(kinds["消息刺激脉冲型"]) >= 3:
            note = "首板批量爆发＝题材试启动，但要等走出连板梯队才算发酵"
        else:
            note = "零散单独首板多为套利，不构成题材启动"
    return {"kinds": [{"name": k, "count": len(v), "stocks": v[:5]} for k, v in kinds.items()],
            "note": note}


def _sector_heat(scored: list[dict], broken_list: list[dict]) -> list[dict]:
    """板块热度排序 + 传导链：龙头 → 直接受益 → 间接受益 → 跟风杂毛。"""
    secs: dict[str, dict] = {}
    for r in scored:
        k = r.get("sector") or "其他"
        slot = secs.setdefault(k, {"name": k, "zt": 0, "zb": 0, "max": 0, "rows": []})
        slot["zt"] += 1
        slot["max"] = max(slot["max"], int(r.get("streak") or 1))
        slot["rows"].append(r)
    for b in broken_list:
        k = b.get("sector") or "其他"
        slot = secs.setdefault(k, {"name": k, "zt": 0, "zb": 0, "max": 0, "rows": []})
        slot["zb"] += 1
    out = []
    for slot in sorted(secs.values(), key=lambda x: (-x["zt"], -x["max"], x["zb"]))[:8]:
        rows = sorted(slot["rows"], key=lambda r: (-int(r.get("streak") or 1),
                                                   -float(r.get("amount") or 0)))
        chain = {
            "leader": rows[0] if rows else None,
            "direct": rows[1:3],
            "indirect": rows[3:5],
            "noise": [r for r in rows if int(r.get("streak") or 1) <= 1][-3:],
        }
        out.append({
            "name": slot["name"], "zt": slot["zt"], "zb": slot["zb"], "max": slot["max"],
            "split": slot["zt"] >= 2 and slot["zb"] >= 1,
            "chain": {k: ([{"code": r["code"], "name": r["name"], "streak": int(r.get("streak") or 1)}
                           for r in (v if isinstance(v, list) else [v])] if v else [])
                      for k, v in chain.items()},
        })
    return out


def _market_env(limit_up: int, broken: int) -> dict:
    """大盘环境校准：逆势拉升加分，普涨环境脉冲打折。"""
    idx_pct = None
    idx_name = ""
    try:
        from . import markets
        rows = markets.a_index() or []
        if rows:
            idx_name = rows[0].get("name") or "上证"
            idx_pct = float(rows[0].get("pct") or 0)
    except Exception:
        pass
    notes = []
    if idx_pct is None:
        notes.append("大盘数据没取到，环境校准按中性处理")
    elif idx_pct <= -0.3 and limit_up >= 30:
        notes.append("%s %+.2f%%，指数走弱但涨停 %d 家，属逆势拉升，动量加分" % (idx_name, idx_pct, limit_up))
    elif idx_pct >= 0.8 and limit_up >= 50:
        notes.append("%s %+.2f%%，普涨环境，脉冲热力打折，重点是能不能连板" % (idx_name, idx_pct))
    else:
        notes.append("%s %+.2f%%，环境中性，按个股板型定权重" % (idx_name, idx_pct))
    if broken and broken >= max(5, limit_up // 3):
        notes.append("炸板 %d 家，接近涨停数的 %d%%，抛压偏重" % (broken, int(broken / max(1, limit_up) * 100)))
    return {"index_name": idx_name, "index_pct": idx_pct, "notes": notes}


def _quality_summary(scored: list[dict]) -> dict:
    types = {t: 0 for t in BOARD_TYPES}
    marks = {"weak": [], "fake": [], "hollow": []}
    for r in scored:
        t = _board_type(r)
        types[t] = types.get(t, 0) + 1
        for m in _stock_marks(r):
            if m == MARK_WEAK:
                marks["weak"].append({"code": r["code"], "name": r["name"]})
            elif m == MARK_FAKE:
                marks["fake"].append({"code": r["code"], "name": r["name"]})
            elif m == MARK_HOLLOW:
                marks["hollow"].append({"code": r["code"], "name": r["name"]})
    return {
        "types": [{"name": k, "count": v} for k, v in types.items()],
        "weak": marks["weak"][:8],
        "fake": marks["fake"][:8],
        "hollow": marks["hollow"][:8],
    }


def _broken_read(broken_list: list[dict]) -> dict:
    """炸板/烂板：洗盘还是抛压出逃。"""
    wash, dump = [], []
    for b in broken_list:
        amp = float(b.get("amplitude") or 0)
        pct = float(b.get("pct") or 0)
        turnover = float(b.get("turnover") or 0)
        item = {"code": b.get("code"), "name": b.get("name"), "pct": pct,
                "amplitude": amp, "turnover": turnover, "times": int(b.get("broken_times") or 0)}
        if pct >= 5 and amp <= 8 and turnover <= 20:
            wash.append(item)
        else:
            dump.append(item)
    return {"wash": wash[:6], "dump": dump[:8]}


def _build_report(scored, broken, sentiment, news_block, groups, prev_count: int) -> dict:
    return {
        "sentiment": _seg_sentiment(scored, broken, sentiment, prev_count),
        "ladder": _seg_ladder(scored, groups),
        "ranking": _seg_ranking(scored),
        "first_boards": _seg_first_boards(scored, news_block),
        "quad": news_block if isinstance(news_block, dict) else {},
        "risk": {
            "source": "涨停/炸板池取东方财富，快讯取新浪 7×24、同花顺、财联社、东财快讯，海外补充华尔街见闻",
            "stars": "5 星=主线龙头+硬逻辑；4 星=支线龙头；3 星=跟风只能竞价验证；2 星及以下=尾盘偷袭/无催化/烂板/有雷",
            "disclaimer": RUBRIC["disclaimer"],
        },
    }


def build_review(date: str, stocks: list[dict], broken: list[dict], news: list[dict],
                 llm_result: dict | None = None, prev_count: int = 0) -> dict:
    """组装完整复盘 dict。纯规则；llm_result 只增强文字，不改星级/结论。"""
    day = _norm_date(date)
    limit_list = _norm_stocks(stocks)
    broken_list = _norm_stocks(broken)
    news_list = [item for item in news if isinstance(item, dict)] if isinstance(news, (list, tuple)) else []
    llm = _llm_usable(llm_result)

    groups, ranks = _sector_stats(limit_list)
    sector_counts = {name: len(idxs) for name, idxs in groups.items()}
    sector_news = {name: _match_news(name, news_list) for name in sector_counts}
    main_names = [
        name for name, _count in sorted(sector_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if sector_counts[name] >= RUBRIC["sentiment"]["main_line_min"]
    ]

    llm_stocks: dict[str, dict] = {}
    if llm:
        raw_items = llm.get("stocks")
        if isinstance(raw_items, (list, tuple)):
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                code = _s(item.get("code"))
                if code:
                    llm_stocks[code] = item

    scored: list[dict] = []
    for idx, item in enumerate(limit_list):
        sector = _s(item.get("sector"), UNKNOWN_SECTOR) or UNKNOWN_SECTOR
        ctx = {
            "sector_rank": ranks.get(idx),
            "sector_size": sector_counts.get(sector, 1),
            "main_lines": list(main_names),
            "news_available": bool(news_list),
            "news_hits": sector_news.get(sector, []),
            "llm": llm_stocks.get(_s(item.get("code"))),
            "date": day,
        }
        scored.append(score_stock(item, ctx))

    def sort_key(row: dict):
        first = _secs(row.get("first_seal"))
        return (
            -int(row.get("stars") or 0),
            0 if row.get("is_first_board") else 1,   # 同星内首板优先，连板股沉到后面
            first if first is not None else 10 ** 6,
            _s(row.get("name")),
        )

    scored.sort(key=sort_key)

    stars_by_code = {row["code"]: row["stars"] for row in scored}

    def line_entry(name: str) -> dict:
        indices = groups.get(name, [])
        leader_idx = indices[0] if indices else None
        leader_code = _s(limit_list[leader_idx].get("code")) if leader_idx is not None else ""
        return {
            "name": name,
            "count": len(indices),
            "leader": _s(limit_list[leader_idx].get("name")) if leader_idx is not None else "",
            "stars": int(stars_by_code.get(leader_code, 0) or 0),
        }

    line_order = sorted(sector_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    main_lines = [line_entry(name) for name, count in line_order if count >= RUBRIC["sentiment"]["main_line_min"]]
    main_lines = main_lines[: RUBRIC["sentiment"]["main_line_top"]]
    sub_lines = [
        {"name": name, "count": count, "leader": line_entry(name)["leader"]}
        for name, count in line_order
        if count == RUBRIC["sentiment"]["sub_line_size"]
    ][: RUBRIC["sentiment"]["sub_line_top"]]
    scattered = [row["name"] for row in scored if sector_counts.get(row["sector"], 0) == 1]

    limit_up = len(scored)
    broken_count = len(broken_list)
    seal_rate = _seal_rate(limit_up, broken_count)
    max_streak = max((int(row.get("streak") or 0) for row in scored), default=0)
    max_streak_names = [row["name"] for row in scored if int(row.get("streak") or 0) == max_streak][:5] if max_streak else []
    mood, mood_note = _judge_mood(limit_up, broken_count, seal_rate, max_streak)

    if llm:
        news_block = _llm_news(llm.get("news"))
        if not any(news_block.values()):
            news_block = _rule_news(news_list, sector_counts)
        llm_mood = _s(llm.get("mood_note"))
        if llm_mood:
            mood_note = llm_mood
        mode = "llm"
    else:
        news_block = _rule_news(news_list, sector_counts)
        mode = "rule"

    news_block["window_note"] = _news_window_note(news_list, day)

    board_stats: dict[str, dict] = {}
    for row in scored:
        key = row.get("board") or "其他"
        slot = board_stats.setdefault(key, {"count": 0, "limit_up": 0, "names": []})
        slot["count"] += 1
        slot["limit_up"] += 1
        slot["names"].append(row["name"])
    board_order = ("沪主板", "科创板", "深主板", "创业板", "北交所", "其他")
    board_stats = {k: board_stats[k] for k in board_order if k in board_stats}
    bse_stocks = list(board_stats.get("北交所", {}).get("names") or [])

    sentiment = {
        "limit_up": limit_up,
        "broken": broken_count,
        "board_stats": board_stats,
        "bse_stocks": bse_stocks,
        "seal_rate": seal_rate,
        "max_streak": max_streak,
        "max_streak_names": max_streak_names,
        "main_lines": main_lines,
        "sub_lines": sub_lines,
        "scattered": scattered,
        "mood": mood,
        "mood_note": mood_note,
    }

    # ---------------------------------------------------------- 涨停分析（盘口推演）
    sector_counts: dict[str, int] = {}
    for _r in scored:
        _k = _r.get("sector") or "其他"
        sector_counts[_k] = sector_counts.get(_k, 0) + 1
    news_by_sector: dict[str, list] = {}
    for _n in news_list or []:
        for _b in (_n.get("boards") or []):
            news_by_sector.setdefault(_b, []).append(_n)
        _sec = _n.get("sector") or ""
        if _sec:
            news_by_sector.setdefault(_sec, []).append(_n)

    prev_stocks = _prev_pool(day)

    zt = {
        "summary": _zt_summary(scored, broken_list, len(scored)),
        "promotion": _promotion(scored, prev_stocks),
        "quality": _quality_summary(scored),
        "ladder": _ladder(scored, broken_list),
        "firstboard": _first_board_types(scored, sector_counts, news_by_sector),
        "sectors": _sector_heat(scored, broken_list),
        "env": _market_env(len(scored), len(broken_list)),
        "broken_read": _broken_read(broken_list),
    }

    # 催化时间校准 / 题材生命周期 / 警报分级 / 辩证校验
    lifecycle = _lifecycle(scored, broken_list)
    sentiment["lifecycle"] = lifecycle
    sentiment["catalysis"] = _catalysis(news_list)
    sentiment["alerts"] = _alerts(news_list)
    sentiment["dialectic"] = _school_checks(news_list, lifecycle)
    # 动态观测池记忆：跨轮跟踪 首板→连板→断板→兑现，不清空历史
    try:
        sentiment["watch_pool"] = _watch_pool(day, scored, broken_list)
    except Exception:
        sentiment["watch_pool"] = {"updated": day, "items": [], "count": 0, "summary": ""}

    report = _build_report(scored, broken_list, sentiment, news_block, groups, prev_count)

    return {
        "date": day,
        "generated_at": datetime.now(CST).isoformat(timespec="seconds"),
        "report": report,
        "mode": mode,
        "sentiment": sentiment,
        "news": news_block,
        "stocks": scored,
        "zt": zt,
        "risk_rules": list(RUBRIC["risk_rules"]),
        "disclaimer": RUBRIC["disclaimer"],
    }
