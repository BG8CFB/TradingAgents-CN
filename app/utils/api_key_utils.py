"""
API Key 处理工具函数

提供统一的 API Key 验证、缩略等功能。
API Key 仅从数据库读取，不再从环境变量读取。
"""

from typing import Optional


_PLACEHOLDER_EXACT_VALUES = {
    "***",
    "******",
    "xxx",
    "xxxxxx",
    "sk-xxx",
    "your-api-key",
    "your_api_key",
    "your key here",
    "your-key-here",
    "change-me",
    "changeme",
    "test",
    "null",
    "none",
}

_PLACEHOLDER_SUBSTRINGS = (
    "...",
    "your-",
    "your_",
    "placeholder",
    "replace-me",
    "replace_with",
    "<api",
    "[api",
)

# 掩码保留首尾各几位、中间用什么隔开
_MASK_EDGE_CHARS = 6
_MASK_SEPARATOR = "..."
# 不短于这个长度的密钥才生成掩码；更短的原样展示（首尾各 6 位已经盖住整个
# 密钥时，掩码一位都藏不住）
_TRUNCATED_KEY_MIN_LENGTH = 2 * _MASK_EDGE_CHARS + 1


def _normalize_api_key(api_key: Optional[str]) -> str:
    """标准化 API Key 输入。"""
    return (api_key or "").strip()


def is_placeholder_api_key(api_key: Optional[str]) -> bool:
    """判断是否为占位符、掩码值或截断后的展示值。"""
    normalized = _normalize_api_key(api_key)
    if not normalized:
        return False

    lowered = normalized.lower()
    if lowered in _PLACEHOLDER_EXACT_VALUES:
        return True

    return any(marker in lowered for marker in _PLACEHOLDER_SUBSTRINGS)


def is_valid_api_key(api_key: Optional[str]) -> bool:
    """
    判断 API Key 是否有效。

    这里不做厂商特定格式校验，只过滤空值、占位符和截断展示值。
    """
    normalized = _normalize_api_key(api_key)
    if not normalized:
        return False
    return not is_placeholder_api_key(normalized)


def truncate_api_key(api_key: Optional[str]) -> Optional[str]:
    """
    缩略 API Key，显示前6位和后6位

    示例：
        输入：'d1el869r01qghj41hahgd1el869r01qghj41hai0'
        输出：'d1el86...j41hai0'

    Args:
        api_key: 要缩略的 API Key

    Returns:
        str: 缩略后的 API Key，如果输入为空或长度不到 _TRUNCATED_KEY_MIN_LENGTH 则返回原值
    """
    normalized = _normalize_api_key(api_key)
    if not normalized or len(normalized) < _TRUNCATED_KEY_MIN_LENGTH:
        return normalized or api_key

    return f"{normalized[:_MASK_EDGE_CHARS]}{_MASK_SEPARATOR}{normalized[-_MASK_EDGE_CHARS:]}"


def is_truncated_api_key(api_key: Optional[str]) -> bool:
    """
    判断值是否已经是 truncate_api_key 的输出形态（再截断一次结果不变）。

    界面回显的密钥是掩码，用户没改密钥就保存时，提交回来的就是它。识别掩码
    走 truncate_api_key 本身，不另写一份「前 6 位 + ... + 后 6 位」的规则：
    回显格式一旦调整，两处对不上就会把回显的掩码当成新密钥落库。长度不到
    _TRUNCATED_KEY_MIN_LENGTH 的值截断后就是自身，不算掩码。

    Args:
        api_key: 待判定的值（带首尾空白也可以）

    Returns:
        bool: True 表示该值是掩码形态
    """
    normalized = _normalize_api_key(api_key)
    if not normalized or len(normalized) < _TRUNCATED_KEY_MIN_LENGTH:
        return False
    return truncate_api_key(normalized) == normalized


def should_skip_api_key_update(api_key: Optional[str]) -> bool:
    """
    判断是否应该跳过 API Key 的更新。

    规则：
    - `None` 或明显的占位符/截断值：跳过，避免覆盖数据库中的真实密钥
    - 空字符串：不跳过，表示用户显式清空密钥
    - 其他非空字符串：允许更新
    """
    if api_key is None:
        return True

    normalized = _normalize_api_key(api_key)
    if normalized == "":
        return False

    return is_placeholder_api_key(normalized)

