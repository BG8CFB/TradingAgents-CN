# BaoStock 请求时限与连接隔离 v1

## 依据与目标

在 Windows 的 Miniconda tradingagents 环境，真实回退测试持续十余分钟，进程累计超过 500 秒 CPU。两次线程采样均指向 BaoStock 0.9.1 的 socketutil.send_msg 第 68 行，调用栈上层为 query_history_k_data_plus。直接检查 0.9.1 与 [PyPI 包](https://pypi.org/project/baostock/) 0.9.4 的实现，都以结束标记为退出条件且未处理空读。按 [Python Socket HOWTO](https://docs.python.org/3.12/howto/sockets.html#using-a-socket) 和 [Python 3.12 子进程说明](https://docs.python.org/3.12/library/subprocess.html#subprocess.Popen.communicate)，对端关闭后 recv 可以返回空字节，取消等待无法停止正在执行 SDK 的线程。空读是基于现有证据的推断，本次没有记录上游报文。升级 SDK 不能保证退出。

## 冻结契约

原做法在应用进程复用登录态并把查询送进线程，线程可能无期限占用连接。新做法由同一解释器启动单次请求，登录、所有子查询、结果翻页和退出都只在该子进程内运行。每个应用进程最多同时两个请求，单次上限 20 秒（包括排队与启动），超过或取消都要回收，异常不能伪装成空行情。保留源优先级、退避、不可用与空数据的原有区分，不更换依赖、不得改安装包。接受多一次 Python 和 pandas 启动成本。若回退，到原版时先停用有挂起风险的末位备选源，数据库无迁移。

- A 负责 `app/data/sources/cn/baostock/api/worker.py`。以 `python -m app.data.sources.cn.baostock.api.worker` 启动，一次从 stdin 读一个 UTF-8 JSON 对象 `{"operation":"daily_quotes","args":["000001","2024-01-01","2024-01-08"]}`，分发到固定的 daily_quotes、adj_factors、basic_info、financial_data、probe 五种。财务参数为代码、年、季度，basic_info 和 probe 无参数。内部直接调用现有 api 的 fetch 函数，probe 经同一 baostock_session 查询 2024-01-01 交易日历以保留原配置测试契约。SDK 输出和异常栈不进协议，不打印原始响应。
- 仅输出一个 UTF-8 JSON 对象。DataFrame 用 `{"kind":"frame","columns":["..."],"rows":[["..."]]}`，字典用 `{"kind":"object","data":{}}`。连接测试的 data 保留 ok，失败含 stage（login/query/query_exception）和 msg。错误为 `{"kind":"error","error":"NetworkError","domain":"daily_quotes","message":"..."}`，只允许 NetworkError、DataSourceUnavailableError、EmptyResultError、DataFormatError、DataNotFoundError。未知异常分类为不可用。所有子查询都失败的财务请求不得作为业务空。
- B 负责现有 SDK 的会话检查和分页错误识别，调用方法与结果形状不变。主控负责父进程管理、Provider 四个入口和配置测试接入、协议校验、端到端验证。仅由本机数据层直接发起 SDK 查询，业务服务通过 DataInterface。实施后核对实际请求、超时、取消、并发、原有调度回退和完整测试。

## 实现和验证

| 约定 | 文件与实际行为 | 回归 |
| --- | --- | --- |
| 每次请求独立、两槽、限时、取消 | `app/data/sources/cn/baostock/api/isolation.py` 的 run_baostock、_exchange、_await_cleanup，启动和收尾分开，重复取消等待原管道与进程结束 | `tests/data/test_baostock_isolation.py` 的启动阶段、多次取消、真实子进程终止、未知操作、异常类型和跨进程数值精度 |
| 协议与调用 | 同目录 `worker.py` 白名单分发，`connection.py` 检查登录，`daily_quotes.py` 与 `stock_basic.py` 结束时重查错误，`financial.py` 区分全失败与无记录。财务对象与连接探测不得为空字典 | 协议单测及 Provider 实网读取，股票列表超时走 NetworkError |
| 原有消费路径 | `app/data/sources/cn/baostock/provider.py` 保持原四类入口，`app/data/core/interface.py` 的 probe_baostock 与 `app/services/config/data_source_service.py` 的 test_data_source_config 共用时限 | 设置测试、回退、检查点和调度专项，未改变能力矩阵或优先级 |

Miniconda tradingagents，独立测试库与开发容器。执行 `python -m pytest tests/data/test_fallback_router.py tests/data/test_fallback_router_empty_results.py tests/data/test_review_fixes_v2.py tests/data/test_fallback_router_trade_dates.py tests/data/test_processor_fallback.py tests/data/test_scheduler_failure_semantics.py tests/data/test_sync_checkpoint_fix.py tests/data/test_cn_actions_sync.py tests/data/test_baostock_isolation.py tests/data/test_pr4_data_platform.py tests/data/sources/test_s_group_fixes.py tests/data/test_review_fixes.py -q --disable-warnings --durations=2`，输出 `427 passed, 1 warning in 125.09s`。其中真实错误回退 51.72 秒，结构回归 51.04 秒，包含多个源或多轮调度，20 秒上限针对单次 SDK 操作。另将全仓前一轮受影响的四个文件独立重测，`99 passed, 9 warnings in 79.00s`。执行 `ruff check app tests scripts` 与 `lint-imports`，输出 `All checks passed!` 和 `Contracts: 4 kept, 0 broken.`。

实网调用 000001，2024-01-01 至 01-08，日线 5 行（首日 01-02，4.31 秒）、复权因子 5 行（4.78 秒），2024 年前三季查询的末季度返回利润、营运、成长、资产负债、现金流五个维度（4.75 秒）。财务这里只验 Provider，未将该源加入财务标准库的启用清单。交易日历探测 3.55 秒成功。配置测试一次返回「交易日历查询失败」，随后独立重跑 3.089 秒成功，未屏蔽失败。两次对真实启动中的 SDK 进程连续发送取消（373、3169 次），结束后宿主子进程均为空；另以 0.35 秒上限运行两次，实际 0.359 和 0.375 秒，均触发 NetworkError 且无残留。这些计时包括操作系统回收，不能将时限当作绝对响应承诺。

全量 `query_stock_basic` 两次分别在 20.02 秒退出，单次诊断放宽至 70 秒仍于 70.03 秒退出，采样落在相同的 recv。验证了有界退出，未验成该源股票清单的在线读取。未修改 SDK、未把超时算作空列表，也未改变其他来源。若需回退可撤销本次代码与文档，停用有风险的源后再恢复旧入口，库结构无需回迁。
