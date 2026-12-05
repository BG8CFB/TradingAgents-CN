// 单股 / 批量同步可请求的历史深度上限（自然日）。
// 与后端 history_days 的入参校验上限一致（app/data/core/refresh_service.py 的
// HISTORY_DAYS_MAX_DAYS），后端调整时需同步此值。

export const SYNC_HISTORY_DAYS_MAX = 3650
