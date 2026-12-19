# 分析任务运行中消息 v1.1

## 现状和取舍

WebSocket 入队即回 injected，前端立即报“用户注入”。实际只有并行分析师持有 AgentMessageInbox，且只在回合间读取。成功提交、异常或最后一次取走消息以后来的内容可能一直等到任务清理。只按节点定位的旧计时器也可能误结算下一条发送。更重要的是，历史任务允许插入运行日文字，会破坏预测验证的时点约束。

本次保持开发服务单进程内的实名任务 WS 和独立工作线程。主控负责路由、调用循环、编排、历史隔离和状态验收。队列与事件归后端执行组，前端 store 和展示分开处理。仅对当前服务实际有收件箱且仍可投递的实时分析师开放。其他进程找不到对应活动任务时明确拒绝，不能假称送达。无需更换任务调度、旧事件 API 或数据库。

## 冻结契约

1. 执行器对普通节点显式 `event_sink.mark_running(key, accepts_messages=False)`。并行分析师仅在与 run_analyst 相同的判定确认非历史时开放，agent_start 的 payload 带 `accepts_messages: bool`。历史日期、显式 historical_mode 或分析师历史限制均不开放，run_analyst 不传 inbox。未携带能力标记的旧任务回放只读。
2. WS 上行 `user_message` 带 agent_key、text、message_id。ID 为当前发送的关联标识，1 到 64 个 ASCII 字母、数字、下划线或短横线。旧客户端省略时服务端分配。校验任务归属沿用现状。回执 `user_message_queued` 或 `user_message_rejected`，包含 task_id、agent_key、message_id，拒绝给 reason。queued 只说明入队，不表示模型已收到。服务 `enqueue_user_message(task_id,agent_key,text,message_id="")->bool` 只经活动 EventSink 的原子投递入口。
3. EventSink.mark_running(agent_key, *, accepts_messages=True) 保持旧的直接调用兼容，执行器显式指定。新增同步 `EventSink.try_enqueue_user_message(agent_key,text,message_id="")->bool`，与 `mark_completed(agent_key)->list[QueuedMessage]` 使用同一短锁保护状态与入队/最后取走，锁内不 await。mark_completed 先关闭入口再一次性取回未送达消息，重复调用返回空列表。MessageQueueManager 的入队、取出、清理跨线程互斥，QueuedMessage 末尾新增 message_id，enqueue 保留 priority 位置和旧签名，新增可选 message_id。AgentMessageInbox.drain_pending() 同步返回原始 QueuedMessage 列表，保留 drain 和 drain_async 兼容。
4. 运行中的消息只有加入本次模型会话上下文时才记 `user_message_injected`，payload 包含 text、message_id。支持首轮等待数据时的留言和原先的回合间留言。已提交、结束或失败时，不为迟到消息额外调用模型。执行器结束前为每条未加入的消息发 `user_message_dropped` 事件，payload 只含 message_id 与中文 reason，不回放未投递正文。旧事件原样可读。
5. 前端按 ID 管理回执、30 秒超时与待发送气泡，只允许当前任务已连接且运行中且显式可收的节点发送。排队时显示“已排队”，注入事件显示“已加入上下文”，未投递事件显示中文原因。拒绝、超时、断线不得留下永久发送中气泡。旧事件没有 ID 时保持回放，并兼容旧版即时回执，不能把旧回执当作已实际加入。不得让旧计时器结算新消息。
6. 验收用真实队列、多线程交错、隔离 MongoDB 事件、真实 WS 与模型任务、历史截止日期、桌面手机及历史事件回放。不能用固定响应充当推理。

## 晚接入与断线恢复（第二次冻结）

实测任务 8e569a37 的 market 节点已开始约 18 秒才打开详情页，首批事件还在缓冲，连接成功仍无节点且显示已完成。仅靠下一个事件触发 2 秒检查无法保证首条即时可见。

- 实际任务的 EventSink 对 agent_start、agent_end、user_message_injected、user_message_dropped 立即提交缓冲。通用 EventSink 默认批处理保持不变。经任务权限验证、已注册连接后的 connection_established 附加 lifecycle 数组，按 agent_key 各保留最新开始或结束事件，仅包含 task_id、seq、ts、agent_key、phase、event_type、payload（只保留 name 和 accepts_messages）。同一把锁保护，服务退出后快照为空，快照只用于显示，最终投递仍由执行器判断。
- 客户端先按 seq 恢复节点状态，不把快照塞进历史列表或改变翻页锚点。保留最新 500 条和向前翻页，连接建立后从服务端已读持久游标逐页补齐，增量每页 500 条，直到不足一页。不得使用流式片段或本地气泡序号充当持久游标。切换视图、重连、乱序及重复事件均不恢复失效的发送能力。实时空白显示等待启动或下一阶段，终态才显示完成。

- 补充处理普通事件的写入空档。任务在内存中保留最近至多 64 条尚未落库的非流式事件，连接注册后取快照，握手之后以 `agent_event` 加 `pending_replay=true` 逐条发给已通过归属检查的当前连接。与数据库、实时流的重叠按 seq 去重，不把缓冲帧当作重新开放投递或推进持久游标的依据。落库有界等待并清理，失败保留原有降级与告警行为，不承诺进程故障后的可靠投递。非法编号回执将 message_id 置为空字符串，不回显非法输入。

## 任务概览首屏补充契约

手机 375 像素宽晚接入时，分析师已启动，任务卡仍有两个 0%。概览查询已经读出进度，却在返回 task 前丢弃了这些字段。页面五秒后才首轮轮询。沿用同次权限验证得到的 status_info，把 progress_percentage、current_step、message、elapsed_time、error_message 作为可选字段加入概览的 task。首屏复用状态接口的解析规则，未知进度不伪装为 0%，旧服务没有这些字段时立即取一次状态，进度条只配一处可见百分比。终态优先；不同任务不复用上次百分比。

## 流式残片处理

复查发现 WS 断开时已排队消息会清理，流式正文与思考仍留在界面，等连接恢复后可能与下一次输出拼接。两者只有在本次连接内按节点和递增序号拼接，断线、停止或切换任务即清空。流式正文遇到较新的 llm_response 清除，思考遇到较新的 thinking 清除，两者遇到较新的 agent_end 均清除。实时、缓冲、生命周期及 REST 回放遵循相同终止规则。旧的终止事件不应清除更晚一轮输出，过期的片段不应复活。事件记录、消息投递和游标规则均保持。

## 验收与证据

在 Miniconda tradingagents 环境连接开发 MongoDB 隔离库和 Redis。模型使用验收服务接入的本机 Claude Code deepseek-flash。测试任务不写入业务库。以下操作以隔离服务的登录用户在正常页面上完成。

- 300750，任务 `9335b543-ed9f-4af5-85ed-e0d0f0ff65f8`，报告 `300750_20261219_122852`，40 条持久事件对应 40 个不同序号。实时增量会占序号，不要求相邻持久事件连续。[桌面发送](../research/screenshots/journey-submit-message-current-final-desktop.png)的市场留言先收到同 ID 排队回执，事件 7 加入上下文，8 为下一次请求。[手机晚接入](../research/screenshots/process-message-final-capital-mobile.png)从握手取到两个运行中节点，随后收到尚未落库的序号 3。短线资金留言在事件 19 加入，20 为下一次请求。历史请求内容有截断或仅保留计数，事件本身不能证明模型处理了完整文本。
- [中途断线](../research/screenshots/process-message-reconnect-final-capital-desktop.png)只重启此验收页面的代理。浏览器检测到两次打开、一次关闭，断开时禁止发送，重新握手后恢复。两次从 after_seq=7 追补均返回 200，两次收到待写入的序号 8，没有重复气泡。断开期间的状态查询发生预期的网络错误。结束后分别用[桌面](../research/screenshots/process-message-replay-final-desktop.png)和[手机](../research/screenshots/process-message-replay-final-capital-mobile.png)重开，各看到该节点一条已加入上下文的留言、100% 进度，不能继续发消息。资金流与龙虎榜上游当次未取到，未把缺数计作零。
- 旧服务[兼容检查](../research/screenshots/process-message-capital-readonly-pct-mobile.png)中，概览缺进度，页面未显示假 0%。概览在第 2249 毫秒返回，2250 毫秒即发状态请求，4303 毫秒只显示一处 73%。改后 000001 的[手机首屏](../research/screenshots/process-message-bank-capital-pct-mobile.png)在概览返回时已取得 15%，页面仅显示一处 15%，布局宽 375。对应的[桌面页](../research/screenshots/journey-submit-message-current-bank-retry-desktop.png)宽 1440。前一次单独的 000001 验收服务在数据预取中退出，未生成报告，原因未定。该孤任务已在专用测试库取消，复测使用新任务号。
- 复测 `ae30bec7-f47c-4216-959e-cccb25877983`，同一任务从手机给 short_term_capital 留言，从桌面给 market 留言。分别经事件 3 → 4 和 15 → 16 注入并开始请求。专用验收客户端在真实子进程返回后，按发送前的标准输入逐条统计 user 类消息中该端完整留言出现的次数。两端各自首轮结果均为 1 条匹配、共 3 条消息、退出码 0、is_error 为 false。后续回合保留已加入的上下文。该检查只证明发送给模型的输入包含留言，不评价模型是否按留言执行。

## 文档—代码对应表

| 设计 | 实现与复测入口 |
| --- | --- |
| 实时能力与历史边界 | `app/engine/orchestrator/agents.py` 的 is_historical_analyst、run_analyst，`workflow/executor.py` 的 _mark_running、_run_analyst 与执行结束清理 |
| 跨线程投递与未加入回收 | `app/llm/events.py` 的 EventSink.try_enqueue_user_message、mark_completed，`app/llm/message_queue.py` 的 MessageQueueManager、AgentMessageInbox.drain_pending，`app/llm/runner.py` 的 inject_pending |
| 握手、回执与回放 | `app/routers/analysis.py` 的任务 WS、_handle_task_ws_message，`app/services/analysis_events.py` 的 lifecycle_snapshot、pending_snapshot、enqueue_user_message，EventSink.flush |
| 连接、序号与显示 | `frontend/src/stores/analysisProcess.ts` 的 applyLifecycleSnapshot、catchUpFromRestCursor、sendAgentMessage，`analysisStream.ts` 的 AnalysisStreamAccumulator，`components/Analysis/ProcessPanel.vue`、`ChatTimeline/buildChatMessages.ts` 和 `ChatTimeline/UserMessage.vue` |
| 概览与首次进度 | `app/services/analysis/tasks.py` 的 get_task_overview、`frontend/src/api/analysis.ts` 的 TaskOverview 与 `views/Analysis/TaskDetail.vue` 的 readProgressPercentage、needsInitialStatus |
| 实测与回归 | 运行下列命令。MongoDB 和 Redis 选择隔离测试库，测试集不得同时共用测试库 |

```powershell
python -m pytest -q tests/llm/test_agent_message_delivery.py tests/integration/test_analysis_events.py tests/integration/test_analysis_events_paging.py tests/llm/test_runner_terminal_tool.py tests/engine/workflow/test_golden_equivalence.py tests/engine/workflow/test_submission_e2e.py tests/engine/test_tool_asof_isolation.py tests/engine/test_report_event_integrity.py tests/engine/test_index_tool_routing.py tests/llm/test_runner_max_turns.py tests/engine/workflow/test_nside_debate.py tests/engine/workflow/test_new_workflow_by_spec_only.py tests/routers/test_workflows_api.py tests/engine/workflow/test_stage_selection.py
python -m pytest -q tests/services/test_analysis_snapshot.py tests/services/test_report_ownership.py tests/integration/test_analysis_events.py tests/llm/test_agent_message_delivery.py
ruff check app tests scripts
lint-imports
Set-Location frontend
node --test tests/*.test.ts
npm run type-check
npx --no-install eslint . --ext .vue,.js,.jsx,.cjs,.mjs,.ts,.tsx,.cts,.mts
npm run build
```

第一组覆盖消息、翻页、工作流与兼容性，178 项通过。概览补充组另跑 28 项通过，两组有交集。加入流式残片回归后前端 97 项通过，类型、ESLint、构建通过。后端 ruff 通过，4 条导入契约通过。

## 影响与回退

消息 ID、能力开关、握手快照和进度都是增量字段。没有数据迁移，老任务仍可回放。回退时停止接收新任务，等运行中分析结束后一起回退前后端提交并刷新页面。强制中断进程会丢失队列或尚未落库的事件。当前不支持不同进程之间直接投递，服务端在找不到活动收件箱时返回拒绝。

## 问答审计记录回归

全仓运行时 `tests/services/chat/test_chat_service.py::test_record_audit_shape` 将文本为「问」的完成记录断言成 50 字的失败摘要。此测试验证保存字段，原来仅按 created_at 排序并按数组位置取值。`app/services/chat/chat_service.py::record_audit` 逐次记录 ISO 时间；在独立库用同一服务实际写入 120 对与 400 对记录，分别出现 2 对与 6 对时间戳相同，单独探针没有复现倒序。因此时间并列是基于现有证据的推断，未确认它是唯一原因。

只修改本项回归，按该用户和会话取完整记录，严格要求两条、状态各一个，按状态验证摘要、错误截断、模型和用量。既不依赖时间精度也不强加应用排序保证，不改变审计写入与配额。

`python -m pytest tests/services/chat tests/services/test_report_evidence_export.py -m "not ai" -q` 返回 `86 passed, 1 deselected in 16.28s`。含 AI 的同一组两次为 `1 failed, 86 passed`，失败项均为 `test_conversation_runner_ai.py::test_run_chat_turn_single_question_with_tools`，原生接口返回 AuthError 401，仍按真实失败记录。Ruff 与四个导入约束均通过。
