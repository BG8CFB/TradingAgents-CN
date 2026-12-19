"""在证据生成和旧快照导出两端执行相同的文本限制，不解析任意对象。"""

import re

MAX_EXCERPT_CHARS = 1000

_UNSAFE_TEXT_RE = re.compile(
    r"(?i)(?:https?://|ftp://|www\.|password\s*[:=]|passwd\s*[:=]|api[_-]?key\s*[:=]"
    r"|secret\s*[:=]|authorization\s*[:=]|bearer\s+\S+|traceback \(most recent call last\)"
    r'|(?:token|cookie|credential|password|secret|authorization|api[_-]?key)["\x27]?\s*[:=]'
    r'|file "|exception:|获取失败)'
    r'|file://|<\s*/?[a-zA-Z][^>]*>|(?:^|\s)\w*(?:Error|Exception):|!\['
)


def is_unsafe_evidence_text(text: str) -> bool:
    """标识不应保留在本地数值证据里的链接、标记、凭据和错误上下文。"""
    return bool(_UNSAFE_TEXT_RE.search(text))
