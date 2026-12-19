#!/usr/bin/env python3
"""
股票数据预获取和验证模块
用于在分析流程开始前验证股票是否存在，并预先获取和缓存必要的数据
"""

import re
import asyncio
from typing import Dict
from datetime import timedelta
from app.utils.time_utils import get_current_date, parse_date_aware

# 导入日志模块
import logging


logger = logging.getLogger(__name__)

# A 股代码的 2 位前缀白名单：覆盖全部 A 股板块（含北交所 920 段），A 股分析暂不
# 支持 ETF / 基金（5 开头）。与前端 frontend/src/utils/stockValidator.ts 的
# A_SHARE_PREFIXES 是同一份口径，增删时两边同步（tests/utils/test_stock_validator.py 钉住）
A_SHARE_PREFIXES = ("60", "68", "00", "30", "43", "83", "87", "92")


# ── 新架构同步辅助函数 ──────────────────────────────────────────────

def _get_stock_data_sync(market: str, symbol: str, start_date=None, end_date=None):
    """同步获取股票日线数据（基于 DataInterface）。"""
    try:
        import pandas as pd
        from app.data.core.interface import DataInterface
        from app.core.async_utils import run_async

        async def _read():
            di = DataInterface.get_instance()
            result = await di.read(market, "daily_quotes", symbol=symbol, start_date=start_date, end_date=end_date)
            data = result.get("data")
            if data and isinstance(data, list) and data:
                return pd.DataFrame(data).to_string()
            return None

        return run_async(_read())
    except Exception as e:
        logger.debug(f"获取股票名称失败: {e}")
        pass
    return None


class StockDataPreparationResult:
    """股票数据预获取结果类"""

    def __init__(self, is_valid: bool, stock_code: str, market_type: str = "",
                 stock_name: str = "", error_message: str = "", suggestion: str = "",
                 has_historical_data: bool = False, has_basic_info: bool = False,
                 data_period_days: int = 0, cache_status: str = ""):
        self.is_valid = is_valid
        self.stock_code = stock_code
        self.market_type = market_type
        self.stock_name = stock_name
        self.error_message = error_message
        self.suggestion = suggestion
        self.has_historical_data = has_historical_data
        self.has_basic_info = has_basic_info
        self.data_period_days = data_period_days
        self.cache_status = cache_status

    def to_dict(self) -> Dict:
        """转换为字典格式"""
        return {
            'is_valid': self.is_valid,
            'stock_code': self.stock_code,
            'market_type': self.market_type,
            'stock_name': self.stock_name,
            'error_message': self.error_message,
            'suggestion': self.suggestion,
            'has_historical_data': self.has_historical_data,
            'has_basic_info': self.has_basic_info,
            'data_period_days': self.data_period_days,
            'cache_status': self.cache_status
        }


# 保持向后兼容
StockValidationResult = StockDataPreparationResult


class StockDataPreparer:
    """股票数据预获取和验证器"""

    def __init__(self, default_period_days: int = 30):
        self.timeout_seconds = 15  # 数据获取超时时间
        self.default_period_days = default_period_days  # 默认历史数据时长（天）
    
    def prepare_stock_data(self, stock_code: str, market_type: str = "auto",
                          period_days: int = None, analysis_date: str = None) -> StockDataPreparationResult:
        """
        预获取和验证股票数据

        Args:
            stock_code: 股票代码
            market_type: 市场类型 ("A股", "港股", "美股", "auto")
            period_days: 历史数据时长（天），默认使用类初始化时的值
            analysis_date: 分析日期，默认为今天

        Returns:
            StockDataPreparationResult: 数据准备结果
        """
        if period_days is None:
            period_days = self.default_period_days

        if analysis_date is None:
            analysis_date = get_current_date()

        logger.info(f"📊 [数据准备] 开始准备股票数据: {stock_code} (市场: {market_type}, 时长: {period_days}天)")

        # 1. 基本格式验证
        format_result = self._validate_format(stock_code, market_type)
        if not format_result.is_valid:
            return format_result

        # 2. 自动检测市场类型
        if market_type == "auto":
            market_type = self._detect_market_type(stock_code)
            logger.debug(f"📊 [数据准备] 自动检测市场类型: {market_type}")

        # 3. 预获取数据并验证（同步入口桥接到统一异步核心）
        from app.core.async_utils import run_async

        return run_async(
            self._prepare_data_by_market_async(
                stock_code,
                market_type,
                period_days,
                analysis_date,
                auto_refresh=True,
                require_name=True,
            )
        )
    
    def _validate_format(self, stock_code: str, market_type: str) -> StockDataPreparationResult:
        """验证股票代码格式"""
        stock_code = stock_code.strip()
        
        if not stock_code:
            return StockDataPreparationResult(
                is_valid=False,
                stock_code=stock_code,
                error_message="股票代码不能为空",
                suggestion="请输入有效的股票代码"
            )

        if len(stock_code) > 10:
            return StockDataPreparationResult(
                is_valid=False,
                stock_code=stock_code,
                error_message="股票代码长度不能超过10个字符",
                suggestion="请检查股票代码格式"
            )
        
        # 根据市场类型验证格式
        if market_type == "A股":
            if not re.match(r'^\d{6}$', stock_code):
                return StockDataPreparationResult(
                    is_valid=False,
                    stock_code=stock_code,
                    market_type="A股",
                    error_message="A股代码格式错误，应为6位数字",
                    suggestion="请输入6位数字的A股代码，如：000001、600519"
                )
            if not stock_code.startswith(A_SHARE_PREFIXES):
                return StockDataPreparationResult(
                    is_valid=False,
                    stock_code=stock_code,
                    market_type="A股",
                    error_message="A股代码前缀不正确",
                    suggestion=f"支持：{'/'.join(A_SHARE_PREFIXES)}开头；暂不支持ETF/基金等5开头代码"
                )
        elif market_type == "港股":
            stock_code_upper = stock_code.upper()
            hk_format = re.match(r'^\d{4,5}\.HK$', stock_code_upper)
            digit_format = re.match(r'^\d{4,5}$', stock_code)

            if not (hk_format or digit_format):
                return StockDataPreparationResult(
                    is_valid=False,
                    stock_code=stock_code,
                    market_type="港股",
                    error_message="港股代码格式错误",
                    suggestion="请输入4-5位数字.HK格式（如：0700.HK）或4-5位数字（如：0700）"
                )
        elif market_type == "美股":
            if not re.match(r'^[A-Z]{1,5}$', stock_code.upper()):
                return StockDataPreparationResult(
                    is_valid=False,
                    stock_code=stock_code,
                    market_type="美股",
                    error_message="美股代码格式错误，应为1-5位字母",
                    suggestion="请输入1-5位字母的美股代码，如：AAPL、TSLA"
                )
        
        return StockDataPreparationResult(
            is_valid=True,
            stock_code=stock_code,
            market_type=market_type
        )
    
    def _detect_market_type(self, stock_code: str) -> str:
        """自动检测市场类型"""
        stock_code = stock_code.strip().upper()
        
        # A股：6位数字
        if re.match(r'^\d{6}$', stock_code):
            return "A股"
        
        # 港股：4-5位数字.HK 或 纯4-5位数字
        if re.match(r'^\d{4,5}\.HK$', stock_code) or re.match(r'^\d{4,5}$', stock_code):
            return "港股"
        
        # 美股：1-5位字母
        if re.match(r'^[A-Z]{1,5}$', stock_code):
            return "美股"
        
        return "未知"

    def _get_hk_network_limitation_suggestion(self) -> str:
        """获取港股网络限制的详细建议"""
        suggestions = [
            "🌐 港股数据获取受到网络API限制，这是常见的临时问题",
            "",
            "💡 解决方案：",
            "1. 等待5-10分钟后重试（API限制通常会自动解除）",
            "2. 检查网络连接是否稳定",
            "3. 如果是知名港股（如腾讯0700.HK、阿里9988.HK），代码格式通常正确",
            "4. 可以尝试使用其他时间段进行分析",
            "",
            "📋 常见港股代码格式：",
            "• 腾讯控股：0700.HK",
            "• 阿里巴巴：9988.HK",
            "• 美团：3690.HK",
            "• 小米集团：1810.HK",
            "",
            "⏰ 建议稍后重试，或联系技术支持获取帮助"
        ]
        return "\n".join(suggestions)

    def _extract_hk_stock_name(self, stock_info, stock_code: str) -> str:
        """从港股信息中提取股票名称，支持多种格式"""
        if not stock_info:
            return "未知"

        # 处理不同类型的返回值
        if isinstance(stock_info, dict):
            # 如果是字典，尝试从常见字段提取名称
            name_fields = ['name', 'longName', 'shortName', 'companyName', '公司名称', '股票名称']
            for field in name_fields:
                if field in stock_info and stock_info[field]:
                    name = str(stock_info[field]).strip()
                    if name and name != "未知":
                        return name

            # 如果字典包含有效信息但没有名称字段，使用股票代码
            if len(stock_info) > 0:
                return stock_code
            return "未知"

        # 转换为字符串处理
        stock_info_str = str(stock_info)

        # 方法1: 标准格式 "公司名称: XXX"
        if "公司名称:" in stock_info_str:
            lines = stock_info_str.split('\n')
            for line in lines:
                if "公司名称:" in line:
                    name = line.split(':')[1].strip()
                    if name and name != "未知":
                        return name

        # 方法2: Yahoo Finance格式检测
        # 日志显示: "✅ Yahoo Finance成功获取港股信息: 0700.HK -> TENCENT"
        if "Yahoo Finance成功获取港股信息" in stock_info_str:
            # 从日志中提取名称
            if " -> " in stock_info_str:
                parts = stock_info_str.split(" -> ")
                if len(parts) > 1:
                    name = parts[-1].strip()
                    if name and name != "未知":
                        return name

        # 方法3: 检查是否包含常见的公司名称关键词
        company_indicators = [
            "Limited", "Ltd", "Corporation", "Corp", "Inc", "Group",
            "Holdings", "Company", "Co", "集团", "控股", "有限公司"
        ]

        lines = stock_info_str.split('\n')
        for line in lines:
            line = line.strip()
            if any(indicator in line for indicator in company_indicators):
                # 尝试提取公司名称
                if ":" in line:
                    potential_name = line.split(':')[-1].strip()
                    if potential_name and len(potential_name) > 2:
                        return potential_name
                elif len(line) > 2 and len(line) < 100:  # 合理的公司名称长度
                    return line

        # 方法4: 如果信息看起来有效但无法解析名称，使用股票代码
        if len(stock_info_str) > 50 and "❌" not in stock_info_str:
            # 信息看起来有效，但无法解析名称，使用代码作为名称
            return stock_code

        return "未知"

    async def _prepare_data_by_market_async(
        self,
        stock_code: str,
        market_type: str,
        period_days: int,
        analysis_date: str,
        *,
        auto_refresh: bool = True,
        require_name: bool = False,
    ) -> StockDataPreparationResult:
        """按市场类型准备数据（统一异步入口；同步入口经 run_async 调用）。

        A 股走按分析日期的标准库读取；港美股沿用各自既有接入方式。
        """
        logger.debug(f"📊 [数据准备-异步] 开始为{market_type}股票{stock_code}准备数据")

        try:
            if market_type == "A股":
                return await self._prepare_china_stock_data_async(
                    stock_code,
                    period_days,
                    analysis_date,
                    auto_refresh=auto_refresh,
                    require_name=require_name,
                )
            elif market_type == "港股":
                return await asyncio.to_thread(self._prepare_hk_stock_data, stock_code, period_days, analysis_date)
            elif market_type == "美股":
                return await asyncio.to_thread(self._prepare_us_stock_data, stock_code, period_days, analysis_date)
            else:
                return StockDataPreparationResult(
                    is_valid=False,
                    stock_code=stock_code,
                    market_type=market_type,
                    error_message=f"不支持的市场类型: {market_type}",
                    suggestion="请选择支持的市场类型：A股、港股、美股"
                )
        except Exception as e:
            logger.error(f"❌ [数据准备-异步] 数据准备异常: {e}", exc_info=True)
            return StockDataPreparationResult(
                is_valid=False,
                stock_code=stock_code,
                market_type=market_type,
                error_message="数据准备过程中发生错误，请稍后重试",
                suggestion="请检查网络连接或稍后重试"
            )

    async def _prepare_china_stock_data_async(
        self,
        stock_code: str,
        period_days: int,
        analysis_date: str,
        *,
        auto_refresh: bool = True,
        require_name: bool = False,
    ) -> StockDataPreparationResult:
        """按分析日期从标准库校验 A 股并准备数据。

        日线读取带分析日期上下界与 as_of，历史日期不会读到之后才产生的行情；
        auto_refresh=True 时由 DataInterface.read 在库空时做一次按需补数。
        require_name=True 且非历史分析时仍要求基本信息里有股票名称（沿用同步入口约束）。
        """
        logger.info(f"📊 [A股数据-异步] 开始准备{stock_code}的数据 (时长: {period_days}天)")

        try:
            end_date = parse_date_aware(analysis_date, to_config_tz=False)
        except (TypeError, ValueError):
            logger.warning(f"⚠️ [A股数据] 分析日期格式非法: {analysis_date!r}")
            return StockDataPreparationResult(
                is_valid=False,
                stock_code=stock_code,
                market_type="A股",
                error_message="分析日期格式错误，应为 YYYY-MM-DD",
                suggestion="请检查分析日期格式",
            )

        end_date_str = end_date.strftime('%Y-%m-%d')
        from app.core.config import settings
        lookback_days = getattr(settings, 'MARKET_ANALYST_LOOKBACK_DAYS', 365)
        start_date_str = (end_date - timedelta(days=lookback_days)).strftime('%Y-%m-%d')
        historical = end_date_str < get_current_date()

        logger.debug(
            f"📅 [A股数据] 标准库读取范围: {start_date_str} 到 {end_date_str} "
            f"(as_of={end_date_str}, 历史={historical}, 补数={auto_refresh})"
        )

        has_historical_data = False
        has_basic_info = False
        stock_name = stock_code
        cache_status = ""

        from app.data.core.errors import DataUnavailableError
        from app.data.core.interface import DataInterface

        di = DataInterface.get_instance()

        # 1. 基本信息：历史读取按 as_of 冻结，缺名称不否决历史有效性
        try:
            info_result = await di.read(
                "CN", "basic_info", symbol=stock_code,
                as_of=end_date_str if historical else None,
            )
            info_doc = info_result.get("data")
            if isinstance(info_doc, list):
                info_doc = info_doc[0] if info_doc else None
        except DataUnavailableError:
            logger.warning(f"⚠️ [A股数据] 读取基本信息失败: {stock_code}", exc_info=True)
            info_doc = None
        except Exception:
            logger.warning(f"⚠️ [A股数据] 读取基本信息异常: {stock_code}", exc_info=True)
            info_doc = None

        raw_name = info_doc.get("name", "") if isinstance(info_doc, dict) else ""
        if (
            isinstance(raw_name, str)
            and raw_name
            and raw_name != "未知"
            and not raw_name.startswith(f"股票{stock_code}")
            and raw_name != stock_code
        ):
            stock_name = raw_name
            has_basic_info = True
            cache_status += "基本信息已缓存; "

        # 2. 日线：统一读取入口，带日期上下界与 as_of；仅空库时按需补数一次
        try:
            quotes_result = await di.read(
                "CN", "daily_quotes", symbol=stock_code,
                start_date=start_date_str, end_date=end_date_str,
                as_of=end_date_str,
                auto_refresh=auto_refresh,
                refresh_timeout=self.timeout_seconds,
            )
        except DataUnavailableError:
            logger.error(f"❌ [A股数据] 读取历史数据失败: {stock_code}", exc_info=True)
            return StockDataPreparationResult(
                is_valid=False,
                stock_code=stock_code,
                market_type="A股",
                stock_name=stock_name,
                has_basic_info=has_basic_info,
                error_message=f"数据源暂时不可用，无法获取股票 {stock_code} 的历史数据",
                suggestion="请稍后重试或检查数据源配置",
            )
        except Exception:
            logger.error(f"❌ [A股数据] 读取历史数据异常: {stock_code}", exc_info=True)
            return StockDataPreparationResult(
                is_valid=False,
                stock_code=stock_code,
                market_type="A股",
                stock_name=stock_name,
                has_basic_info=has_basic_info,
                error_message="数据读取失败，请稍后重试",
                suggestion="请检查数据源配置或稍后重试",
            )

        quotes_data = quotes_result.get("data")
        if not (isinstance(quotes_data, list) and quotes_data):
            refresh_info = quotes_result.get("refresh") or {}
            refresh_status = refresh_info.get("status") if isinstance(refresh_info, dict) else None
            refresh_error = refresh_info.get("error") if isinstance(refresh_info, dict) else None
            if refresh_error or refresh_status in ("failed", "timeout", "skipped"):
                logger.warning(
                    f"⚠️ [A股数据] 数据源补数失败: {stock_code} status={refresh_status} error={refresh_error}"
                )
                return StockDataPreparationResult(
                    is_valid=False,
                    stock_code=stock_code,
                    market_type="A股",
                    stock_name=stock_name,
                    has_basic_info=has_basic_info,
                    error_message=f"数据源暂时不可用，未能获取股票 {stock_code} 的历史数据",
                    suggestion="请稍后重试或检查数据源配置",
                )
            logger.warning(f"⚠️ [A股数据] 区间内无可用日线: {stock_code} ({start_date_str}~{end_date_str})")
            return StockDataPreparationResult(
                is_valid=False,
                stock_code=stock_code,
                market_type="A股",
                stock_name=stock_name,
                has_basic_info=has_basic_info,
                error_message=f"股票 {stock_code} 在 {start_date_str} 至 {end_date_str} 区间内没有可用的日线数据",
                suggestion="请确认股票代码与分析日期，或开启数据刷新后重试",
            )

        has_historical_data = True
        if quotes_result.get("auto_refreshed"):
            cache_status += "数据已补取; "
        cache_status += f"历史数据已缓存({len(quotes_data)}条); "

        # 3. 同步入口的非历史调用沿用原约束：必须有股票名称
        if require_name and not historical and not has_basic_info:
            logger.warning(f"⚠️ [A股数据] 非历史校验缺少股票名称: {stock_code}")
            return StockDataPreparationResult(
                is_valid=False,
                stock_code=stock_code,
                market_type="A股",
                stock_name=stock_name,
                has_basic_info=has_basic_info,
                has_historical_data=has_historical_data,
                error_message=f"无法获取股票 {stock_code} 的基本信息",
                suggestion="请检查股票代码是否正确，或确认该股票是否已上市",
            )

        logger.info(f"🎉 [A股数据-异步] 数据准备完成: {stock_code} - {stock_name}")
        return StockDataPreparationResult(
            is_valid=True,
            stock_code=stock_code,
            market_type="A股",
            stock_name=stock_name,
            has_historical_data=has_historical_data,
            has_basic_info=has_basic_info,
            data_period_days=lookback_days,
            cache_status=cache_status.rstrip('; '),
        )

    def _prepare_hk_stock_data(self, stock_code: str, period_days: int,
                              analysis_date: str) -> StockDataPreparationResult:
        """预获取港股数据"""
        logger.info(f"📊 [港股数据] 开始准备{stock_code}的数据 (时长: {period_days}天)")

        # 标准化港股代码格式
        if not stock_code.upper().endswith('.HK'):
            # 移除前导0，然后补齐到4位
            clean_code = stock_code.lstrip('0')
            if not clean_code:
                # 全零代码（如 "00000"），可能是无效输入
                logger.warning(f"⚠️ [港股数据] 疑似无效的全零代码: {stock_code}，保留原始值")
                clean_code = stock_code
            formatted_code = f"{clean_code.zfill(4)}.HK"
            logger.debug(f"🔍 [港股数据] 代码格式化: {stock_code} → {formatted_code}")
        else:
            formatted_code = stock_code.upper()

        # 计算日期范围
        end_date = parse_date_aware(analysis_date, to_config_tz=False)
        start_date = end_date - timedelta(days=period_days)  # ✅ aware - timedelta = aware
        start_date_str = start_date.strftime('%Y-%m-%d')
        end_date_str = end_date.strftime('%Y-%m-%d')

        logger.debug(f"📅 [港股数据] 日期范围: {start_date_str} → {end_date_str}")

        has_historical_data = False
        has_basic_info = False
        stock_name = "未知"
        cache_status = ""

        try:
            # 1. 获取基本信息
            logger.debug(f"📊 [港股数据] 获取{formatted_code}基本信息...")
            from app.data.core.interface import DataInterface

            hk_code = formatted_code.replace(".HK", "").zfill(4)

            async def _get_hk_info():
                di = DataInterface.get_instance()
                return await di.read("HK", "basic_info", symbol=hk_code)

            try:
                from app.core.async_utils import run_async
                info_result = run_async(_get_hk_info())
            except Exception:
                info_result = None

            info_doc = info_result.get("data") if info_result else None

            if info_doc:
                name = info_doc.get("name", "") if isinstance(info_doc, dict) else ""
                if name and name != "未知":
                    stock_name = name
                    has_basic_info = True
                    logger.info(f"✅ [港股数据] 基本信息获取成功: {formatted_code} - {stock_name}")
                    cache_status += "基本信息已缓存; "
                else:
                    logger.warning(f"⚠️ [港股数据] 基本信息无效: {formatted_code}")
                    return StockDataPreparationResult(
                        is_valid=False,
                        stock_code=formatted_code,
                        market_type="港股",
                        error_message=f"港股代码 {formatted_code} 不存在或信息无效",
                        suggestion="请检查港股代码是否正确，格式如：0700.HK"
                    )
            else:
                logger.warning(f"⚠️ [港股数据] 无法获取基本信息: {formatted_code}")
                return StockDataPreparationResult(
                    is_valid=False,
                    stock_code=formatted_code,
                    market_type="港股",
                    error_message=f"港股代码 {formatted_code} 可能不存在或数据源暂时不可用",
                    suggestion="请检查港股代码是否正确，格式如：0700.HK，或稍后重试"
                )

            # 2. 获取历史数据
            logger.debug(f"📊 [港股数据] 获取{formatted_code}历史数据 ({start_date_str} 到 {end_date_str})...")

            async def _get_hk_quotes():
                di = DataInterface.get_instance()
                return await di.read("HK", "daily_quotes", symbol=hk_code,
                                     start_date=start_date_str, end_date=end_date_str)

            try:
                from app.core.async_utils import run_async
                quotes_result = run_async(_get_hk_quotes())
            except Exception:
                quotes_result = None

            quotes_data = quotes_result.get("data") if quotes_result else None

            if quotes_data and isinstance(quotes_data, list) and len(quotes_data) > 0:
                has_historical_data = True
                logger.info(f"✅ [港股数据] 历史数据获取成功: {formatted_code} ({len(quotes_data)}条)")
                cache_status += f"历史数据已缓存({period_days}天); "
            else:
                logger.warning(f"⚠️ [港股数据] 无法获取历史数据: {formatted_code}")
                return StockDataPreparationResult(
                    is_valid=False,
                    stock_code=formatted_code,
                    market_type="港股",
                    stock_name=stock_name,
                    has_basic_info=has_basic_info,
                    error_message=f"无法获取港股 {formatted_code} 的历史数据",
                    suggestion="数据源可能暂时不可用，请稍后重试或联系技术支持"
                )

            # 3. 数据准备成功
            logger.info(f"🎉 [港股数据] 数据准备完成: {formatted_code} - {stock_name}")
            return StockDataPreparationResult(
                is_valid=True,
                stock_code=formatted_code,
                market_type="港股",
                stock_name=stock_name,
                has_historical_data=has_historical_data,
                has_basic_info=has_basic_info,
                data_period_days=period_days,
                cache_status=cache_status.rstrip('; ')
            )

        except Exception as e:
            logger.error(f"❌ [港股数据] 数据准备失败: {e}", exc_info=True)
            return StockDataPreparationResult(
                is_valid=False,
                stock_code=formatted_code,
                market_type="港股",
                stock_name=stock_name,
                has_basic_info=has_basic_info,
                has_historical_data=has_historical_data,
                error_message=f"数据准备失败: {str(e)}",
                suggestion="请检查网络连接或数据源配置"
            )

    def _prepare_us_stock_data(self, stock_code: str, period_days: int,
                              analysis_date: str) -> StockDataPreparationResult:
        """预获取美股数据"""
        logger.info(f"📊 [美股数据] 开始准备{stock_code}的数据 (时长: {period_days}天)")

        # 标准化美股代码格式
        formatted_code = stock_code.upper()

        # 计算日期范围
        end_date = parse_date_aware(analysis_date, to_config_tz=False)
        start_date = end_date - timedelta(days=period_days)  # ✅ aware - timedelta = aware
        start_date_str = start_date.strftime('%Y-%m-%d')
        end_date_str = end_date.strftime('%Y-%m-%d')

        logger.debug(f"📅 [美股数据] 日期范围: {start_date_str} → {end_date_str}")

        has_historical_data = False
        has_basic_info = False
        stock_name = formatted_code  # 美股通常使用代码作为名称
        cache_status = ""

        try:
            # 1. 获取历史数据（美股通常直接通过历史数据验证股票是否存在）
            logger.debug(f"📊 [美股数据] 获取{formatted_code}历史数据 ({start_date_str} 到 {end_date_str})...")

            # 通过新架构获取美股数据
            try:
                _stock_data = _get_stock_data_sync("US", formatted_code, start_date_str, end_date_str)
                historical_data = _stock_data
            except Exception as e:
                logger.debug(f"获取美股历史数据失败: {e}")
                historical_data = None

            if historical_data and "❌" not in historical_data and "错误" not in historical_data and "无法获取" not in historical_data:
                # 更宽松的数据有效性检查
                data_indicators = [
                    "开盘价", "收盘价", "最高价", "最低价", "成交量",
                    "Open", "Close", "High", "Low", "Volume",
                    "日期", "Date", "时间", "Time"
                ]

                has_valid_data = (
                    len(historical_data) > 50 and  # 降低长度要求
                    any(indicator in historical_data for indicator in data_indicators)
                )

                if has_valid_data:
                    has_historical_data = True
                    has_basic_info = True  # 美股通常不单独获取基本信息
                    logger.info(f"✅ [美股数据] 历史数据获取成功: {formatted_code} ({period_days}天)")
                    cache_status = f"历史数据已缓存({period_days}天)"

                    # 数据准备成功
                    logger.info(f"🎉 [美股数据] 数据准备完成: {formatted_code}")
                    return StockDataPreparationResult(
                        is_valid=True,
                        stock_code=formatted_code,
                        market_type="美股",
                        stock_name=stock_name,
                        has_historical_data=has_historical_data,
                        has_basic_info=has_basic_info,
                        data_period_days=period_days,
                        cache_status=cache_status
                    )
                else:
                    logger.warning(f"⚠️ [美股数据] 历史数据无效: {formatted_code}")
                    logger.debug(f"🔍 [美股数据] 数据内容预览: {historical_data[:200]}...")
                    return StockDataPreparationResult(
                        is_valid=False,
                        stock_code=formatted_code,
                        market_type="美股",
                        error_message=f"美股 {formatted_code} 的历史数据无效或不足",
                        suggestion="该股票可能为新上市股票或数据源暂时不可用，请稍后重试"
                    )
            else:
                logger.warning(f"⚠️ [美股数据] 无法获取历史数据: {formatted_code}")
                return StockDataPreparationResult(
                    is_valid=False,
                    stock_code=formatted_code,
                    market_type="美股",
                    error_message=f"美股代码 {formatted_code} 不存在或无法获取数据",
                    suggestion="请检查美股代码是否正确，如：AAPL、TSLA、MSFT"
                )

        except Exception as e:
            logger.error(f"❌ [美股数据] 数据准备失败: {e}", exc_info=True)
            return StockDataPreparationResult(
                is_valid=False,
                stock_code=formatted_code,
                market_type="美股",
                error_message=f"数据准备失败: {str(e)}",
                suggestion="请检查网络连接或数据源配置"
            )




# 全局数据准备器实例
_stock_preparer = None

def get_stock_preparer(default_period_days: int = 30) -> StockDataPreparer:
    """获取股票数据准备器实例（单例模式）"""
    global _stock_preparer
    if _stock_preparer is None:
        _stock_preparer = StockDataPreparer(default_period_days)
    return _stock_preparer


def prepare_stock_data(stock_code: str, market_type: str = "auto",
                      period_days: int = None, analysis_date: str = None) -> StockDataPreparationResult:
    """
    便捷函数：预获取和验证股票数据

    Args:
        stock_code: 股票代码
        market_type: 市场类型 ("A股", "港股", "美股", "auto")
        period_days: 历史数据时长（天），默认30天
        analysis_date: 分析日期，默认为今天

    Returns:
        StockDataPreparationResult: 数据准备结果
    """
    preparer = get_stock_preparer()
    return preparer.prepare_stock_data(stock_code, market_type, period_days, analysis_date)


def is_stock_data_ready(stock_code: str, market_type: str = "auto",
                       period_days: int = None, analysis_date: str = None) -> bool:
    """
    便捷函数：检查股票数据是否准备就绪

    Args:
        stock_code: 股票代码
        market_type: 市场类型 ("A股", "港股", "美股", "auto")
        period_days: 历史数据时长（天），默认30天
        analysis_date: 分析日期，默认为今天

    Returns:
        bool: 数据是否准备就绪
    """
    result = prepare_stock_data(stock_code, market_type, period_days, analysis_date)
    return result.is_valid


def get_stock_preparation_message(stock_code: str, market_type: str = "auto",
                                 period_days: int = None, analysis_date: str = None) -> str:
    """
    便捷函数：获取股票数据准备消息

    Args:
        stock_code: 股票代码
        market_type: 市场类型 ("A股", "港股", "美股", "auto")
        period_days: 历史数据时长（天），默认30天
        analysis_date: 分析日期，默认为今天

    Returns:
        str: 数据准备消息
    """
    result = prepare_stock_data(stock_code, market_type, period_days, analysis_date)

    if result.is_valid:
        return f"✅ 数据准备成功: {result.stock_code} ({result.market_type}) - {result.stock_name}\n📊 {result.cache_status}"
    else:
        return f"❌ 数据准备失败: {result.error_message}\n💡 建议: {result.suggestion}"


async def prepare_stock_data_async(
    stock_code: str,
    market_type: str = "auto",
    period_days: int = None,
    analysis_date: str = None,
    *,
    auto_refresh: bool = True,
) -> StockDataPreparationResult:
    """
    异步版本：预获取和验证股票数据

    🔥 专门用于 FastAPI 异步上下文，避免事件循环冲突

    Args:
        stock_code: 股票代码
        market_type: 市场类型 ("A股", "港股", "美股", "auto")
        period_days: 历史数据时长（天），默认30天
        analysis_date: 分析日期，默认为今天
        auto_refresh: 仅限关键字；A 股日线库空时是否允许按日期上界做一次按需补数

    Returns:
        StockDataPreparationResult: 数据准备结果
    """
    preparer = get_stock_preparer()

    # 使用异步版本的内部方法
    if period_days is None:
        period_days = preparer.default_period_days

    if analysis_date is None:
        analysis_date = get_current_date()

    logger.info(f"📊 [数据准备-异步] 开始准备股票数据: {stock_code} (市场: {market_type}, 时长: {period_days}天)")

    # 1. 基本格式验证（同步操作）
    format_result = preparer._validate_format(stock_code, market_type)
    if not format_result.is_valid:
        return format_result

    # 2. 自动检测市场类型
    if market_type == "auto":
        market_type = preparer._detect_market_type(stock_code)
        logger.debug(f"📊 [数据准备-异步] 自动检测市场类型: {market_type}")

    # 3. 预获取数据并验证（使用异步版本）
    return await preparer._prepare_data_by_market_async(
        stock_code,
        market_type,
        period_days,
        analysis_date,
        auto_refresh=auto_refresh,
        require_name=False,
    )


# 保持向后兼容的别名
StockValidator = StockDataPreparer
get_stock_validator = get_stock_preparer
validate_stock_exists = prepare_stock_data
is_stock_valid = is_stock_data_ready
get_stock_validation_message = get_stock_preparation_message
