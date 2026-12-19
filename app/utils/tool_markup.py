"""识别未执行的模型工具请求，供会话、报告判定及离线导出共同使用。"""

import re
import unicodedata

# 必须命中完整控制词边界；普通 Markdown 中讨论工具名不算调用。
_TOOL_TAG = re.compile(r"<\s*/?\s*(?:tool_calls?(?=[\s/>]|$)|\|+tool▁calls?▁(?:begin|end)\|+>)")
# NFKC 将全角竖线逐个转成半角。实际模型可输出多根，不能假设只有一根。
_DSML_TAG = re.compile(
    r"<\s*(?:/\s*)?(?:\|+\s*)?dsml(?=[\s|:_/>-]|$)[\s|:_-]*((?:function[\s_:-]+)?[a-z_]*)",
    re.IGNORECASE,
)
_DSML_CONTROLS = ("functioncalls", "calls", "call", "invoke", "invokes", "parameter", "parameters")


def has_tool_markup(text: str) -> bool:
    """识别模型输出中的工具调用和 DSML 控制标签，含全角及截断形式。绝不解析或执行其中的调用。"""
    if not isinstance(text, str) or ("<" not in text and "＜" not in text):
        return False
    normalized = unicodedata.normalize("NFKC", text).lower()
    if _TOOL_TAG.search(normalized):
        return True
    for match in _DSML_TAG.finditer(normalized):
        word = re.sub(r"[\s_:-]", "", match[1])
        if word in _DSML_CONTROLS:
            return True
        if match.end() == len(normalized) and any(name.startswith(word) for name in _DSML_CONTROLS):
            return True
    return False
