"""将五字段 Cron 的星期约定转换为 APScheduler 的星期名。"""

from apscheduler.triggers.cron import CronTrigger

_WEEKDAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


def _weekday(value: str) -> int:
    if value in _WEEKDAYS:
        return _WEEKDAYS.index(value)
    if value.isdigit() and 0 <= int(value) <= 7:
        return int(value)
    raise ValueError(f"无效的 Cron 星期: {value}")


def _weekday_names(field: str) -> str:
    """数字 0/7 均指周日。先按 Cron 的周日起点展开步长，再合并重复的星期。"""
    days = set()
    for item in field.lower().split(","):
        span, slash, step_text = item.partition("/")
        if slash and (not step_text.isdigit() or int(step_text) == 0):
            raise ValueError(f"无效的 Cron 星期步长: {item}")
        step = int(step_text) if slash else 1
        if span == "*":
            start, end = 0, 6
        else:
            left, dash, right = span.partition("-")
            start = _weekday(left)
            if dash:
                end = 7 if right == "sun" and start > 0 else _weekday(right)
            else:
                end = max(6, start) if slash else start
            if end < start:
                raise ValueError(f"无效的 Cron 星期区间: {span}")
        days.update(i % 7 for i in range(start, end + 1, step))
    return ",".join(_WEEKDAYS[i] for i in sorted(days))


def cron_trigger(expression: str, timezone: str) -> CronTrigger:
    """按指定时区生成五字段调度触发器，支持数字与英文星期。非法表达式抛出 ValueError。"""
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError("Cron 必须包含分、时、日、月、星期五个字段")
    if fields[-1] != "*":
        fields[-1] = _weekday_names(fields[-1])
    return CronTrigger.from_crontab(" ".join(fields), timezone=timezone)
