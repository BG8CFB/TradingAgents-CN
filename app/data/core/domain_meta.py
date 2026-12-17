"""数据域展示元数据 — 中文名称与业务描述的唯一后端来源。

看板与数据源配置接口把这里的 label / description 随域一起下发，
前端只渲染，避免新增数据域时页面出现英文域名或「暂无业务描述」。
新增数据域时必须同步登记；tests/data/test_domain_meta.py 校验能力矩阵
中的每个域（CN/HK/US）都有非空名称与描述。
"""

from typing import Dict, Iterable, List, Optional

DOMAIN_META: Dict[str, Dict[str, str]] = {
    "basic_info": {
        "label": "基础信息",
        "description": "构建本地标的池，存储股票代码、名称、行业及上市状态等底层基建信息。",
    },
    "trade_calendar": {
        "label": "交易日历",
        "description": "市场开闭市时间表，用于对齐时间序列和排除非交易日。",
    },
    "daily_quotes": {
        "label": "日K线",
        "description": "落地每日 OHLC、成交量等行情序列，是技术分析代理节点的核心输入。",
    },
    "index_quotes": {
        "label": "指数行情",
        "description": "基准指数（上证、深证、沪深300等）每日行情，用于相对强弱与超额收益对照。",
    },
    "daily_indicators": {
        "label": "每日指标",
        "description": "存储 PE、PB、换手率等估值指标，用于基本面筛股和流动性分析。",
    },
    "adj_factors": {
        "label": "复权因子",
        "description": "除权除息修复因子，保证收益率计算与长线趋势分析的准确性。",
    },
    "financial_data": {
        "label": "财务数据",
        "description": "定期财报资产负债、利润等三大表数据，支撑财务健康度排雷。",
    },
    "market_quotes": {
        "label": "实时行情",
        "description": "盘中实时快照数据缓存，提供当前最新盘口和现价。",
    },
    "news": {
        "label": "新闻",
        "description": "财经新闻与舆情文本数据，用于大模型情绪分析与事件驱动打分。",
    },
    "intraday_quotes": {
        "label": "分时行情",
        "description": "分时 Tick/分钟线数据，提供细粒度盘中走势，用于日内分析。",
    },
    "money_flow": {
        "label": "资金流向",
        "description": "个股及板块主力资金流向数据，用于判断资金动向与热点轮动。",
    },
    "margin_trading": {
        "label": "融资融券",
        "description": "融资融券余额及买卖数据，衡量市场杠杆与多空力量对比。",
    },
    "dragon_tiger": {
        "label": "龙虎榜",
        "description": "龙虎榜营业部买卖明细，用于跟踪游资与机构动向。",
    },
    "block_trade": {
        "label": "大宗交易",
        "description": "大宗交易记录，含成交价、量及买卖方席位信息。",
    },
    "corporate_actions": {
        "label": "公司行为",
        "description": "分红、配股等公司行为记录，用于追溯资本变动。",
    },
    "sector_quotes": {
        "label": "板块行情",
        "description": "行业与概念板块行情快照及成分涨跌，用于板块轮动与市场热点判断。",
    },
    "dividend": {
        "label": "分红送转",
        "description": "上市公司分红方案、除权除息日与每股派息记录，用于股息率与分红回报分析。",
    },
    "shareholder": {
        "label": "股东股本",
        "description": "十大股东、十大流通股东与股东户数等股本结构数据，用于筹码集中度分析。",
    },
    "research_reports": {
        "label": "研报评级",
        "description": "券商研究报告与投资评级、目标价记录，用于机构预期与一致预期跟踪。",
    },
    "announcements": {
        "label": "公司公告",
        "description": "交易所与公司披露的公告元数据（标题、日期、链接），用于事件线索与风险提示。",
    },
    "macro": {
        "label": "宏观指标",
        "description": "GDP、CPI、PPI、PMI 等宏观经济指标时间序列，用于宏观环境与政策周期判断。",
    },
    "concepts": {
        "label": "概念题材",
        "description": "概念板块列表及成分股映射，用于题材归属与热点板块分析。",
    },
    "trading_suspensions": {
        "label": "停复牌",
        "description": "每日停牌与复牌股票名单及停牌原因，用于交易可行性与流动性约束判断。",
    },
    "earnings_forecast": {
        "label": "业绩预告",
        "description": "上市公司业绩预告与快报（预增、预减、扭亏等），用于盈利拐点与风险预警。",
    },
    "factor_scores": {
        "label": "因子得分",
        "description": "按统一因子模型计算的个股综合得分（价值/成长/质量等风格），供多因子选股使用。",
    },
    "connect_status": {
        "label": "互联互通",
        "description": "互联互通额度使用情况，监控跨境资金通道状态。",
    },
    "southbound_holding": {
        "label": "南向持股",
        "description": "南向资金持股明细，反映内地投资者持仓变动。",
    },
    "pre_post_market": {
        "label": "盘前盘后",
        "description": "美股盘前盘后交易行情，追踪非常规时段价格波动。",
    },
}

_MISSING_LABEL = "未命名数据域"
_DEFAULT_DESCRIPTION = "该数据域提供相关的专业数据支撑。"


def get_domain_label(domain: str) -> str:
    """返回数据域中文名称；未登记域返回占位名而不是英文键。"""
    meta = DOMAIN_META.get(domain)
    return meta["label"] if meta else _MISSING_LABEL


def get_domain_description(domain: str) -> str:
    """返回数据域业务描述；未登记域返回通用描述。"""
    meta = DOMAIN_META.get(domain)
    return meta["description"] if meta else _DEFAULT_DESCRIPTION


def get_domain_meta(domain: str) -> Dict[str, str]:
    """返回单个域的 {label, description}。"""
    return {
        "label": get_domain_label(domain),
        "description": get_domain_description(domain),
    }


def get_domain_meta_map(domains: Optional[Iterable[str]] = None) -> Dict[str, Dict[str, str]]:
    """返回域 → {label, description} 映射；传入 domains 时仅返回这些域。"""
    keys: List[str] = list(domains) if domains is not None else list(DOMAIN_META.keys())
    return {domain: get_domain_meta(domain) for domain in keys}


def attach_domain_meta(items: List[Dict]) -> List[Dict]:
    """为健康条目附加 label / description（返回新列表，不改原对象）。"""
    enriched: List[Dict] = []
    for item in items:
        domain = item.get("domain", "")
        enriched.append({**item, **get_domain_meta(domain)})
    return enriched
