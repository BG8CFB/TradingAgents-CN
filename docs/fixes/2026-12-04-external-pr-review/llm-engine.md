# 外部 PR 深度审核修复（L 组：LLM 引擎 / 编排工具层）

日期：2026-12-04 ｜ 基线：7bfc88bd (origin/main) ｜ 范围：`app/llm/**`、`app/engine/orchestrator/{agents,invoker}.py`、`app/engine/orchestrator/workflow/validator.py`、`app/engine/agents/**`、`app/engine/tools/**`、`config/seeds/agents.json`

术语速查（后文首次出现时不再解释）：

- **SSE（Server-Sent Events）**：服务器向客户端单向推送的事件流，MCP 的 http 传输用它收消息。
- **熔断器（circuit breaker）**：数据源连续失败后暂停访问一段时间的自我保护机制，期满后半开试探。
- **tool_call 配对**：OpenAI/Anthropic API 的硬约束——模型每发起一次工具调用（tool_use），紧邻位置必须有一条对应 id 的工具结果（tool_result），否则整个请求被 400 拒收。

---

## L1（高危）MCP 2.x 带请求头时传错了 HTTP 客户端类型

### L1 现象与证据

`app/llm/mcp/client.py:113-120`：`_connect_http` 在带 `headers` 时走 `except TypeError` 分支，`import httpx` 后把 `httpx.AsyncClient(headers=...)` 传给 SDK 的 `http_client=` 参数。

版本事实（本机 1.27.1 实测 + PyPI wheel 解包核对）：

| | mcp 1.27.1（本机 conda） | mcp 2.2.0 | mcp 2.3.0 |
| --- | --- | --- | --- |
| HTTP 底座 | `httpx` | `httpx2>=2.5.0` | `httpx2>=2.10.0` |
| 客户端入口名 | `streamablehttp_client` | `streamable_http_client` | 同左 |
| headers 参数 | 直接收 | **无**，改收 `http_client: httpx2.AsyncClient` | 同左 |
| `max_sse_event_size` | 无 | **无** | 有（默认 1MB） |
| `sse_client` | 直接收 headers | 直接收 headers | 直接收 headers |

`httpx2` 是独立发布的包，异常体系不继承 `httpx`（`httpx2.StreamError` / `httpx2.SSEError` 与 `httpx` 的同名异常互不兼容）。SDK 内部 `except (httpx2.StreamError, ...)` 接不住 `httpx` 客户端抛的异常。

后果（按源码推断，Docker 镜像装 2.x 时触发）：

1. 裸 `httpx.AsyncClient` 默认 5 秒超时（SDK 工厂默认 30s / 读 300s），SSE 流式读取会超时断连；
2. SDK 的异常处理分支全部失效（类型不符）；
3. `except TypeError` 包住了 `stack.enter_async_context(...)` 的整个握手过程——握手期间任何深处抛出的 `TypeError`（与 headers 无关）都会被误判成「SDK 不收 headers」，走错分支或二次失败。

### L1 根因

用「调用失败再换姿势」的异常试探代替「看签名再调用」的能力探测；且构造客户端时绕开了 SDK 自己的工厂，导致跨大版本（httpx → httpx2 换血）时类型与默认值双双漂移。

### L1 修法

连接入口统一为「先在局部栈里握手，成功后整体移交共享栈」，参数按已安装 SDK 的签名组装（`inspect.signature` 一次探测，不用 `except TypeError` 兜底）：

- 入口加载（`_load_streamable_http_client`）：优先新名 `streamable_http_client`，没有才退回旧名 `streamablehttp_client`。1.27.1 上新名的签名已是 `(url, http_client, terminate_on_close)`，与 2.x 同形——所以本机与 Docker 的带请求头场景走的是**同一分支**。
- 参数组装（`_streamable_http_kwargs`）：签名有 `headers` 参数就直传；只有 `http_client` 参数时用 SDK 自带工厂 `mcp.shared._httpx_utils.create_mcp_http_client(headers=...)` 构造（返回当前 SDK 期望的客户端类型并带推荐超时 30 秒 / 读 300 秒）；`max_sse_event_size` 参数不存在时打一条 WARNING（SSE 单事件上限维持 SDK 默认约 1MB）。
- 握手（`_adopt_after_handshake`）：stdio / http / sse 三种传输都先把传输上下文、会话放进局部 `AsyncExitStack`，`initialize()` 成功后才整体压入共享栈；失败立即回滚局部栈。此前是先压共享栈再握手，握手失败的半初始化上下文要等到 `close_all` 才释放——健康检查每 30 秒重连一次，单个坏 server 每天会累加数千个未关闭的连接。
- 取消语义（`MCPManager.connect`）：mcp 1.x 的传输层在连接被拒、401 这类握手失败时以 `asyncio.CancelledError` 上抛，它不是 `Exception` 的子类，会穿透所有 `except Exception`（启动预热在首个失败 server 处中断、健康检查循环静默退出）。现在握手期的 `CancelledError` 若不是任务真被取消（`task.cancelling()` 为 0），转成带 server 名的 `RuntimeError`；真取消原样放行。

另修一个连带缺口：`close_all` 对 `stack.aclose()` 增加容错——清理单个上下文失败时记 WARNING（含 exc_info）后继续，不让它炸掉进程退出路径。

否掉的做法：给 2.x 单独建 requirements 装进本机环境核对——任务纪律禁止；`try/except TypeError` 双跑——正是原病根，握手期任意 TypeError 都会误判。`sse_client` 在 1.x/2.x 都直接收 headers，`_connect_sse` 不需要改。

### L1 影响面

- 调用方：`MCPManager.connect` → http/streamable-http 类 MCP server 的全部工具发现与调用。stdio 路径零改动；sse 路径签名未变零改动。
- 本机（1.27.1）：带请求头的连接改经 SDK 工厂构造客户端（与 2.x 同一分支），新增一条 max_sse_event_size 的 WARNING。
- 单个 server 握手失败不再影响其余 server：启动预热（`startup()`）继续尝试下一个，健康检查循环不再静默退出。
- Docker（2.x）：带鉴权头的 MCP server 从「异常处理失效 + 5s 超时断连」恢复为 SDK 预期行为。

### L1 修复可能引入的新问题及对策

- `create_mcp_http_client` 来自 `mcp.shared._httpx_utils`（下划线私有模块）。风险：SDK 未来改名。对策：调用点收敛在一个函数内；本仓库 pyproject 钉死 `mcp>=2.0.0,<3.0.0`，升级时 CI 会暴露。
- 签名探测对「同时有 headers 和 http_client 的假想版本」选 headers 直传——与两个已知大版本的行为一致，无回归路径。
- 2.x 下工厂 client 进 AsyncExitStack：退出顺序为 transport 先关、client 后关（LIFO），与 SDK 自管时序等价。

### L1 测试

`tests/llm/test_mcp.py` 里与本项相关的 8 个用例：

- `test_streamable_http_kwargs_route_on_installed_sdk`（对本机安装的 SDK：kwargs 是签名参数集的子集，headers 与 http_client 二选一命中；http_client 分支断言的是工厂契约本身——headers 已烙入、超时 30 秒 / 读 300 秒，**不对 `httpx.AsyncClient` 做 isinstance 断言**：2.x 的工厂返回 `httpx2.AsyncClient`，与 `httpx` 的类没有继承关系）
- `test_streamable_http_kwargs_2x_signature_routes_to_http_client`（2.x 形状签名 → `http_client` 分支，真实 `create_mcp_http_client` 产物，headers 已烙入）
- `test_streamable_http_no_headers_keeps_sdk_default_client`（无 headers 不注入客户端）
- `test_http_headers_reach_server_and_tools_work`（integration：真实 uvicorn + FastMCP streamable-http server，ASGI 闸门校验 X-Test-Token，带 headers 连接 + 工具调用 `double(21) == "42.0"`）
- `test_http_without_headers_rejected_by_gate`（integration：无 headers 被闸门 401 拒绝——证明上例的 headers 真的上了网络）
- `test_failed_http_handshake_leaves_no_shared_stack_residue` / `test_failed_handshake_after_success_does_not_grow_stack`（握手失败后共享栈不残留上下文）
- `test_startup_continues_after_single_server_failure`（一个 server 连不上，`startup()` 继续预热其余 server）

运行：`PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_l REDIS_DB=1 DEBUG=true conda run -n tradingagents --no-capture-output python -m pytest tests/llm/test_mcp.py -q -p no:cacheprovider --timeout=240` → `12 passed, 1 skipped`（skip 为无 API key 的 ai 标记用例）。

### L1 遗留

- 2.x 路径的验证程度：本机 conda 是 mcp 1.27.1（httpx2 与现环境冲突，不安装）；独立评审用 uv 缓存里的 mcp 2.3.0 解包副本做过一次**只读重定向的真实执行**（未安装、未联网下载）：顶层固定导入均存在、`httpx2.AsyncClient` 有异步上下文协议、`create_mcp_http_client(headers=)` 签名与 1.x 一致、带 header 握手 → 发现工具 → 调用 → 关闭全链路通过。**mcp 2.2.0 没有执行过**。建议在 Docker 环境（mcp 2.x）对带鉴权头的 MCP server（如 tushare）做一次冒烟。
- `create_mcp_http_client` 位于 SDK 私有模块 `mcp.shared._httpx_utils`，调用已收敛在单函数内；mcp 大版本升级（<3.0.0 约束内的 minor）时若改名会在此处暴露，需跟进。

---

## L2 OpenAI 协议把串行的多轮工具调用并成一条 assistant 消息

### L2 现象与证据

`app/llm/protocols/openai_client.py:125-137`：`_to_api_messages` 归并 tool_use 时只检查 `api_messages[-1]` 是不是带 `tool_calls` 的 assistant。输入 `user → assistant[c1] → user[c1结果] → assistant[c2] → user[c2结果] → assistant[文本]` 时，处理到 c2 那步 `api_messages[-1]` 仍是上一条 assistant（c1 的结果还挂在 `pending_tools` 里没落地），于是 c2 被追加进同一条 assistant，产出 `assistant(tool_calls=[c1,c2])`——历史被改写成「模型看到 c1 结果之前就同时发起了 c1、c2」；后端跨轮复用 tool_call id 时同一条 assistant 里出现重复 id。

两个疑点核实结果（均属实，一并修）：

- **(a) system 双发**：`auto_compactor.py:139-141` 把 system 复制进压缩后历史首条（Role.SYSTEM），`runner.py:249` 每轮又传 `system=`。`openai_client._to_api_messages:110-111` 对 SYSTEM 消息无条件再 append 一条 → OpenAI 路径系统提示词发两遍。Anthropic 路径不受影响（`anthropic_client.py:122-123` 跳过 SYSTEM 走顶层字段）。全仓 `Role.SYSTEM` 的唯一产生源就是 compact（已 grep 确认）。
- **(b) ensure_pairing 从未生效**：`anthropic_client.py:119` 调用 `ensure_pairing(messages)` 但**丢弃了返回值**（该函数是纯函数，构造新列表返回），孤儿修复从未发生；OpenAI 路径则完全没调用。孤儿 tool_use / 未应答 tool_calls 会产出被两种 API 都拒收的载荷。

### L2 根因

主问题的根因是「pending tool 结果」与「assistant tool_use 归并」两个机制只做了单向协调（TextBlock 分支会 flush，ToolUseBlock 分支不会）——归并条件 `api_messages[-1].role == "assistant"` 在跨轮场景下天然误判。(a) 的根因是 compact 把 system 写进历史的设计与「runner 每轮传 system」重复。(b) 的根因是典型的纯函数调用漏接返回值。

### L2 修法

- 主问题：`ToolUseBlock` 分支在归并前先 `flush_tools()`——新 assistant 的 tool_use 之前必须把它上一轮的 tool 结果落地。修复后同一输入产出 `user, assistant[c1], tool c1, assistant[c2], tool c2, assistant`，每条 assistant(tool_calls) 紧跟自己的 tool 消息。
- (a)：`auto_compactor.compact()` 不再把 system 复制进压缩后历史（runner 后续轮次始终携带 `system=` 参数；历史里那份是纯冗余）。同步修正 `tests/llm/test_compact.py` 的对应断言。不在 openai_client 里做「跳过消息内 SYSTEM」的防御——唯一来源已消除，防御只会掩盖未来的双发回归。
- (b)：两个协议客户端都在 `_to_api_messages` 开头 `messages = ensure_pairing(messages)`（这次接住返回值）。

### L2 影响面

- 主问题：所有 OpenAI 兼容后端（vLLM/DeepSeek/Qwen/OpenRouter 等）的多轮工具对话历史。修复后发给后端的 payload 结构变化（assistant 消息数量变多），语义更正确；token 用量略增（每轮多一条 assistant 消息的包装开销）。
- (a)：压缩触发后的 OpenAI 请求 system 从两条变一条，省 token；Anthropic 无变化。
- (b)：修复的是「本应生效但没生效」的防御——正常会话（runner 产生的历史天然配对）零影响；异常历史（截断、注入）从被 API 400 拒收变为可自动修复：孤儿 `tool_use` 无论在消息列表末尾（runner 自己会产生的形态）还是中间（只可能来自外部传入的历史）都能修，合成的结果紧跟在孤儿所在的那条消息之后（见文末返工记录第 8 条）。

### L2 修复可能引入的新问题及对策

- 主问题：某些后端对「连续两条 assistant 消息」敏感（少数网关会合并或报错）。对策：这是 OpenAI 官方 API 明确允许的消息序列（多轮 tool use 的标准形态），主流网关（vLLM/DeepSeek/OpenRouter）均支持；且修复前的形态（一条 assistant 里跨轮重复 id）本身就是被拒收的载荷。
- (b)：`ensure_pairing` 给孤儿 tool_use 补合成 error 结果会追加一条 user 消息——对 Anthropic 是消息尾多一条 user（合法）；对 OpenAI 走 pending_tools 机制落成 tool 消息（合法）。
- (a)：压缩后事件流里 `messages` 少一条 SYSTEM 消息（回放/前端呈现无 system 冗余）。若未来有调用方依赖「压缩后历史自包含 system」，会暴露——目前无此调用方（runner 是 compact 结果的唯一消费者）。

### L2 测试

`tests/llm/test_tool_message_ordering.py` 新增 3 个用例：

- `test_serial_rounds_not_merged_into_one_assistant`（修复前失败：断言 c1/c2 分属两条 assistant 且各跟自己的 tool 消息；修复前输出 `assistant(tool_calls=[c1,c2])`）
- `test_orphan_tool_use_repaired_before_send`（孤儿 tool_use 补合成结果）
- `test_stale_tool_result_dropped_before_send`（无主 tool_result 剔除）

`tests/llm/test_compact.py::test_llm_compact_replaces_history` 断言更新为「压缩后历史仅 1 条 USER 摘要、不含 SYSTEM」（ai 标记，无 key 环境跳过）。

运行：`... conda run -n tradingagents --no-capture-output python -m pytest tests/llm/test_tool_message_ordering.py tests/llm/test_compact.py -q -p no:cacheprovider --timeout=180` → `7 passed, 1 skipped`。

### L2 遗留

- 连续两条 assistant 消息对个别非主流网关的兼容性未实测（OpenAI 官方语义允许；主流网关支持）。
- 跨轮重复 tool_call id 的根因在后端复用 id，本修复只保证载荷结构合法，不去重 id。

---

## L3 占位文案只区分了一种停止原因

### L3 现象与证据

`app/engine/orchestrator/agents.py:309-316`：空报告占位只对 `max_turns` 有专门文案，`max_tokens`（输出截断且恢复耗尽）、`stop_sequence`、`other`、`context_window_exceeded`（压缩后仍超窗）仍写「LLM 返回空响应」——把真实原因吞掉，与该修复的本意（文案反映真实原因）相反。且 `max_turns` 文案把内部参数值（最大工具轮数 12 这类配置数字）写进用户可见的报告正文。
同一处 `agents.py:324-331` 的 else 分支用 INFO 级「分析完成」记录了一次失败（空报告）。
其余节点全部无条件写「LLM 返回空响应」：`debaters/generic.py:157,307`、`stage_2/researcher_factory.py:270`、`stage_2/research_manager.py:129`、`stage_2/trader.py:126`、`stage_3/debator_factory.py:269`、`stage_3/risk_manager.py:136`。根因之一是 `invoker.py:106` 的 `run_agent_turn` 只返回 `final_text`，stop_reason 到不了节点层。

### L3 根因

停止原因（`RunResult.stop_reason`，字符串：max_turns / max_tokens / context_window_exceeded / end_turn / …）在 invoker 层被丢弃，节点层拿不到，只能写死一种文案。

### L3 修法

- `invoker.py`：`run_agent_turn` 拆出内部协程返回完整 `RunResult`（对外签名不变仍返回 str，reflector / signal_processor 等现有调用方零改动）；`run_node_turn` 返回值改为 `NodeTurnOutcome`（content / fields / source / stop_reason，前三个属性与原 Submission 同名，7 处调用方除新增 `.stop_reason` 用法外零改动）。附公共函数 `empty_response_reason(stop_reason) -> str`，映射为不含内部参数值的中文原因（「工具调用轮数达到上限」「输出长度达到上限被截断」「上下文长度超出模型上限」「模型未返回正文内容」）。
- `agents.py`：占位文案改用 `empty_response_reason(result.stop_reason)`，不写轮数数字；日志分支改为「空报告 → WARNING（含 stop_reason），有报告 → INFO 分析完成」。
- 其余 6 个文件的占位文案统一改用 `empty_response_reason(submission.stop_reason)`。

否掉的做法：给 `workflow/submission.py` 的 Submission 加 stop_reason 字段——该文件不在本组文件范围内；`NodeTurnOutcome` 属性同名保证调用方无感。

### L3 影响面

- 用户可见：空报告占位文案从单一「LLM 返回空响应」变为按真实停止原因区分，且不再泄漏内部配置数字。
- 日志：失败不再记成 INFO「分析完成」。
- 兼容：`run_agent_turn` 返回类型与语义不变；`run_node_turn` 返回对象属性访问兼容（无 isinstance/类型导入依赖，已核实全部调用方）。

### L3 修复可能引入的新问题及对策

- `stage_4/summary_agent.py` 的 docstring 提及旧文案「LLM 返回空响应」——仅文档性提及，无断言依赖；占位措辞变化对下游 signal 提取的影响：下游按「⚠️」前缀识别占位文本（summary_agent.py:40），新文案保持 ⚠️ 前缀不变。
- 新增映射覆盖不了的 stop_reason（如网关自定义值）落「模型未返回正文内容」兜底。

### L3 测试

新增 `tests/engine/test_node_turn_outcome.py` 5 个用例（手写 BaseLLMClient 真实子类驱动 invoker → run_conversation 完整会话循环，项目既有 RecordingLLM 模式）：

- `test_run_node_turn_exposes_max_turns_stop_reason`（修复前失败：invoker 只返回 final_text，节点拿不到 stop_reason；现断言 outcome.stop_reason == "max_turns" 且占位原因为「工具调用轮数达到上限」）
- `test_run_node_turn_exposes_end_turn_stop_reason`（空正文自然结束 → 「模型未返回正文内容」）
- `test_known_reasons_mapped` / `test_unknown_and_empty_fall_back` / `test_no_internal_config_values_leak`（映射表 + 未知值兜底 + 文案不含数字）

运行：`... python -m pytest tests/engine/test_node_turn_outcome.py -q -p no:cacheprovider --timeout=180` → `5 passed`。

### L3 遗留

- `workflow/submission.py` 的 `Submission` 不带 stop_reason（该文件不在本组范围）；`NodeTurnOutcome` 是 invoker 层的等价视图。维护者如愿意，可给 Submission 加一个带默认值的 `stop_reason` 字段并合并两者，调用方少一层转换。
- `stage_4/summary_agent`（summarizer）的空响应走 fields 解析降级路径，语义不同，未加占位分支。

---

## L4 预加载「错误载荷」判定是字符串启发式

### L4 现象与证据

`app/engine/orchestrator/agents.py:45-59`：`_looks_like_error_payload` 只看前 400 字符的 5 个关键字。漏判：`{"status": "no_data", ...}` 与纯文本「暂无新闻数据」被记成「预加载成功」。误判：多段概览工具（fundamentals 等）只有一段失败（含「请先同步」）时整包被记成错误载荷——顶层 `status` 其实是 `success`。
工具层已有权威信号：`app/engine/tools/common/tool_result.py` 的 `ToolResult` 定义了 `success / no_data / error` 三态，全部数据源工具的返回都是它的 JSON 序列化。

### L4 根因

判定函数写于三态规范落地之前，靠文案关键字猜状态，而不是读结构化字段；「no_data」这一态当时还不存在于判定目标里。

### L4 修法

改为 `_classify_preload_payload(text) -> "success" | "no_data" | "error"`：优先 `json.loads` 取 `status` 字段（权威）；非 JSON 载荷回退关键字启发式（保留 error 关键字、去掉「请先同步」以免误伤多段概览，补「暂无」类空数据文案）。顶层 status 为 success 时再看一眼内容：多段概览的**全部段落**都是「获取失败」段，就按 error 归类（组合工具的顶层 status 掩盖了整体不可用）。`build_tool_data` 的日志分三档：error → WARNING「错误载荷」；no_data → INFO「无数据」（无记录是业务常态，不是需要人关注的异常）；success → INFO。

### L4 影响面

只影响预加载日志级别与措辞（数据注入内容本身不变）。日志「成功/失败」口径与报告标注口径对齐。

### L4 修复可能引入的新问题及对策

- 非 JSON 载荷（理论上不存在，数据源工具全部走 `format_tool_result`）回退启发式可能漏新文案——对策：回退分支保持保守（宁可记 success 也不误报 error），主要判定路径是结构化的。

### L4 测试

重写 `tests/engine/test_preload_inject_and_payload.py`（函数更名 + 三态断言）6 个用例：

- `test_detects_no_data_payload`（修复前失败：`{"status": "no_data"}` 旧判定返回「非错误」即记成功）
- `test_multi_section_overview_with_one_failed_section_is_success`（修复前失败：段内含「请先同步」整包被误判错误载荷）
- `test_detects_status_error_payload` / `test_detects_compact_error_payload` / `test_real_data_is_success` / `test_plain_text_empty_marker_falls_back_to_no_data`
- `test_composite_all_sections_failed_is_error`（全部段落失败的组合视图按 error 归类）与两个「部分段落失败仍是 success」的反例

运行：`... python -m pytest tests/engine/test_preload_inject_and_payload.py -q -p no:cacheprovider --timeout=180`；与 `tests/llm/test_mcp.py`、`tests/engine/test_tool_layer_states.py`、`tests/llm/test_tool_message_ordering.py`、`tests/llm/test_retry_policies.py` 合跑 → `64 passed, 1 skipped`。

### L4 遗留

无（只影响日志级别与措辞，数据注入内容不变）。组合视图「全部段落失败时仍记预加载成功」的盲区已在评审返工中补上，见文末返工记录第 5 条。

---

## L5 工具层给不出「无记录 / 失败」的可区分信号

### L5 现象与证据

- `data_access.py:36-60`：`read_with_refresh` 把「读取抛异常」和「成功但 data 为空」都折叠成 `None`——下游无法区分，只能一律当失败。
- `china_market.py:190-193`：个股当日没上龙虎榜（正常无记录）返回 `DATA_FETCH_ERROR` → 报告写「接口调用失败」。`block_trade` 同。
- `news.py:195-198`：真失败也可能走到 `no_data`（`_fetch_news_data` 内部吞异常返回空表）→ 把故障写成事实。
- `market.py` / `fundamentals.py` / `capital_flow.py`：全部「无数据 → DATA_FETCH_ERROR（请先同步…）」。
- `agents.py:159`：预注入 header 仍要求「若数据显示暂无数据或获取失败，请在报告中标注 XX数据获取失败」，与种子提示词的新三态规则相反。
- `config/seeds/agents.json` 6 个 phase1 分析师：(a) 数据来源声明表只有 `[成功/失败]` 两态；(b) 「必须先尝试用 MCP 工具补充获取」没写次数上限，与同 header 的「无需再调用工具获取」相抵；(c) 龙虎榜措辞「该股当日无记录（数据未发布/未上榜）」原样贴进基本面/新闻/舆情；(d) 短线资金分析师的输出模板预置编造统计数字（「历史回测样本：1327次（含23例退市股），置信度95%」「次日上涨概率58%」等），模型会照抄；正文规则里还有「未来5日超额收益均值+4.7%」「牛市周期下次日上涨概率>62%」这类无回测支撑的编造断言。

### L5 根因

`DataInterface.read` 的契约本来就是「失败抛异常、成功返回 envelope（data 可空）」，但 `read_with_refresh` 把异常吞成 None，让契约里的可区分信号在工具层断掉；工具函数只好用 `DATA_FETCH_ERROR` 一把抓。种子提示词是两态时代的产物，模板数字是提示词作者手写的「示例」，没有任何回测数据支撑。

### L5 修法

- `data_access.py`：`read_with_refresh` 失败不再吞——记 WARNING 后 `raise`；「成功但无数据」仍返回 `None`。调用方三态化：异常 → `error_result`（接口故障，可换工具/参数）；`None`/空 → `no_data_result`（正常无记录，建议不要重试）；有数据 → `success_result`。
- 库空且补数没取回数据时同样上抛：数据层的补数失败不抛异常，结果在 envelope 的 `refresh.status` 里。`empty_read_failure` 读它——`failed`（数据源都失败）/ `timeout` / `skipped`（没拿到刷新锁）/ `refreshed`（补数写入成功但按原条件重读仍为空）都算取数失败并带原因；只有 `no_data` / `fresh`（所有源正常、上游确认无记录）才是「正常无记录」。
- 单一数据域工具（daily/minutes/index/indicators/dragon_tiger/block_trade/money_flow/margin/performance/basic_info）：上游确认无记录的空数据分支从 `error_result(DATA_FETCH_ERROR…)` 改为 `no_data_result`，文案注明查询窗口与「无记录属正常状态」。无 symbol 的全市场查询不触发补数，库空时无法区分「没有记录」与「尚未同步」，文案用中性说法（库中没有记录，可能尚未同步），不断言「正常状态」。资金流向 / 融资融券的市场级查询不再把伪代码 `"market"` 当股票代码传入（它会触发一次注定失败的按股补数）。
- `news._fetch_news_data`：去掉吞异常的 try/except，个股新闻读取失败沿调用链上抛为 `error_result`；市场快讯兜底（`_fetch_market_news`）保持失败降级为空（兜底失败写 no_data 可接受，主路径已把真实失败暴露）。
- 组合视图工具（fundamentals / sentiment / china_market overview）：部分段落失败时顶层保持 success（部分可用），段内失败文案区分「无记录」与「获取失败：原因」；全部段落失败时预加载日志按 error 归类（见 L4）。`sentiment` 的新闻段原先一失败就把顶层置为 error，已与另外两个工具统一成同一口径。
- `agents.py` header 改为三态口径：「无记录（status=no_data）如实写无记录；获取失败（status=error）才写 XX数据获取失败；组合视图顶层恒为 success，以段内文案为准」。
- 种子（脚本化改 JSON，6 个分析师的公共段 + 各自模板）：`[成功/失败]` → `[成功/无记录/失败]`；重要指令段改为按 status 三态表述（error→接口调用失败；no_data→无记录，不写失败）；「补充获取」加「最多 2 次」上限；无记录措辞去龙虎榜专属性（改「无相关记录（数据未发布或未收录）」）；短线资金分析师输出模板全部数字占位符化（`[X]次`/`[X]%`）；正文里的概率、收益、回撤、样本量断言全部删除或改为「须有真实回测支撑，无回测支撑时不得编造数值」，「历史回测验证」一节改为引用回测结论时的核对标准（清单见文末「提交前复审」返工记录第 2 条）。
- `validator.py` 新增 `validate_analyst_prompt(spec_dict)`：输出模板（代码块内）不得含具体统计值（「N次」「置信度N%」「概率N%」「样本N」模式，百分比含小数形态），返回错误列表。已接线进 `workflow/store.py` 的三个写入口（`replace_phase_agent_specs` / `save_agent_spec` / `upsert_agent_spec_from_seed`），不通过抛 `ValueError`、拒绝入库；两个保存路由把它映射成 HTTP 422 并把原因回给前端；种子注入循环（`seeder.sync_agent_specs`）遇到校验不过的种子条目时跳过它、保留库里的旧版本并记一条 ERROR，不让应用起不来。校验只看 roleDefinition 里 ``` 围栏代码块内的内容，正文规则里的阈值（如「涨幅>20%」）不受限。

### L5 影响面

- `read_with_refresh` 契约变化：14 个调用点逐一过检（评审返工时补上 `capital_flow.py` 两处曾把读取异常吞成 no_data 的内层 `except`）。异常上抛后模型收到的是「error + 原因」而不是「DATA_FETCH_ERROR（请先同步）」，语义更准；反过来，数据源故障时也不会再被写成「无记录，正常状态」。
- 提示词/种子变化经 seeder 的 builtin+hash 变更路径覆盖升级（无需手工迁移，非 builtin 不动）。
- 模型侧行为：无记录场景不再被怂恿重试与「补充获取」无限循环（有 2 次上限）。

### L5 修复可能引入的新问题及对策

- 上抛异常改变了 `read_with_refresh` 的对外契约——已逐一核对全部调用点（见修法），且预加载路径 `build_tool_data` 本就把工具异常转为「数据获取失败」注入文案（agents.py:144-146），不受影响。
- 种子提示词改动会让 hash 变化触发 DB 覆盖升级——预期行为（builtin 种子的标准升级路径）。
- 三态判定依赖工具返回的 status 字段——L4 的结构化分类消费同一信号，两处一致。

### L5 测试

`tests/engine/test_tool_layer_states.py` 28 个用例：

- integration（真实 MongoDB 独立测试库 + 生产同款 to_thread/run_async 桥链路，7 个）：`test_read_with_refresh_raises_on_unknown_domain`（修复前失败：异常被吞成 None）、`test_read_with_refresh_returns_none_when_no_data`、`test_read_with_refresh_raises_when_refresh_failed`（库空且补数失败 → 上抛带原因：数据层对不支持按需刷新的域固定回 failed，是确定性的失败触发器，不联网）、`test_stock_data_tool_reports_error_on_read_failure`，以及全市场龙虎榜 / 大宗 / 资金流向三个「库空 → no_data + 中性文案」用例。这些用例都不依赖外部数据源：无记录样本用不带 symbol 的查询或空日期窗口，不会触发真实补数。
- 读取异常不被吞（2 个）：`get_money_flow` / `get_margin_trade` 在读取异常时返回 `error` 且带 `error_code`（修复前被内层 `except` 吞成 no_data）。
- 纯函数：`TestEmptyReadFailure` 8 个（补数状态 → 失败原因的归因表）、`TestValidateAnalystPrompt` 5 个（含小数百分比、正文阈值不受限、仓库种子文件必须通过）、`TestFormatResult` 6 个（见 L6）。

`tests/engine/workflow/test_store.py::TestAnalystPromptValidationWiring` 6 个（真实库）：带编造统计值的条目经 `replace_phase_agent_specs` / `save_agent_spec` 被拒；phase 2 条目不受这项约束；合法条目照常写入并可读回；内置种子全部通过；种子注入循环遇到被拒条目时跳过它并继续。

运行：`PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_l REDIS_DB=1 DEBUG=true conda run -n tradingagents --no-capture-output python -m pytest tests/engine/test_tool_layer_states.py tests/engine/workflow/test_store.py tests/engine/workflow/test_seeder.py -q -p no:cacheprovider --timeout=240`。
种子改动：`git diff --stat -- config/seeds/agents.json` → `7 insertions(+), 7 deletions(-)`（6 个分析师 roleDefinition 行内变化，JSON 结构未动，经 builtin+hash 覆盖升级路径生效）。

### L5 遗留

- 个股路径的 no_data 依赖数据层补数状态的归因（`refresh.status` 为 `no_data` / `fresh`）。如果某个数据源在「请求成功但上游为空」时不抛 `EmptyResultError` 而是回一个空帧，数据层会记成 `fresh`，工具层照样回 no_data——这条路径上的口径取决于各源对空结果的分类（见 `data-sources.md` S6）。

---

## L6 工具结果格式化与预注入体量

### L6 现象与证据

`app/engine/tools/common/format.py`：`format_result` 对 DataFrame 全量出表（维护者决定不截断，保留）；但 NaN/None 以字面量 `"nan"`/`"None"` 进单元格；`symbol` / `data_source` / `market` / `updated_at` 等元数据列每行重复一遍（120 天日线 ≈ 80 行 × 15 列，其中 4 列是逐行重复的元数据）。`max_rows` 为死参数（兼容签名保留）。
`datasources/registry.py` 的 daily_quotes spec 不传 start_date → `market.py` 默认 120 自然日窗口 → 4 个分析师的预注入每天各带约 80 行全列表格。

### L6 根因

`str(item.get(h, ""))` 对缺失值不做规范化（设计时未考虑 pandas NaN 语义）；元数据列来自标准 schema 的中立字段要求（symbol/data_source 必须入库），格式化时未识别「全列同值」的退化情形。预注入体量是「默认窗口从 30 天放宽到 120 天」（修复 MA60 数据不足）的副作用——窗口放宽正确，但预注入没有同步瘦身。

### L6 修法

- `format.py`：单元格规范化（None / NaN / `pd.NaT` / `pd.NA` → 空串；`datetime64` 列经 `to_dict("records")` 后缺失值是 `pd.NaT`，不是 float NaN）；全表同值的元数据列（固定集合 symbol/data_source/market/updated_at）从表体提出为标题下的一行「**列名**: 值」说明（提出后无剩余列则不提出，保持表格形态）。不恢复行数截断。
- `market.py get_stock_data` 新增 `columns` 参数（默认 None 全列）：预注入投影所需列；DataFrame 先 `astype(object).where(notna, None)` 再序列化（消除 JSON 里的 `NaN` 字面量——json.dumps 的 allow_nan 产出的是非法 JSON，部分网关解析会炸）。
- `registry.py` daily_quotes spec 的 inject_args 加投影列：trade_date / open / high / low / close / pre_close / volume / amount / pct_chg / turnover_rate。`pre_close` 与 `turnover_rate` 是模板会引用的业务列（跳空缺口、换手率分析——短线资金分析师的模板要求「换手率分析」，header 又说无需再调用工具），不能随元数据一起裁掉。

### L6 影响面

- 预注入体量：80 行 × 15 列 → 80 行 × 10 列 + 1 行元数据说明，4 个分析师的每日常驻上下文显著缩小。
- `format_result` 输出形状变化（元数据列提出）：消费方只有 LLM（预注入文本）与测试断言，无代码解析依赖表格列位置。

### L6 修复可能引入的新问题及对策

- 元数据列提出后，模型看不到每行的 symbol——同一张表只会有一个 symbol（预注入按单股查询），无信息损失；若未来单表多 symbol，全列同值条件不满足会自动保留在表内。
- 投影列若与某市场 schema 不完全匹配（HK/US 列集差异）：投影按「存在的列」交集过滤，缺列不报错（HK/US 无 pct_chg 时该列静默缺失，模型按可得数据分析）。

### L6 测试

`tests/engine/test_tool_layer_states.py::TestFormatResult` 6 个用例：

- `test_nan_and_none_render_as_empty`（修复前失败：字面量 "nan"/"None" 出现在表格）
- `test_nat_and_pd_na_render_as_empty`（`datetime64` 列的缺失值不得输出字面量 `NaT` / `<NA>`）
- `test_constant_metadata_columns_hoisted`（修复前失败：symbol/data_source 逐行重复）
- `test_varying_metadata_column_stays_in_table`（多 symbol 混装时列保留，信息不丢）
- `test_all_metadata_columns_only_keeps_table`（全元数据退化场景保持表格）
- `test_daily_quotes_projection_keeps_template_columns`（投影列必须含换手率与昨收）

预注入投影：`registry.py` daily_quotes inject_args 带 10 列投影，`_resolve_inject_args` 新增 list 透传分支（`test_preload` 系测试回归通过）。daily_quotes 的预注入走 JSON 序列化（`_to_json_str`），不经过 `format_result`，所以没有「元数据说明」那一行。

### L6 遗留

- HK/US 市场 daily_quotes 列集与投影列的交集可能缺列（缺列静默降级为不投影该列，模型按可得数据分析）——设计取舍，非缺陷。
- intraday / market_quotes / daily_indicators 等 spec 未做投影（当前体量可控）；体量增长时可按同一模式扩展。

---

## L7 LLM 重试把确定性的 400 也重试

### L7 现象与证据

`app/llm/retry.py:37-42`：`_should_retry` 对所有 `LLMError` 返回 True。
映射链核实（两个协议客户端的 `_translate_error`）：400 参数错 → 无特殊分支命中 → `LLMError(msg, status_code=400)` → 被 `_should_retry` 判 True → 以 500ms 起的指数退避重试满 10 次，每次同参数重发、必然同样失败——一次参数错误最多拖 `0.5+1+2+…+60s ≈ 3 分钟` 才上抛。
另核实到同类问题：`ContextWindowExceededError` 继承 `LLMError` 也会被重试满 10 次，而 runner 有专门的 reactive compact 处理路径（`runner.py:282-292`），重试纯属浪费（超窗的历史同参重发只会原样超窗）。

### L7 根因

`_should_retry` 的判断维度只有「异常类型」，没有看 `status_code` 的确定性语义（4xx 客户端错误 = 同参重发无意义）；`ContextWindowExceededError` 落进了基类分支。

### L7 修法

`_should_retry` 增加两条前置否决：`ContextWindowExceededError` 不重试（交给 runner 的压缩路径）；`status_code` 为 4xx 且不是 429（限流，单独计数走 fallback）与 408（请求超时，服务器明确允许重试）的不重试。5xx / 无状态码（网络层）保持可重试。

超窗的识别：OpenAI 协议客户端除看结构化 `code == context_length_exceeded`，也认 vLLM 风格的 message 文案 `maximum context length`（vLLM 不带结构化 code，只在 message 里写「This model's maximum context length is … tokens. However, you requested …」；出处：vllm-project/vllm v0.10.1，`vllm/entrypoints/openai/serving_engine.py`）。

### L7 影响面

- 400/404/422 等参数类错误：从「重试 10 次后上抛」变为「立即上抛」，失败路径提速约 3 分钟。
- 超窗错误：直接触发 runner 的 reactive compact（而不是先空转 10 次重试）。覆盖 OpenAI 官方与 vLLM 两种文案；其它网关的自定义超窗文案未收录，会按普通 400 立即上抛。
- 429/408/5xx/网络错误/超时：行为不变。

### L7 修复可能引入的新问题及对策

- 少数网关用 400 包装「暂时性」错误（如偶发的上游过载返回 400）——这类网关不符合 HTTP 语义，且即便存在，10 次同参重试的命中率也趋近于零；立即失败让上层（fallback / 用户）更早看到真实错误。429 保持重试 + fallback 阈值计数，不受影响。

### L7 测试

新增 `tests/llm/test_retry_policies.py` 8 个用例（真实 with_retry + 计数闭包，无 mock）：

- `test_deterministic_4xx_not_retried` / `test_400_raises_immediately_without_retries`（修复前失败：400 被重试满上限）
- `test_context_window_exceeded_not_retried` / `test_context_window_exceeded_raises_immediately`（修复前失败：超窗空转 10 次重试）
- `test_auth_error_not_retried`（回归：原有行为不变）/ `test_rate_limit_and_timeout_still_retried` / `test_server_error_and_network_error_still_retried` / `test_500_retries_then_succeeds`

运行：`... python -m pytest tests/llm/test_retry_policies.py -q -p no:cacheprovider --timeout=180` → `9 passed`。

### L7 遗留

- 其它网关（如火山方舟）的超窗 400 文案没有收录：找不到可核对的出处，不凭印象加关键字。这类网关上超窗会按普通 400 立即上抛，而不是触发压缩。
- `tests/llm/test_tool_layer_states.py` 里有几个用例会留下「`DataInterface.read` 协程从未被 await」的告警：用例以自造的替身对象顶替 `DataInterface` 单例，替身返回的协程对象在异常分支里被丢弃。只是测试夹具的痕迹，不影响断言；重写该夹具时顺手消掉。

---

## 评审返工记录（第二轮）

第一轮修复完成后做了一次独立评审，查出 11 条「没修干净 / 新引入」的问题，逐条核实后返工。术语：**envelope**——`DataInterface.read` 的返回值，形如 `{"data", "freshness", "refresh", …}`，`refresh` 是这次读取触发的补数摘要；**补数**——库里没有某只股票某个域的数据时，读之前先去数据源取一次写进库。

### 1（高）数据源故障被写成「无记录，正常状态，不要重试」

- 现象：库里没有数据、补数又失败或超时（数据源故障、令牌失效、刷新超时）时，单一数据域的工具返回 `no_data`，而提示词要求 no_data 一律写「无记录」且不重试——模型把故障当成事实。第一轮修复前这里是 `error DATA_FETCH_ERROR`，属于回退。
- 根因：`read_with_refresh` 只看 `data` 是否为空。数据层的补数失败不抛异常，信号在 envelope 的 `refresh.status` 里，工具层没有消费它。
- 修法：新增 `empty_read_failure(refresh)`——`failed` / `timeout` / `skipped` / `refreshed`（补后仍为空）返回带原因的文本，`read_with_refresh` 据此上抛；`no_data` / `fresh` 才返回 None。无 symbol 的全市场查询不触发补数，保持 no_data 但改成中性文案。
- 影响 / 回归风险：新部署（库里普遍没数据）且数据源不通时，分析报告里会从「无记录」变成「数据获取失败：数据源补数失败 …」——这是要的结果。代价是这类情况下模型可能多试一个别的工具。
- 测试：`TestEmptyReadFailure` 8 个；integration `test_read_with_refresh_raises_when_refresh_failed`（用不支持按需刷新的 `index_quotes` 做确定性的失败触发器，不联网）。

### 2（中高）`capital_flow` 两处把读取异常吞成 no_data

- 现象：`get_money_flow` / `get_margin_trade` 的内层 `except Exception` 只记日志，读取异常落成 `no_data` 且 `error_code` 为空。
- 修法：删掉内层 try，异常交给外层既有的 `error_result(DATA_FETCH_ERROR)`；市场级查询不再把伪代码 `"market"` 当股票代码传入。
- 测试：`test_money_flow_read_failure_returns_error` / `test_margin_trade_read_failure_returns_error`。

### 3（中）L1 新增测试在项目目标 SDK（mcp 2.x）上必然失败

- 现象：`assert isinstance(client, httpx.AsyncClient)`——2.x 的工厂返回 `httpx2.AsyncClient`，与 `httpx` 的类没有继承关系，CI（装 2.x）必失败；本机 1.27.1 走的是 headers 直传分支，断言被跳过，所以本机是绿的。
- 修法：断言改为比对工厂契约（headers 已烙入、超时 30 秒 / 读 300 秒）；入口加载优先新名 `streamable_http_client`，本机也走 `http_client` 分支。
- 测试：`test_mcp.py` 12 passed, 1 skipped。

### 4（中）握手失败残留上下文；1.x 下 `CancelledError` 穿透

- 现象：握手前就把 client 压进共享栈，失败不回滚——单个坏 server 经健康检查每 30 秒重连一次，每天累加数千个未关闭的连接。mcp 1.x 下握手失败以 `CancelledError` 上抛，穿透所有 `except Exception`：启动预热在首个失败 server 处中断、健康检查循环静默退出、分析任务被取消。
- 修法：见 L1 修法的「握手」与「取消语义」两条。`startup()` 增加可选的 `configs` 入参，供测试与按需预热复用同一个循环。
- 测试：`test_failed_http_handshake_leaves_no_shared_stack_residue`、`test_failed_handshake_after_success_does_not_grow_stack`、`test_startup_continues_after_single_server_failure`（真实回环 server，握手失败后统计共享栈里的回调数）。

### 5（中低）组合视图是三态盲区

- 现象：`fundamentals` 各段全部「获取失败」时顶层仍是 success，日志记「预加载成功」；header 说「status=error 才写获取失败」，段内文本却写「获取失败：…」，模型收到互相矛盾的指令。`sentiment` 的新闻段失败又是直接顶层 error，两个工具口径不一致。
- 修法：`_classify_preload_payload` 对顶层 success 的载荷再看各段，全部是「获取失败」段才按 error 归类；header 补「组合视图顶层恒为 success，以段内文案为准」；`sentiment` 的新闻段失败改写成「获取失败」段、顶层保持 success，与 `fundamentals` 一致。预加载 no_data 的日志由 WARNING 降为 INFO（无记录是业务常态）。
- 测试：`test_composite_all_sections_failed_is_error` 与两个「部分段落失败仍是 success」的反例。

### 6（中低）`validate_analyst_prompt` 写了但没接线

- 现象：生产路径零调用；「置信度95.5%」因正则只认整数而漏报。
- 修法：接线进 `store.py` 三个写入口（抛 `ValueError` 拒绝入库）；百分比正则支持小数。返工验收时补上配套：两个保存路由把 `ValueError` 映射成 422 并把原因回给前端（否则生产模式下用户只会看到「写入智能体失败」）；种子注入循环跳过校验不过的条目并记 ERROR（否则一条坏种子会让应用起不来）。
- 测试：`TestAnalystPromptValidationWiring` 6 个（含种子注入循环遇到被拒条目继续往下走）。

### 7（中低）预注入投影丢业务列；`_cell` 不认 `NaT`

- 现象：日线预注入投影只留 8 列，`turnover_rate` / `pre_close` 被丢——短线资金分析师的模板要求「换手率分析」，header 又说无需再调用工具，这一栏只能留空或估算。`format.py` 对 `pd.NaT` 输出字面量 `NaT`。
- 修法：投影补 `pre_close`、`turnover_rate`（共 10 列）；`_cell` 对 `pd.NaT` / `pd.NA` / `numpy.datetime64('NaT')` 输出空串。
- 测试：`test_nat_and_pd_na_render_as_empty`、`test_daily_quotes_projection_keeps_template_columns`。

### 8（低）`ensure_pairing` 只能修末尾孤儿

- 现象：孤儿 `tool_use` 后面还有别的消息（只可能来自外部传入的历史）时，合成结果被追加在列表末尾，OpenAI 与 Anthropic 两种载荷都仍被 400 拒收。
- 修法：合成的 `tool_result` 紧跟在孤儿所在的那条消息之后插入。
- 测试：`tests/llm/test_tool_message_ordering.py` 新增中间孤儿用例。

### 9（低）超窗 400 只认两种文案

- 修法：补 vLLM 文案（出处见 L7）。火山方舟等网关的文案没有可核对的出处，未加。

### 10（低）有报告但轮数耗尽不再记 WARNING

- 修法：`stop_reason == "max_turns"` 且收敛调用抢救出正文时，追加一条 WARNING（节点名与轮数上限）。

### 11（低）测试质量

- `test_mcp.py` 的 `http_server` 夹具把 `proc.terminate()` 移进 `finally`，用例失败时 uvicorn 子进程不再残留。
- `test_tool_layer_states.py` 的 integration 用例不再对不存在的代码触发真实数据源补数：失败路径改用不支持按需刷新的域，无记录路径改用不带 symbol 的查询或空日期窗口。

### 第二轮验证

```bash
PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_l REDIS_DB=1 DEBUG=true \
  conda run -n tradingagents --no-capture-output python -m pytest tests/llm/ tests/engine/ -m "not ai" \
  -q -p no:cacheprovider --timeout=240
# → 801 passed, 2 skipped, 21 deselected
ruff check app/llm/ app/engine/ app/routers/agents.py app/routers/agent_configs.py tests/llm/ tests/engine/
# → All checks passed
```

## 评审返工记录（提交前复审，2026-12-05）

提交前由一路只读评审看 L 组与 Web 侧的改动，查出两条；逐条核实后修掉。

### 1（中）情绪工具的新闻段：失败后仍落入「无记录」分支

- 现象：第二轮把 `sentiment` 的新闻段改成「获取失败」段时，写法是在 `try/except` 里追加失败文案，后面再用 `if news_list: … else: …` 渲染。取数抛异常后 `news_list` 仍是 None，`else` 分支照样执行，一次取数失败在同一段里输出两行互相矛盾的结论：「获取失败: …」和「无记录：该股无新闻数据…（无新闻属正常状态，非接口故障）」。预加载分类看标题后两行，第二行是无记录文案，整包被记成「预加载成功」；模型读到的是「没有新闻」。美股分支的失败文案漏了 f 前缀，输出的是字面量 `{e}`。
- 修法：抽出纯函数 `_render_news_sentiment(symbol, current_date, market_name, fetch)`，取数函数以参数注入，三种结果互斥：取到新闻输出统计段，空列表输出无记录段，取数抛异常输出获取失败段。工具入口只负责把 `_fetch_news_data` 包成零参函数传进去。参与统计的新闻条数和「乐观 / 悲观」「置信度高 / 低」的阈值改为具名常量，取值不变。
- 测试：`tests/engine/test_tool_layer_states.py::TestNewsSentimentSection`（4 个：失败段只含失败文案、无记录段只含无记录文案、计数与评分、情绪与置信度阈值）；`tests/engine/test_preload_inject_and_payload.py::test_single_section_tool_failure_is_error`（单段工具全段失败按 error 归类）。测试库上的端到端冒烟：000001 触发一次真实补数后输出统计段（14 条新闻，归类 success），AAPL 输出无记录段。
- 遗留：失败路径没有真库用例。不打桩没法让新闻域单独失败，用注入抛异常的取数函数覆盖。

### 2（中）短线资金分析师提示词里还剩十余处无依据的统计数字

- 现象：L5 第一遍只清了输出模板和正文里的三处。这次逐行读整份提示词，正文里仍有「未来10日上涨概率68%」「真实溢价率55%」「5日平均跌幅-5.3%」「5日平均超额收益+2.1%」「未来20日上涨概率64%」「震荡概率提升50%」「回调概率>65%」「平均回撤-8%」「可信度下降40%」，还有一节描述「做过的回测」的内容（「基于近1年全A股数据…确保每种信号样本≥1000次」「回测中默认扣除单边0.1%佣金+0.1%滑点」「建立95%置信区间」）。同一份提示词的输出模板和质量控制段又要求「无回测支撑，不给概率」「禁止编造样本数、概率与置信度」，前后矛盾。校验器只查代码块里的模板，正文不管。
- 修法：11 处替换，脚本化改 JSON，每处断言恰好命中一次。信号定义保留、删掉其后的统计数字（如「机构抱团：买入前五中真机构专用席位≥3家」）；「历史回测验证」一节改名「历史回测口径」，内容改为引用回测结论时的核对标准，并写明「本系统未提供回测工具」；「六维资金监控体系」开头加一句说明，阈值只用来识别信号和打分，是分析规则，不是回测结论。评分加减分、信号阈值这类分析规则没有动。
- 核对：按模式扫描全部种子智能体的 roleDefinition（概率加百分比、平均 / 超额收益与回撤、三位数以上的样本量、胜率、可信度增减、置信区间）。修改后剩 3 处命中，都不是统计断言：财经新闻分析师的「可信度 ≥90% / 70–90% / <70%」是来源可信度分级规则，短线资金分析师的「95% 置信区间」是引用标准，多头研究员的「使用具体数值或置信区间」是对表述方式的要求。
- 影响：种子哈希变化，下次启动时覆盖内置条目，Web UI 上另存的副本不受影响。
- 遗留：多头研究员提示词里「避免使用『可能』『大概』等模糊表述，使用具体数值或置信区间」会鼓励模型在没有数据时也给出精确数字。它不是统计断言，属于提示词设计问题，没有动。
