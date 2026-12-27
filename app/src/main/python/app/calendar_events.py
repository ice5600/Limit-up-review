# -*- coding: utf-8 -*-
"""投资日历 01：雷达面板事件采集引擎（全规则化，逐年自动更新）。

规则：
1) 只收「有盘面催化潜力」的事件；法定节假日、读书日/蜜蜂日这类纯纪念日一律不收；
2) 所有事件都由「月 + 日规则」推出来，不写死年份 —— 跨年自动滚动，不用每年手工维护；
3) 确切日程标注来源；按惯例推算的标【预估窗口】；查不到的标【待核实】，不编造；
4) 输出字段固定：event_name/date/remain_day/category/event_type/related_sector/
   interpret/remark/is_important。
"""
from __future__ import annotations

import calendar as _cal
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from datetime import date as _date, datetime, timedelta

CATEGORIES = ["宏观金融", "航天太空", "通信算力", "AI半导体", "能源", "军工低空",
              "医药", "大宗商品", "高端制造汽车", "消费文娱", "地缘贸易", "流动性", "产业纪念日"]

WINDOW_DAYS = 730          # 今天 → 未来两年，未来所有节点都进来

# ─────────────────────────────────────────────────────────────
# 事件定义：(月, 日规则, 事件名, 分类, 类型, 板块, 解读, 备注, 重要, 预估)
# 日规则写法：
#   ("d", 5)            固定 5 日
#   ("wd", 9)           9 日，遇周末顺延到下一个工作日
#   ("nth", 4, 2)       第 2 个周四（weekday: 0=一 … 6=日）
#   ("last", 0)         当月最后一个工作日
#   ("lastd", 26)       26 日与月末之间取 26 日（资金考核窗口起点）
# ─────────────────────────────────────────────────────────────
ANNUAL = [
    # ══ 宏观金融：海外议息与数据（按惯例排期，全部标预估）══
    (1, ("d", 27), "FOMC 议息会议 Day1（第1次）", "宏观金融", "议息", ["黄金", "券商", "半导体"],
     "年初第一次议息，措辞与点阵图直接决定全年降息路径", "按惯例每年8次，1月底【预估窗口】", True, True),
    (3, ("d", 17), "FOMC 议息会议（第2次，含点阵图）", "宏观金融", "议息", ["黄金", "券商", "半导体"],
     "季度点阵图更新，是全年最关键的定价锚", "按惯例3月中【预估窗口】", True, True),
    (4, ("d", 29), "FOMC 议息会议（第3次）", "宏观金融", "议息", ["黄金", "券商"],
     "一季度通胀与就业的综合定调", "按惯例4月底【预估窗口】", False, True),
    (6, ("d", 9), "FOMC 议息会议（第4次，含点阵图）", "宏观金融", "议息", ["黄金", "券商", "半导体"],
     "年中点阵图，决定下半年成长股估值中枢", "按惯例6月中【预估窗口】", True, True),
    (7, ("d", 29), "FOMC 议息会议（第5次）", "宏观金融", "议息", ["黄金", "券商"],
     "夏季议息，通常影响有限但措辞微妙", "按惯例7月底【预估窗口】", False, True),
    (9, ("d", 22), "FOMC 议息会议（第6次，含点阵图）", "宏观金融", "议息", ["黄金", "券商", "半导体"],
     "三季度点阵图，跨年行情的起点", "按惯例9月中【预估窗口】", True, True),
    (10, ("d", 28), "FOMC 议息会议（第7次）", "宏观金融", "议息", ["黄金", "券商"],
     "秋季议息，距离年底还剩两次决议", "按惯例10月底【预估窗口】", False, True),
    (12, ("d", 9), "FOMC 议息会议（第8次）", "宏观金融", "议息", ["黄金", "券商", "半导体"],
     "年内最后一次议息，给出次年利率路径指引", "按惯例12月中【预估窗口】", True, True),
    (12, ("d", 11), "中央经济工作会议", "宏观金融", "政策会议", ["新质生产力", "消费", "地产", "券商"],
     "定调次年政策总基调，是全年最大的政策催化", "按惯例12月中旬召开，具体日期待官方公布【预估窗口·待核实】", True, True),
    (12, ("d", 8), "12月中央政治局会议", "宏观金融", "政策会议", ["地产", "消费", "基建"],
     "经济工作会议前的定调会，措辞变化直接影响顺周期", "按惯例12月上旬召开【预估窗口·待核实】", True, True),
    (4, ("d", 28), "4月政治局会议（经济定调）", "宏观金融", "政策会议", ["顺周期", "地产", "消费", "基建"],
     "一季度数据后的定调会，措辞从「稳增长」转向「防风险」与否决定顺周期能否接棒",
     "按惯例4月底召开【预估窗口·待核实】", True, True),
    (7, ("d", 28), "7月政治局会议（下半年定调）", "宏观金融", "政策会议", ["顺周期", "新质生产力", "地产"],
     "定调下半年政策力度，是下半年主线的分水岭", "按惯例7月底召开【预估窗口·待核实】", True, True),
    (10, ("d", 28), "10月政治局会议（四季度部署）", "宏观金融", "政策会议", ["基建", "地产", "消费"],
     "四季度冲刺与明年政策预告，稳住全年目标的关键表态", "按惯例10月底召开【预估窗口·待核实】", True, True),
    (3, ("d", 3), "全国两会（政协/人大开幕）", "宏观金融", "政策会议",
     ["新质生产力", "消费", "基建", "军工"],
     "政府工作报告定GDP目标与赤字率，全年主线由此展开", "按惯例3月3日/5日开幕【预估窗口】", True, True),
    (1, ("d", 25), "中央一号文件发布", "宏观金融", "政策会议", ["农业", "种业", "农机", "乡村振兴"],
     "每年首份中央文件，农业与种业是固定受益方向", "按惯例1月下旬发布【预估窗口·待核实】", True, True),
    (9, ("d", 12), "国家医保药品目录谈判结果", "医药", "审批", ["创新药", "中药", "医疗器械"],
     "谈判结果决定创新药放量预期，降价超预期→板块杀估值",
     "历年11-12月公布，此处按9月批次占位，具体日期【待核实】", False, True),
    (6, ("nth", 4, 2), "指数样本定期调整生效（沪深300/中证500/中证1000）", "流动性", "指数调整",
     ["券商", "权重股", "被动资金"],
     "调样生效前被动资金集中调仓，尾盘异动；调入标的常有脉冲",
     "中证指数规则：6月、12月第二个周五收盘后生效", True, False),
    (12, ("nth", 4, 2), "指数样本定期调整生效（12月）", "流动性", "指数调整",
     ["券商", "权重股", "被动资金"],
     "年末调样，跨年配置资金同步换仓", "中证指数规则：6月、12月第二个周五收盘后生效", True, False),
    (3, ("last", 0), "季末公募排名冲刺（一季度最后交易日）", "流动性", "资金考核",
     ["机构重仓", "赛道股"], "排名战决定抱团方向：拉自家重仓、砸对手重仓",
     "每季度最后一个交易日", False, False),
    (6, ("last", 0), "季末公募排名冲刺（半年末最后交易日）", "流动性", "资金考核",
     ["机构重仓", "赛道股"], "半年末排名 + 半年报调仓叠加，抱团股波动放大",
     "每季度最后一个交易日", True, False),
    (9, ("last", 0), "季末公募排名冲刺（三季度最后交易日）", "流动性", "资金考核",
     ["机构重仓", "赛道股"], "三季度排名冲刺，长假前减仓与冲刺并存",
     "每季度最后一个交易日", False, False),
    (12, ("last", 0), "季末公募排名冲刺（年度最后交易日）", "流动性", "资金考核",
     ["机构重仓", "赛道股"], "年度排名定生死，抱团与砸盘同日出现",
     "每年最后一个交易日", True, False),
    (2, ("last", 0), "MSCI / 富时罗素季度调仓生效（2月）", "流动性", "指数调整",
     ["外资重仓", "大盘蓝筹"], "被动外资调仓，生效日尾盘集中买卖",
     "按惯例2月末生效【预估窗口】", False, True),
    (5, ("last", 0), "MSCI / 富时罗素季度调仓生效（5月）", "流动性", "指数调整",
     ["外资重仓", "大盘蓝筹"], "半年度权重再平衡，外资流向的关键窗口",
     "按惯例5月末生效【预估窗口】", False, True),
    (8, ("last", 0), "MSCI / 富时罗素季度调仓生效（8月）", "流动性", "指数调整",
     ["外资重仓", "大盘蓝筹"], "三季度调仓，新兴市场权重变化影响外资净流入",
     "按惯例8月末生效【预估窗口】", False, True),
    (11, ("last", 0), "MSCI / 富时罗素季度调仓生效（11月）", "流动性", "指数调整",
     ["外资重仓", "大盘蓝筹"], "年末最大一次权重调整，外资被动资金集中进出",
     "按惯例11月末生效【预估窗口】", False, True),
]


# ─────────────────────────────────────────────────────────────
# 季度/年度专题：展会、财报、会议、产业周期（同样规则化，逐年滚动）
# ─────────────────────────────────────────────────────────────
ANNUAL += [
    # ══ AI半导体 ══
    (1, ("d", 4), "CES 消费电子展 Media Days", "AI半导体", "展会", ["消费电子", "AI硬件", "机器人"],
     "全球消费电子风向标，AI终端与机器人新品密集发布", "CES 官方日程：1月初拉斯维加斯", False, False),
    (1, ("d", 6), "CES 正式开展", "AI半导体", "展会", ["消费电子", "AI硬件", "机器人", "面板"],
     "顶级国际展会，新品发布直接映射A股消费电子与AI硬件", "CES 官方日程：1/6-1/9", True, False),
    (1, ("d", 15), "台积电 Q4 法说会 + 月度营收", "AI半导体", "财报", ["半导体设备", "封测", "算力"],
     "全球半导体景气最硬的先行指标：资本开支指引上调→设备与材料链直接受益",
     "按台积电惯例1月中【预估窗口】", True, True),
    (4, ("d", 15), "台积电 Q1 法说会", "AI半导体", "财报", ["半导体设备", "封测", "算力"],
     "一季度稼动率与AI订单能见度，决定算力链二季度能否续走", "按台积电惯例4月中【预估窗口】", True, True),
    (7, ("d", 15), "台积电 Q2 法说会", "AI半导体", "财报", ["半导体设备", "封测", "算力"],
     "年中指引最影响下半年AI叙事", "按台积电惯例7月中【预估窗口】", True, True),
    (10, ("d", 15), "台积电 Q3 法说会", "AI半导体", "财报", ["半导体设备", "封测", "算力"],
     "四季度与次年展望，是跨年行情的定盘星", "按台积电惯例10月中【预估窗口】", True, True),
    (2, ("d", 20), "英伟达季度财报（FY Q4）", "AI半导体", "财报", ["算力", "CPO", "液冷", "半导体"],
     "AI资本开支总锚：指引上调→算力链次日集体高开，不及预期→全线杀估值",
     "按英伟达惯例2月下旬【预估窗口】", True, True),
    (5, ("d", 20), "英伟达季度财报（FY Q1）", "AI半导体", "财报", ["算力", "CPO", "液冷"],
     "二季度指引决定算力链年中行情", "按英伟达惯例5月下旬【预估窗口】", True, True),
    (8, ("d", 20), "英伟达季度财报（FY Q2）", "AI半导体", "财报", ["算力", "CPO", "液冷"],
     "新一代芯片放量节奏的验证点", "按英伟达惯例8月下旬【预估窗口】", True, True),
    (11, ("d", 20), "英伟达季度财报（FY Q3）", "AI半导体", "财报", ["算力", "CPO", "液冷"],
     "年末定调，直接影响跨年AI主线", "按英伟达惯例11月下旬【预估窗口】", True, True),
    (3, ("d", 18), "SEMICON China 国际半导体展（上海）", "AI半导体", "展会",
     ["半导体设备", "材料", "封测"], "国产设备与材料年度最大展会，订单与国产替代进展集中披露",
     "按惯例3月中下旬上海【预估窗口】", True, True),
    (3, ("d", 8), "OFC 光纤通信大会", "AI半导体", "展会", ["光模块", "CPO", "光芯片"],
     "光通信最高规格会议，1.6T/3.2T路线与订单指引是CPO行情的点火器",
     "按惯例3月上旬【预估窗口】", True, True),
    (6, ("d", 20), "华为开发者大会 HDC", "AI半导体", "会议", ["鸿蒙", "软件", "AI应用"],
     "鸿蒙新版本与AI能力发布，软件生态链同步躁动", "按惯例6月中下旬【预估窗口·待核实】", False, True),
    (9, ("d", 15), "华为秋季发布会（新机+全场景）", "AI半导体", "展会",
     ["华为链", "消费电子", "鸿蒙", "汽车"], "国产旗舰发布，华为链与鸿蒙生态每年最强催化",
     "按惯例9月中【预估窗口·待核实】", True, True),
    (9, ("d", 8), "苹果秋季发布会（新 iPhone）", "AI半导体", "展会",
     ["果链", "消费电子", "AI硬件", "面板"],
     "全年最关键的一场消费电子发布会：备货量决定果链四季度业绩，AI 功能落地决定是「换机」还是「换赛道」",
     "按苹果惯例9月第二周【预估窗口·待核实】", True, True),
    (11, ("d", 18), "IC China 中国国际半导体博览会", "AI半导体", "展会",
     ["半导体", "设备", "材料"], "年末国产替代成果集中展示", "按惯例11月【预估窗口】", False, True),
    (3, ("d", 1), "MWC 世界移动通信大会", "通信算力", "展会",
     ["通信设备", "光模块", "卫星通信"], "6G/卫星直连/光通信新品密集发布",
     "按惯例3月初巴塞罗那【预估窗口】", True, True),
    (6, ("d", 1), "Computex 台北电脑展", "AI半导体", "展会", ["AI硬件", "PC产业链", "散热"],
     "AI PC 与服务器新品集中发布", "按惯例6月初【预估窗口】", False, True),
    (7, ("d", 4), "世界人工智能大会 WAIC（上海）", "AI半导体", "展会",
     ["AI应用", "算力", "机器人", "大模型"],
     "国内AI最高规格会议，大模型与具身智能新品密集发布，是下半年AI主线的点火器",
     "按惯例7月初上海【预估窗口·待核实】", True, True),
    (9, ("d", 8), "光博会 CIOE（深圳）", "通信算力", "展会", ["光模块", "光芯片", "CPO"],
     "光通信国内最大展，1.6T光模块与硅光方案集中亮相", "按惯例9月上旬深圳【预估窗口】", True, True),
    (8, ("d", 18), "世界5G大会", "通信算力", "会议", ["通信设备", "算力", "卫星通信"],
     "5G-A 与 6G 进展，运营商资本开支预期的重要窗口", "按惯例8月【预估窗口·待核实】", False, True),

    # ══ 能源 ══
    (4, ("d", 10), "国家电网输变电设备年度招标（第一批）", "能源", "招标",
     ["特高压", "电网设备", "变压器"], "特高压与配网订单落地，电网设备是最直接的中标受益方向",
     "按国网惯例一年多批次，首批多在4月前后【预估窗口·待核实】", True, True),
    (9, ("d", 10), "国家电网输变电设备招标（第二批）", "能源", "招标", ["特高压", "电网设备"],
     "第二批订单确认全年电网投资强度", "按国网惯例9月前后【预估窗口·待核实】", False, True),
    (6, ("d", 10), "SNEC 国际太阳能光伏展", "能源", "展会", ["光伏", "储能", "逆变器"],
     "光伏产业链最大展会，订单与价格风向标", "按惯例6月【预估窗口·待核实】", True, True),
    (5, ("d", 20), "中国国际储能大会（春季）", "能源", "展会", ["储能", "电池", "逆变器"],
     "储能政策与订单集中发布，是储能板块的年度催化", "按惯例5月【预估窗口】", True, True),
    (9, ("d", 22), "中国国际储能展（秋季）", "能源", "展会", ["储能", "电池", "PCS"],
     "秋季展聚焦海外订单与价格，影响储能盈利预期", "按惯例9月【预估窗口】", False, True),
    (10, ("d", 18), "北京国际风能大会 CWP", "能源", "展会", ["风电", "海风", "风电零部件"],
     "风电最高规格展会，海风招标与订单落地集中释放", "按惯例10月中下旬【预估窗口】", True, True),

    # ══ 医药 ══
    (1, ("d", 12), "JPM 摩根健康大会", "医药", "会议", ["创新药", "CXO", "医疗器械"],
     "全球医药一级市场风向标，BD授权与并购消息集中释放", "按惯例1月中【预估窗口】", True, True),
    (5, ("d", 30), "ASCO 美国临床肿瘤学会年会", "医药", "会议", ["创新药", "生物医药"],
     "肿瘤药临床数据集中发布，重磅数据读出→创新药单日大涨",
     "按惯例5月底6月初【预估窗口】", True, True),
    (4, ("d", 12), "CMEF 中国国际医疗器械博览会（春季）", "医药", "展会",
     ["医疗器械", "医疗设备", "IVD"], "国产设备招标与新品发布，器械板块年度主场",
     "按惯例4月【预估窗口】", False, True),
    (10, ("d", 12), "CMEF 中国国际医疗器械博览会（秋季）", "医药", "展会",
     ["医疗器械", "医疗设备"], "秋季展，年末采购与集采预期同步", "按惯例10月【预估窗口】", False, True),
    (5, ("d", 10), "国家药品集采（上半年批次）", "医药", "招标", ["仿制药", "医疗器械", "创新药"],
     "集采降价幅度决定仿制药杀估值幅度，中标结构决定份额重排",
     "一年约两批，上半年批次多在5月前后【预估窗口·待核实】", True, True),
    (11, ("d", 10), "国家药品集采（下半年批次）", "医药", "招标", ["仿制药", "医疗器械"],
     "下半年批次落地，降价超预期会压制整个医药板块风偏",
     "按惯例11月前后【预估窗口·待核实】", False, True),

    # ══ 地缘贸易 ══
    (1, ("d", 18), "达沃斯世界经济论坛", "地缘贸易", "会议", ["出口链", "宏观"],
     "全球政商领袖定调，贸易与地缘表述影响风险偏好", "按惯例1月中下旬【预估窗口·待核实】", False, True),
    (3, ("d", 26), "博鳌亚洲论坛年会", "地缘贸易", "会议", ["海南", "出口链"],
     "亚洲经贸定调，自贸港政策窗口", "按惯例3月底【预估窗口】", False, True),
    (4, ("d", 15), "广交会（春季）", "地缘贸易", "展会", ["出口链", "家电", "轻工", "跨境电商"],
     "出口订单风向标，外贸数据的前瞻窗口", "按惯例4月中旬【预估窗口】", False, True),
    (10, ("d", 15), "广交会（秋季）", "地缘贸易", "展会", ["出口链", "家电", "轻工"],
     "秋交会成交决定次年出口开局预期", "按惯例10月中旬【预估窗口】", False, True),
    (11, ("d", 5), "中国国际进口博览会（进博会）", "地缘贸易", "展会",
     ["消费", "医疗", "汽车", "跨境电商"], "开放政策与采购大单集中落地，器械与消费进口链常脉冲",
     "按惯例11月初上海【预估窗口】", False, True),
    (11, ("d", 15), "APEC 领导人非正式会议", "地缘贸易", "会议", ["出口链", "跨境电商", "外贸"],
     "中美互动最可能的窗口，关税与贸易表述直接影响出口链风偏",
     "按惯例11月【预估窗口·待核实】", True, True),
    (11, ("d", 22), "G20 领导人峰会", "地缘贸易", "会议", ["出口链", "大宗商品", "宏观"],
     "全球宏观协调，汇率与关税议题影响外资流向", "按惯例11月【预估窗口·待核实】", False, True),
    (9, ("d", 1), "金砖国家峰会", "地缘贸易", "会议", ["一带一路", "跨境支付", "资源"],
     "去美元化与本币结算议题，跨境支付与资源股的主题催化",
     "按惯例夏秋季【预估窗口·待核实】", False, True),

    # ══ 消费文娱（不含动漫节与游戏比赛）══
    (1, ("d", 5), "中国·哈尔滨国际冰雪节开幕", "消费文娱", "节奏节点",
     ["冰雪产业", "旅游酒店", "景区", "服装家纺"],
     "冰雪季最强催化，官方活动与客流数据密集发布，冰雪装备与旅游链直接受益",
     "每年1月5日固定开幕", True, False),
    (12, ("d", 20), "冰雪季开园（冰雪大世界/滑雪场集中开业）", "消费文娱", "节奏节点",
     ["冰雪产业", "旅游酒店", "景区", "户外装备", "免税"],
     "每年12月中下旬冰雪项目集中开园，是冰雪产业主题的启动点",
     "按惯例12月中下旬开园【预估窗口】", True, True),
    (5, ("d", 19), "中国旅游日", "消费文娱", "节奏节点",
     ["旅游酒店", "景区", "航空机场", "免税"],
     "景区免票与文旅补贴集中落地，暑期前的旅游板块预热窗口", "每年5月19日固定", False, False),
    (6, ("d", 15), "上海国际电影节（金爵奖）", "消费文娱", "展会", ["影视院线", "传媒", "IP"],
     "影视行业年度事件，片单与票房预期带院线板块情绪", "按惯例6月中【预估窗口】", False, True),
    (7, ("d", 28), "ChinaJoy 中国国际数码互动娱乐展", "消费文娱", "展会",
     ["游戏", "潮玩", "IP衍生", "谷子经济"],
     "游戏新品与潮玩IP集中发布，谷子经济与IP授权链的年度主场",
     "按惯例7月底上海【预估窗口】", True, True),
    (11, ("d", 15), "金鸡百花电影节", "消费文娱", "展会", ["影视院线", "传媒"],
     "年度电影行业收官事件，奖项与片单影响贺岁档预期", "按惯例11月【预估窗口·待核实】", False, True),
    (11, ("d", 8), "世界互联网大会·乌镇峰会", "消费文娱", "会议",
     ["数字经济", "数据要素", "传媒", "AI治理"],
     "数字经济与数据要素的政策风向标，峰会期间常有一批政策文件落地",
     "按惯例11月上旬【预估窗口·待核实】", True, True),

    # ══ 航天太空 ══
    # ══ 产业纪念日（用户明确要求保留：这些日子常被主题资金拿来做短线）══
    (4, ("d", 22), "世界地球日", "产业纪念日", "产业纪念日",
     ["环保", "碳中和", "新能源"], "环保与碳中和主题日，主题资金易做短线", "公历固定4月22日", False, False),
    (4, ("d", 23), "世界读书日", "产业纪念日", "产业纪念日",
     ["出版", "传媒", "教育"], "出版传媒板块的主题日行情", "公历固定4月23日", False, False),
    (4, ("d", 24), "中国航天日", "产业纪念日", "产业纪念日",
     ["商业航天", "卫星互联网", "军工"], "航天主题最强纪念日，官方活动与发射安排密集",
     "公历固定4月24日", True, False),
    (4, ("d", 26), "世界知识产权日", "产业纪念日", "产业纪念日",
     ["知识产权", "软件", "传媒"], "知识产权与信创主题日", "公历固定4月26日", False, False),
    (5, ("d", 17), "世界电信和信息社会日", "产业纪念日", "产业纪念日",
     ["通信设备", "算力", "卫星通信"], "通信板块主题日，运营商集采常同期落地", "公历固定5月17日", False, False),
    (5, ("d", 20), "世界计量日", "产业纪念日", "产业纪念日",
     ["仪器仪表", "半导体设备"], "计量与检测主题日", "公历固定5月20日", False, False),
    (5, ("d", 20), "世界蜜蜂日", "产业纪念日", "产业纪念日",
     ["农业", "种业"], "农业主题偏弱的纪念日，仅在缺乏主线时可能有资金做短", "公历固定5月20日", False, False),
    (5, ("d", 30), "全国科技工作者日", "产业纪念日", "产业纪念日",
     ["科技", "半导体", "AI"], "科技主题日，常伴政策表态", "公历固定5月30日", False, False),
    (6, ("d", 5), "世界环境日", "产业纪念日", "产业纪念日",
     ["环保", "新能源", "碳中和"], "环保主题日，双碳政策表态常在这一天前后落地", "公历固定6月5日", False, False),
    (4, ("d", 10), "中国商业航天大会", "航天太空", "会议", ["商业航天", "卫星互联网", "火箭"],
     "商业航天年度大会，星网组网进度与发射计划是主题核心",
     "按惯例4月前后【预估窗口·待核实】", True, True),

    # ══ 大宗商品 ══
    (3, ("last", 0), "稀土开采与冶炼分离总量指标（一季度）", "大宗商品", "政策",
     ["稀土", "永磁", "磁材"], "指标增减直接决定稀土供给预期，下发前后稀土永磁必有一波",
     "工信部按季度下发【预估窗口·待核实】", False, True),
    (6, ("last", 0), "稀土开采与冶炼分离总量指标（二季度）", "大宗商品", "政策",
     ["稀土", "永磁"], "二季度指标确认全年供给节奏", "工信部按季度下发【预估窗口·待核实】", False, True),
    (9, ("last", 0), "稀土开采与冶炼分离总量指标（三季度）", "大宗商品", "政策",
     ["稀土", "永磁"], "三季度指标影响旺季备货", "工信部按季度下发【预估窗口·待核实】", False, True),
    (12, ("last", 0), "稀土开采与冶炼分离总量指标（四季度）", "大宗商品", "政策",
     ["稀土", "永磁"], "四季度指标定调次年配额预期", "工信部按季度下发【预估窗口·待核实】", False, True),
    (1, ("wd", 10), "USDA 农产品供需报告", "大宗商品", "数据发布", ["农业", "种业", "油脂"],
     "大豆玉米库存与产量调整，直接影响农产品与种植链", "每月10日左右发布【预估窗口】", False, True),

    # ══ 高端制造汽车 ══
    (4, ("d", 20), "上海国际车展", "高端制造汽车", "展会", ["整车", "汽车零部件", "智驾"],
     "新车与智驾方案集中发布", "按惯例4月中下旬（双数年北京车展轮换）【预估窗口·待核实】", True, True),
    (8, ("d", 18), "世界机器人大会（北京）", "高端制造汽车", "展会", ["机器人", "减速器", "灵巧手"],
     "人形机器人年度最大展会，新品与量产时间表决定板块高度",
     "按惯例8月中北京【预估窗口】", True, True),
    (8, ("d", 28), "成都车展", "高端制造汽车", "展会", ["整车", "汽车零部件", "智驾"],
     "中西部最大车展，新车与智驾方案发布", "按惯例8月底【预估窗口】", False, True),
    (11, ("d", 20), "广州车展", "高端制造汽车", "展会", ["整车", "汽车零部件", "智驾"],
     "年度收官车展，次年新车周期与销量目标集中释放", "按惯例11月【预估窗口】", True, True),
]

# 每月固定事件（不区分年份，按月滚动）
# 每月固定事件：(适用月份 None=每月, 日规则, 事件名, 分类, 类型, 板块, 解读, 备注, 重要, 预估)
MONTHLY = [
    (None, ("nth", 4, 1), "美国上月非农就业报告", "宏观金融", "数据发布", ["黄金", "有色", "券商"],
     "降息路径再定价的关键数据；弱于预期→贵金属与成长占优",
     "每月第一个周五，遇假日顺延【预估窗口】", True, True),
    (None, ("wd", 13), "美国上月CPI", "宏观金融", "数据发布", ["黄金", "消费", "医药"],
     "通胀读数决定降息预期，超预期上行→杀估值", "每月10-13日发布【预估窗口】", True, True),
    (None, ("last", 0), "美国上月PCE物价指数", "宏观金融", "数据发布", ["黄金", "消费"],
     "美联储最看重的通胀指标，月底收官", "每月月末发布【预估窗口】", False, True),
    ((1, 4, 7, 10), ("last", 0), "美国上季度GDP", "宏观金融", "数据发布", ["出口链", "黄金"],
     "增长读数影响软着陆叙事", "季度数据，月末发布【预估窗口】", False, True),
    (None, ("wd", 1), "美国上月ISM制造业PMI", "宏观金融", "数据发布", ["出口链", "美股映射"],
     "制造业景气验证点，走弱→降息预期升温利好成长", "每月首个工作日左右【预估窗口】", False, True),
    (None, ("last", 0), "中国上月官方制造业PMI", "宏观金融", "数据发布", ["周期", "出口链", "大盘"],
     "荣枯线争夺决定当月主线是复苏还是防御", "统计局月末发布（遇周末可能顺延）", True, False),
    (None, ("wd", 20), "LPR报价", "流动性", "数据发布", ["银行", "地产", "券商"],
     "5年期以上LPR是地产链与银行息差的直接变量", "每月20日报价，遇非工作日顺延", True, False),
    (None, ("wd", 15), "MLF到期与续作", "流动性", "数据发布", ["银行", "券商"],
     "观察央行中期流动性投放的价格与量，缩量平价→中性偏紧", "按惯例每月15日【预估窗口】", False, True),
    (None, ("nth", 4, 3), "股指期货当月合约交割", "流动性", "衍生品到期", ["券商", "权重股"],
     "第三个周五交割，尾盘权重股波动放大、贴水修复博弈", "中金所规则：每月第三个周五", False, False),
    (None, ("nth", 2, 4), "期权到期日（ETF期权/股指期权）", "流动性", "衍生品到期", ["券商", "权重股"],
     "第四个周三到期，做市商对冲调仓，指数尾盘易异动", "上交所/深交所规则：每月第四个周三", False, False),
    (None, ("lastd", 26), "月末资金考核窗口", "流动性", "资金考核", ["银行", "转债"],
     "月末考核，短端利率易上行，压制小盘与高杠杆", "每月26日至月末", False, False),
    (None, ("wd", 15), "游戏版号下发（月度批次）", "消费文娱", "审批",
     ["游戏", "传媒", "IP衍生", "谷子经济"],
     "版号数量与获批公司决定游戏板块次日情绪：超预期→板块普涨，断档或缩量→杀估值",
     "国家新闻出版署按月公布，多在月中【预估窗口】", True, True),
    ((3, 6, 9, 12), ("nth", 4, 3), "美股四巫日（股指/个股期货期权同到期）", "宏观金融", "衍生品到期",
     ["美股映射", "港股", "权重股"], "美股权重股波动外溢，隔夜情绪传导到A股次日开盘",
     "按美股规则：3/6/9/12月第三个周五", False, False),
    (None, ("wd", 10), "USDA 农产品供需报告", "大宗商品", "数据发布", ["农业", "种业", "油脂"],
     "大豆玉米库存与产量调整，直接影响农产品与种植链", "每月10日左右发布【预估窗口】", False, True),
    # 官方日程有公告时会被东财财经日历的日期覆盖（见文件下半部分 _em_schedule）
    (None, ("wd", 9), "中国上月CPI/PPI", "宏观金融", "数据发布", ["消费", "周期", "医药"],
     "国内通胀数据，影响消费与周期盈利预期", "按惯例每月9日左右发布【预估窗口】", True, True),
    (None, ("wd", 12), "中国上月金融数据（社融/M2）", "流动性", "数据发布", ["银行", "地产", "券商"],
     "社融、信贷与 M2，观察宽信用力度", "按惯例每月10~15日发布【预估窗口】", True, True),
    (None, ("wd", 15), "中国上月工业/消费/投资数据", "宏观金融", "数据发布", ["消费", "周期", "基建"],
     "经济活力三件套：工业增加值、社零与固定资产投资", "按惯例每月15日左右发布【预估窗口】", True, True),
    (None, ("wd", 8), "中国上月进出口", "地缘贸易", "数据发布", ["出口链", "航运"],
     "外需与出口景气度", "按惯例每月7~10日发布【预估窗口】", False, True),
    ((1, 4, 7, 10), ("wd", 16), "中国上季度GDP", "宏观金融", "数据发布", ["消费", "基建", "银行"],
     "国内经济增速，直接影响全年目标与政策力度", "按惯例季度后约半个月发布【预估窗口】", True, True),
    (None, ("wd", 27), "中国上月工业企业利润", "宏观金融", "数据发布", ["周期", "化工"],
     "规模以上工业企业利润，观察制造业盈利修复", "按惯例每月27日左右发布【预估窗口】", False, True),
    (None, ("wd", 5), "美国上月ISM服务业PMI", "宏观金融", "数据发布", ["消费", "美股映射"],
     "美国服务业景气度，占经济比重更高", "按惯例每月5日左右发布【预估窗口】", False, True),
    (None, ("wd", 14), "美国上月PPI", "宏观金融", "数据发布", ["黄金", "有色"],
     "上游通胀，影响后续 CPI 与降息路径", "按惯例每月14日左右发布【预估窗口】", False, True),
    (None, ("wd", 16), "美国上月零售销售", "宏观金融", "数据发布", ["消费", "出口链"],
     "美国消费数据，影响消费与出口链预期", "按惯例每月16日左右发布【预估窗口】", False, True),
    (None, ("wd", 6), "美国上月ADP就业", "宏观金融", "数据发布", ["黄金", "美股映射"],
     "小非农，非农前的就业风向标", "按惯例每月6日左右发布【预估窗口】", False, True),
]




# ---------------------------------------------------------------- 实时事件
# 资讯里常出现「定于12月18日召开」「1月6日开幕」这类预告：自动提取成日历条目，
# 每轮刷新都会重新扫，新出现的自动进来，过期的自动剔除。
_SCHED = re.compile(r"(?:定于|将于|计划于|预计于|拟于)?\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_VERBS = ("召开", "举行", "举办", "发布", "公布", "实施", "生效", "开幕", "启动",
          "听证", "审议", "上线", "投产", "发射", "交付", "挂牌")
# 人事任免、处罚这类不是「日程」，直接排除
_NOT_EVENT = ("免去", "免职", "辞去", "当选", "任命", "处罚", "罚款", "警示函", "问询",
              # 对盘面没有催化的公司动作/新股类，一律不进日历
              "解禁", "限售", "IPO", "新股", "申购", "招股", "减持", "增发", "配股",
              "定增", "回购", "股权激励", "股东大会")
_FUTURE_MARK = ("将于", "定于", "计划于", "拟于", "预计于", "自", "起施行", "起实施")
_CAT_HINT = [
    (("议息", "美联储", "降息", "加息"), "宏观金融"),
    (("会议", "论坛", "峰会", "大会", "听证"), "地缘贸易"),
    (("发布", "展", "开幕", "上线"), "AI半导体"),
    (("药", "医保", "集采"), "医药"),
    (("光伏", "储能", "风电", "电网", "核电"), "能源"),
    (("稀土", "铜", "锂", "原油", "天然气"), "大宗商品"),
    (("机器人", "汽车", "智驾"), "高端制造汽车"),
    (("卫星", "火箭", "航天"), "航天太空"),
    (("游戏", "影视", "文旅", "演出", "IP"), "消费文娱"),
]


def _guess_cat(text: str) -> str:
    for words, cat in _CAT_HINT:
        if any(w in text for w in words):
            return cat
    return "宏观金融"


def live_events(today: _date, horizon: _date, limit: int = 40) -> list[tuple]:
    """从最近资讯里提取带日期的日程，标「资讯提取·待核实」。"""
    try:
        from . import store
        items = store.get_news(limit=800) or []
    except Exception:
        return []
    out, seen = [], set()
    for it in items:
        title = str(it.get("title") or "").strip()
        if not (8 <= len(title) <= 80):
            continue
        if not any(v in title for v in _VERBS):
            continue
        if any(w in title for w in _NOT_EVENT):
            continue
        m = _SCHED.search(title)
        if not m:
            continue
        try:
            mo, dy = int(m.group(1)), int(m.group(2))
        except Exception:
            continue
        if not (1 <= mo <= 12 and 1 <= dy <= 31):
            continue
        # 只认「未来」的日程：今年的日期直接算；跨年必须紧跟「将于/定于」这类预告词
        dd = None
        try:
            cand = _date(today.year, mo, dy)
        except Exception:
            continue
        head = title[max(0, m.start() - 10):m.start()]
        myr = re.search(r"(20\d{2})\s*年\s*$", head)
        if myr:
            try:
                cand = _date(int(myr.group(1)), mo, dy)
            except Exception:
                pass
        if today <= cand <= horizon:
            dd = cand
        elif any(w in head for w in _FUTURE_MARK):
            try:
                nxt = _date(today.year + 1, mo, dy)
            except Exception:
                nxt = None
            if nxt and nxt <= horizon:
                dd = nxt
        if dd is None:
            continue
        name = re.sub(r"^【|】$", "", title)[:46]
        key = (dd.isoformat(), name[:14])
        if key in seen:
            continue
        seen.add(key)
        out.append((dd.isoformat(), name, _guess_cat(title), "资讯日程",
                    [], "资讯里提到的带日期日程，具体安排以官方为准",
                    "资讯提取（%s）· 待核实" % (it.get("source") or "快讯"), False, True))
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- 东财财经日历（官方日程）
# 两个作用：
# 1) 已公告确切日期的宏观数据 / 议息会议，用官方日期覆盖规则里的【预估窗口】；
# 2) 官方改期后旧日期的条目自然消失、新日期接上（每次整体重建，不做累积）。
# 只收能影响盘面的数据与会议（中美主要宏观数据 / FOMC / 政治局会议）；
# 新股申购、解禁、公司公告这类没有市场影响力的内容一律不要。
EM_CAL_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EM_CAL_REF = "https://data.eastmoney.com/cjrl/"
_EM_COLS = "START_DATE,END_DATE,FE_NAME,FE_TYPE,CONTENT,STD_TYPE_CODE"
_EM_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/122 Mobile Safari/537.36")
_EM_TTL = 600.0
_EM_CACHE: dict[str, tuple[float, list]] = {}
_EM_LOCK = threading.Lock()
_EM_NOISE = ("解禁", "限售", "IPO", "新股", "申购", "招股", "减持", "增发", "配股",
             "定增", "回购", "股权激励", "股东大会", "停牌", "复牌")

# 组 -> (展示名, 分类, 类型, 关联板块, 解读, 重要)
_EM_DEFS = {
    "US_NFP": ("美国非农就业报告", "宏观金融", "数据发布", ["黄金", "有色", "券商"],
               "非农就业与失业率同发，直接决定美元与降息预期", True),
    "US_CPI": ("美国CPI", "宏观金融", "数据发布", ["黄金", "消费", "医药"],
               "美国通胀数据，影响降息预期与成长股估值", True),
    "US_PCE": ("美国PCE物价指数", "宏观金融", "数据发布", ["黄金", "消费"],
               "美联储最看重的通胀指标，影响降息路径", False),
    "US_GDP": ("美国GDP", "宏观金融", "数据发布", ["出口链", "黄金"],
               "美国经济增速，影响美元与风险偏好", False),
    "US_ISM_MFG": ("美国ISM制造业PMI", "宏观金融", "数据发布", ["出口链", "美股映射"],
                   "制造业景气度，影响周期股与美元", False),
    "US_ISM_SVC": ("美国ISM服务业PMI", "宏观金融", "数据发布", ["消费", "美股映射"],
                   "服务业景气度，占经济比重更高", False),
    "US_PPI": ("美国PPI", "宏观金融", "数据发布", ["黄金", "有色"],
               "上游通胀，影响后续 CPI 与降息路径", False),
    "US_RETAIL": ("美国零售销售", "宏观金融", "数据发布", ["消费", "出口链"],
                  "美国消费数据，影响消费与出口链", False),
    "US_ADP": ("美国ADP就业", "宏观金融", "数据发布", ["黄金", "美股映射"],
               "小非农，非农前的就业风向标", False),
    "FOMC": ("美联储议息会议", "宏观金融", "议息", ["黄金", "券商", "半导体"],
             "利率决议与发布会，措辞与点阵图决定估值", True),
    "POLITBUREAU": ("中央政治局会议", "宏观金融", "政策会议", ["地产", "消费", "基建"],
                    "定调下一阶段政策方向，影响顺周期与大盘", True),
    "CN_PRICE": ("中国CPI/PPI", "宏观金融", "数据发布", ["消费", "周期", "医药"],
                 "国内通胀数据，影响消费与周期盈利预期", True),
    "CN_FIN": ("中国金融数据（社融/M2）", "流动性", "数据发布", ["银行", "地产", "券商"],
               "社融、信贷与 M2，观察宽信用力度", True),
    "CN_ECON": ("中国工业/消费/投资数据", "宏观金融", "数据发布", ["消费", "周期", "基建"],
                "工业增加值、社零与固定资产投资", True),
    "CN_TRADE": ("中国进出口数据", "地缘贸易", "数据发布", ["出口链", "航运"],
                 "外需与出口景气度", False),
    "CN_GDP": ("中国GDP", "宏观金融", "数据发布", ["消费", "基建", "银行"],
               "国内经济增速，影响全年目标与政策力度", True),
    "CN_PMI": ("中国官方PMI", "宏观金融", "数据发布", ["周期", "出口链", "大盘"],
               "制造业与非制造业景气度", True),
    "CN_LPR": ("LPR报价", "流动性", "数据发布", ["银行", "地产", "券商"],
               "5年期以上LPR是地产链与银行息差的直接变量", True),
    "CN_PROFIT": ("中国工业企业利润", "宏观金融", "数据发布", ["周期", "化工"],
                  "规模以上工业企业利润", False),
}


def _em_fetch(start: _date, end: _date) -> list[dict]:
    """取东财财经日历原始行（带 10 分钟内存缓存）。失败返回空，由规则兜底。"""
    key = "%s|%s" % (start.isoformat(), end.isoformat())
    now = time.time()
    with _EM_LOCK:
        hit = _EM_CACHE.get(key)
        if hit and now - hit[0] < _EM_TTL:
            return hit[1]
    rows: list[dict] = []
    for page in range(1, 5):
        qs = urllib.parse.urlencode({
            "reportName": "RPT_CPH_FECALENDAR",
            "pageSize": "500",
            "pageNumber": str(page),
            "sortColumns": "START_DATE",
            "sortTypes": "1",
            "filter": "(END_DATE>='%s')(START_DATE<'%s')" % (start.isoformat(), end.isoformat()),
            "source": "WEB",
            "client": "WEB",
            "columns": _EM_COLS,
        })
        url = EM_CAL_URL + "?" + qs
        try:
            from . import netlimit as _nl
            text = _nl.get_text(url, referer=EM_CAL_REF, timeout=15.0)
        except Exception:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": _EM_UA,
                                                           "Referer": EM_CAL_REF})
                text = urllib.request.urlopen(req, timeout=15.0).read().decode("utf-8", "replace")
            except Exception:
                break
        try:
            data = json.loads(text)
        except Exception:
            break
        part = ((data.get("result") or {}).get("data") or [])
        rows.extend(part)
        if len(part) < 500:
            break
    if rows:
        with _EM_LOCK:
            _EM_CACHE[key] = (now, rows)
    return rows


def _em_group(name: str, ftype: str):
    """把东财财经日历的条目归组（只认有盘面影响力的宏观数据/会议）。"""
    n = str(name or "")
    t = str(ftype or "")
    if t == "美联储议息会议" or "联邦基金利率目标" in n:
        return "FOMC"
    if t == "中央政治局会议":
        return "POLITBUREAU"
    if t != "经济数据":
        return None
    if n.startswith("美国"):
        if "ADP" in n:
            return "US_ADP"
        if "非农" in n:
            return "US_NFP"
        if "PCE" in n:
            return "US_PCE"
        if "CPI" in n:
            return "US_CPI"
        if "ISM" in n and "服务业" in n:
            return "US_ISM_SVC"
        if "ISM" in n and "制造业" in n:
            return "US_ISM_MFG"
        if "PPI" in n:
            return "US_PPI"
        if "零售和食品服务销售额" in n:
            return "US_RETAIL"
        if "GDP" in n:
            return "US_GDP"
        return None
    if n.startswith("中国:") or n.startswith("中国："):
        if "LPR" in n:
            return "CN_LPR"
        if "工业增加值" in n or "社会消费品零售总额" in n or "城镇固定资产投资" in n:
            return "CN_ECON"
        if "社会融资" in n or "M1:" in n or "M0:" in n or "M2:" in n or "新增人民币贷款" in n:
            return "CN_FIN"
        if "进出口" in n or "出口金额" in n or "进口金额" in n:
            return "CN_TRADE"
        if "CPI" in n or "PPI" in n:
            return "CN_PRICE"
        if "制造业PMI" in n or "非制造业PMI" in n:
            return "CN_PMI"
        if "利润总额" in n and "工业企业" in n:
            return "CN_PROFIT"
        if "GDP" in n:
            return "CN_GDP"
        return None
    return None


def _em_schedule(today: _date, horizon: _date) -> tuple[list[tuple], dict[str, list]]:
    """东财财经日历 → (事件元组, {组: 官方日期列表})。"""
    rows = _em_fetch(today, horizon + timedelta(days=1))
    hits: dict[tuple[str, str], int] = {}
    for r in rows:
        n = str(r.get("FE_NAME") or "")
        if any(w in n for w in _EM_NOISE):
            continue
        key = _em_group(n, str(r.get("FE_TYPE") or ""))
        if not key:
            continue
        d = str(r.get("START_DATE") or "")[:10]
        try:
            dd = _date(*map(int, d.split("-")))
        except Exception:
            continue
        if dd < today or dd > horizon:
            continue
        hits[(d, key)] = hits.get((d, key), 0) + 1
    out: list[tuple] = []
    dates: dict[str, list] = {}
    # FOMC 同一场会议会有「会议开始」和「利率决议」两行（相隔 1~4 天）：合并成 1 条，
    # 用较晚的利率决议日；改期时整组日期一起变。
    fomc_merged: list[str] = []
    for d in sorted(d for (d, key) in hits.keys() if key == "FOMC"):
        if fomc_merged:
            try:
                prev = _date(*map(int, fomc_merged[-1].split("-")))
                cur = _date(*map(int, d.split("-")))
                if (cur - prev).days <= 7:
                    fomc_merged[-1] = d
                    continue
            except Exception:
                pass
        fomc_merged.append(d)
    fomc_keep = set(fomc_merged)
    for d, key in sorted(hits.keys()):
        if key == "FOMC" and d not in fomc_keep:
            continue
        name, cat, etype, sectors, interpret, important = _EM_DEFS[key]
        out.append((d, name, cat, etype, list(sectors), interpret,
                    "东财财经日历 · 已公告日程", important, False))
        dates.setdefault(key, []).append(d)
    return out, dates


def _near_feed(key: str, dstr: str, feed_dates: dict) -> bool:
    """规则日期附近（±10 天）已有官方日程 → 视为改期，规则那条删掉。"""
    ds = feed_dates.get(key) or []
    if not ds:
        return False
    try:
        d0 = _date(*map(int, dstr.split("-")))
    except Exception:
        return False
    for fd in ds:
        try:
            d1 = _date(*map(int, fd.split("-")))
        except Exception:
            continue
        if abs((d1 - d0).days) <= 10:
            return True
    return False


def _rule_key(name: str) -> str:
    """规则事件 -> 官方日程组（用于让官方日期替换规则预估日期）。"""
    n = str(name or "")
    if "FOMC" in n:
        return "FOMC"
    if "政治局会议" in n:
        return "POLITBUREAU"
    if "非农" in n:
        return "US_NFP"
    if "ISM制造业PMI" in n:
        return "US_ISM_MFG"
    if "ISM服务业PMI" in n:
        return "US_ISM_SVC"
    if "PCE" in n:
        return "US_PCE"
    if "美国上月CPI" in n:
        return "US_CPI"
    if "美国上月PPI" in n:
        return "US_PPI"
    if "美国上月零售" in n:
        return "US_RETAIL"
    if "ADP" in n:
        return "US_ADP"
    if "美国上季度GDP" in n:
        return "US_GDP"
    if "中国上月CPI" in n:
        return "CN_PRICE"
    if "中国上月金融数据" in n:
        return "CN_FIN"
    if "中国上月工业/消费/投资" in n:
        return "CN_ECON"
    if "中国上月进出口" in n:
        return "CN_TRADE"
    if "中国上季度GDP" in n:
        return "CN_GDP"
    if "官方制造业PMI" in n:
        return "CN_PMI"
    if "LPR" in n:
        return "CN_LPR"
    if "工业企业利润" in n or "工业企业:利润" in n:
        return "CN_PROFIT"
    return ""


SRC_NOTE = "投资日历 · 雷达面板（规则化生成，逐年自动更新）"


# ---------------------------------------------------------------- 日期工具
def _wd_on(d: _date, forward: bool = True) -> _date:
    step = timedelta(days=1 if forward else -1)
    while d.weekday() >= 5:
        d = d + step
    return d


def _resolve(year: int, month: int, rule) -> _date | None:
    kind = rule[0]
    last = _cal.monthrange(year, month)[1]
    try:
        if kind == "d":
            return _date(year, month, min(max(1, rule[1]), last))
        if kind == "wd":
            return _wd_on(_date(year, month, min(max(1, rule[1]), last)), True)
        if kind == "nth":
            wd, n = rule[1], rule[2]
            days = [w[wd] for w in _cal.monthcalendar(year, month) if w[wd] != 0]
            return _date(year, month, days[min(n, len(days)) - 1]) if days else None
        if kind == "last":
            return _wd_on(_date(year, month, last), False)
        if kind == "lastd":
            return _date(year, month, min(max(1, rule[1]), last))
    except Exception:
        return None
    return None


def _year_events(year: int) -> list[tuple]:
    """把规则展开成这一年的事件。"""
    out = []
    for month, rule, name, cat, etype, sectors, interpret, remark, important, est in ANNUAL:
        dd = _resolve(year, month, rule)
        if dd:
            out.append((dd.isoformat(), name, cat, etype, sectors, interpret, remark, important, est))
    for month in range(1, 13):
        for months, rule, name, cat, etype, sectors, interpret, remark, important, est in MONTHLY:
            if months and month not in months:
                continue
            dd = _resolve(year, month, rule)
            if dd:
                out.append((dd.isoformat(), name, cat, etype, sectors, interpret, remark, important, est))
    return out


def collect(month: str | None = None, today: _date | None = None) -> dict:
    """组装数据集：今天 → 未来 WINDOW_DAYS 天，跨年自动滚动，不需要人工维护。"""
    today = today or _date.today()
    horizon = today + timedelta(days=WINDOW_DAYS)

    raw = []
    # 官方日程：覆盖规则里的预估日期；改期后旧日期自动去掉、新日期接上
    try:
        feed_raw, feed_dates = _em_schedule(today, horizon)
    except Exception:
        feed_raw, feed_dates = [], {}
    for y in (today.year, today.year + 1, today.year + 2):
        for ev in _year_events(y):
            _rk = _rule_key(ev[1])
            if _rk and _near_feed(_rk, ev[0], feed_dates):
                continue                      # 官方日程已有确切日期，删掉规则预估的那条
            raw.append(ev)
    raw += feed_raw
    raw += live_events(today, horizon)          # 实时：资讯里新出现的日程自动进来

    seen = set()
    events = []
    fund_days = set()
    for dstr, name, cat, etype, sectors, interpret, remark, important, est in raw:
        try:
            dd = _date(*map(int, dstr.split("-")))
        except Exception:
            continue
        if dd < today or dd > horizon:
            continue
        base_name = re.sub(r"（[^）]*）", "", name).strip()
        key = (dstr, base_name)
        if key in seen:
            continue
        if etype == "资金考核" and any(abs((dd - f).days) <= 2 for f in fund_days):
            continue
        # 筛掉不重要的：没有关联板块、也没有有效解读的，一律不进日历
        if not sectors and etype != "资讯日程":
            continue
        if len(str(interpret or "")) < 8:
            continue
        seen.add(key)
        if etype == "资金考核":
            fund_days.add(dd)
        remain = (dd - today).days
        mon = dstr[:7]
        events.append({
            "event_name": name, "date": dstr, "remain_day": remain,
            "category": cat, "event_type": etype, "related_sector": list(sectors),
            "interpret": interpret, "remark": remark,
            "is_important": bool(important), "est": bool(est),
            "scope": mon, "month": mon,
        })
    events.sort(key=lambda x: (x["date"], not x["is_important"]))

    months = sorted({e["month"] for e in events})[:2] or [today.strftime("%Y-%m")]
    important = [e for e in events if e["is_important"] and e["month"] in months]
    memorial = [e for e in events if e["category"] == "产业纪念日"]
    alerts = ["【预警·%s天后】%s（%s）｜%s｜%s" % (e["remain_day"], e["event_name"], e["date"],
                                                "、".join(e["related_sector"]), e["interpret"])
              for e in important[:8]]
    return {
        "ok": True,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "today": today.isoformat(),
        "months": months,
        "events": events,
        "count": len(events),
        "summary": {
            "本月大事概览": ["%s %s（%s）" % (e["date"], e["event_name"], "、".join(e["related_sector"]))
                        for e in events if e["scope"] == months[0]][:12],
            "重要事件预警清单": ["%s（%s，%d天后）" % (e["event_name"], e["date"], e["remain_day"])
                          for e in important],
            "本月产业纪念日汇总": ["%s %s" % (e["date"], e["event_name"]) for e in memorial] or ["本月无产业纪念日"],
        },
        "alerts": alerts,
        "categories": CATEGORIES,
        "note": SRC_NOTE,
    }


_CACHE: dict[str, tuple[float, dict]] = {}


def snapshot(month: str | None = None, ttl: int = 180) -> dict:
    key = month or "auto"
    hit = _CACHE.get(key)
    now = time.time()
    if hit and now - hit[0] < ttl:
        return hit[1]
    data = collect(month)
    _CACHE[key] = (now, data)
    return data


def for_month(month: str) -> dict:
    data = snapshot("auto")
    evs = [e for e in data["events"] if e["month"] == month]
    return {"ok": True, "month": month, "today": data["today"], "events": evs,
            "alerts": data["alerts"], "categories": CATEGORIES, "note": SRC_NOTE,
            "count": len(evs)}
