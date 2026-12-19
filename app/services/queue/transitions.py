"""单机 Redis 上的分析队列状态转换。任务归属和报告提交由 MongoDB 仲裁。

每段脚本只做有界的队列操作。动态任务和用户键沿用 qa:* 命名空间。
领取号每次重新生成，避免同一 worker 重领后接收上次运行的续期或确认。
"""

ENQUEUE = """
local task, ready, batch = KEYS[1], KEYS[2], KEYS[3]
local id, user, symbol, params, now, batch_id = unpack(ARGV)
if redis.call('EXISTS', task) == 1 then
    if redis.call('HGET', task, 'user') ~= user or redis.call('HGET', task, 'symbol') ~= symbol then
        return -1
    end
    return 0
end
redis.call('HSET', task, 'id', id, 'user', user, 'symbol', symbol, 'params', params,
           'status', 'queued', 'created_at', now, 'enqueued_at', now)
redis.call('LPUSH', ready, id)
if batch_id ~= '' then
    redis.call('HSET', task, 'batch_id', batch_id)
    redis.call('SADD', batch, id)
end
return 1
"""

DEQUEUE = """
local ready, processing = KEYS[1], KEYS[2]
local task_prefix, user_prefix, visibility_prefix, worker, lease, now, timeout, user_limit, total_limit = unpack(ARGV)
if redis.call('SCARD', processing) >= tonumber(total_limit) then return false end
-- 将满额用户的任务轮转至队尾，不在 Redis 主线程上无界扫描。
local count = math.min(redis.call('LLEN', ready), 128)
for i = 1, count do
    local id = redis.call('RPOP', ready)
    if not id then return false end
    local task = task_prefix .. id
    local status = redis.call('HGET', task, 'status')
    local user = redis.call('HGET', task, 'user')
    if status == 'queued' or status == 'pending' then
        if not user or user == '' then
            redis.call('HSET', task, 'status', 'failed', 'completed_at', now)
            redis.call('SADD', KEYS[3], id)
        elseif redis.call('SCARD', user_prefix .. user) >= tonumber(user_limit) then
            redis.call('LPUSH', ready, id)
        else
            redis.call('SADD', user_prefix .. user, id)
            redis.call('SADD', processing, id)
            redis.call('HSET', task, 'status', 'processing', 'worker_id', worker,
                       'started_at', now, 'lease_id', lease)
            local visibility = visibility_prefix .. id
            redis.call('HSET', visibility, 'task_id', id, 'worker_id', worker, 'lease_id', lease,
                       'timeout_at', tostring(tonumber(now) + tonumber(timeout)))
            redis.call('PERSIST', visibility)
            return id
        end
    elseif status ~= 'processing' and status ~= 'running' then
        if user then redis.call('SREM', user_prefix .. user, id) end
        redis.call('SREM', processing, id)
        redis.call('DEL', visibility_prefix .. id)
    end
end
return false
"""

RENEW = """
local task, visibility = KEYS[1], KEYS[2]
local lease, now, duration = unpack(ARGV)
if lease == '' or redis.call('HGET', task, 'status') ~= 'processing'
    or redis.call('HGET', task, 'lease_id') ~= lease
    or redis.call('HGET', visibility, 'lease_id') ~= lease
    or tonumber(redis.call('HGET', visibility, 'timeout_at') or '0') <= tonumber(now) then
    return 0
end
redis.call('HSET', visibility, 'timeout_at', tostring(tonumber(now) + tonumber(duration)))
return 1
"""

# 取消以持久任务为准。确认与过期处理必须核对本次领取号，过期还须再次检查截止时间。
RELEASE = """
local task, ready, processing, visibility, completed, failed, dead = unpack(KEYS)
local id, user_prefix, action, now, lease, retries, user_hint = unpack(ARGV)
local status = redis.call('HGET', task, 'status')
local active = {pending=true, queued=true, processing=true, running=true}
local running = status == 'processing' or status == 'running'
local function clear()
    local user = redis.call('HGET', task, 'user') or user_hint
    if user and user ~= '' then redis.call('SREM', user_prefix .. user, id) end
    redis.call('SREM', processing, id)
    redis.call('LREM', ready, 0, id)
    redis.call('DEL', visibility)
end
if not status or not active[status] then
    clear()
    return 0
end
if action == 'cancelled' then
    clear()
    redis.call('HSET', task, 'status', 'cancelled', 'cancelled_at', now)
    return 1
end
if action == 'manual_failure' then
    clear()
    redis.call('HSET', task, 'status', 'failed', 'completed_at', now)
    redis.call('SADD', failed, id)
    return 1
end
if not running or (redis.call('HGET', task, 'lease_id') or '') ~= lease then return 0 end
if action == 'expire' then
    local expires = tonumber(redis.call('HGET', visibility, 'timeout_at') or '0')
    if expires > tonumber(now) then return 0 end
    clear()
    local count = tonumber(redis.call('HGET', task, 'retry_count') or '0')
    if count >= tonumber(retries) then
        redis.call('HSET', task, 'status', 'dead_letter', 'dead_letter_at', now)
        redis.call('SADD', dead, id)
        return 2
    end
    redis.call('HSET', task, 'status', 'queued', 'worker_id', '', 'lease_id', '',
               'requeued_at', now, 'retry_count', tostring(count + 1))
    redis.call('RPUSH', ready, id)
    return 1
end
if action ~= 'completed' and action ~= 'failed' then return 0 end
clear()
redis.call('HSET', task, 'status', action, 'completed_at', now)
redis.call('SADD', action == 'completed' and completed or failed, id)
return 1
"""
