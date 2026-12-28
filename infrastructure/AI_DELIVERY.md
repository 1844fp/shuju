# AI 数据交付 v1 · 2026-12-15

适用于单机、单个订阅进程。保留原来的 HTTP 接口、数据集标识、快照与题目审核规则。此次仅验证本地临时库，不启动常驻服务、不修改使用中的库、不调用模型。

## 怎么判断下游拿到了哪一版

原入口 `python -B infrastructure/ai_subscription.py` 仍然执行一次同步，`--watch` 成功时隔一小时刷新，失败时五分钟后重试，保留 Windows 独占锁。**运行这个入口会访问出版方和两个实际本机服务。** 已经运行的旧进程要在下次正常重启时才会加载新代码。订阅新一轮开始后在 `work/ai-data/subscription-status.json` 看以下字段。

- `version` 为规范化快照哈希。每端单独保存 `payload_sha`、尝试次数、状态、更新时间和消费回执。两端同版本、均为 ack、errors 为空才算本轮两端同步无报错。另看 notices、eligible 和实际消费数量。没有测试题时 dataset 为 null，不新建空集。
- `failed`、`running`、`pending` 都不能放行。last_ack 只代表上一笔确认。若输入文件、数据库或审核读取错误，先看本轮 errors，不能把库内旧状态算成本轮成功。
- `quality` 统计已通过校验的记录、合并的相同行、必填核心字段缺失、各划分数量和相对上版的数量变化。原有非法输入、冲突记录、跨集近义题的拒绝规则继续有效，拒收行不会混入已发布统计。未增加自动阈值决策。
- 写作端用 AI-DATA/ 加源 ID 定位托管资料，只发送新增、修改和撤回。回读验证正文、标题、级别、类型、来源和定位。写作端不认识 excerpt，故源记录保留 excerpt，发送时映射为 abstract 并前置【中台摘录，非全文】，已有误标为全文的托管记录也走修订。超过消费端长度限制会报错。正文正在引用资料时，撤回可能需要业务侧解除引用。
- 评测端根据原始快照和完整题目内容核验，排除 source_run_id、live_source_dataset 派生子集。重试前先查询，可恢复响应丢失。每版最多 500 题且受原服务资源大小限制。原始数据集只增不删，测试题撤回时不能从历史版本自动抹除。
- SQLite 先登记两个目标，再依次执行并独立确认。进程中断后重新读取当前清单和授权，最新目标替代过期目标。恢复依赖清单可读，跳过故障期间已过时的中间状态；无跨站原子事务，也不提供多写者 exactly-once 保证。首次新建写作项目若在服务端成功、保存本机 ID 之前断开，需先核对该项目和 subscription-state.json，避免创建重复的专用库。

## SDK

在数据中台根目录用 Python 导入。只读查询示例需要先有一版新发布记录。可自行指定隔离数据库路径。

```python
from infrastructure.ai_delivery import Catalog

catalog = Catalog("work/ai-data/catalog.sqlite")
history = catalog.history()
v = history[-1]["version"]
print(catalog.impact(v))     # 这个版本已知的交付目标和最后确认
print(catalog.delivery())    # 当前消费进度
if len(history) >= 2:
    print(catalog.diff(history[-2]["version"], v))
# 用消费回执中的源 ID 查询，以下 ID 为示例
print(catalog.trace(v, "evidence", "joss-03021"))
```

`trace` 返回清单文件名、按 UTF-8 和 LF 规范化的清单摘要、首个源行号、记录摘要、来源、权限类别和可选定位。不返回题目答案和正文。相同内容从多个文件重发时，默认按最近一笔查询，可用 release= 指定历史发布序号。既有历史快照没有源行信息，重新从对应清单发布后才记录。原始 PDF 到具体模型输出的引用仍需结合业务 Trace。

生命周期写操作需要显式传入维护者的 SQLite 写连接。先在临时库试验。用 `catalog.restore(db, version)` 从旧快照复核后再发布，`ai_delivery.retire(db, version, reason)` 禁止再次发布该版但保留审计。退役不可直接撤销。回退只调整目录发布记录，不会改动当前清单或绕过订阅授权检查。要改变下游内容应先修订源清单，完成正常复核和同步。退役不会自动从在用业务服务撤回内容。

## 复验和测量

在 Windows 项目目录运行。合成测试使用 work 下独立临时库，结束后清理。

```powershell
python -B -m unittest discover -s tests -p "test_ai*.py"
python -B tests/benchmark_ai_delivery.py 100000
python -B tests/benchmark_ai_delivery.py 1000000
```

AI 系列共 23 项通过，包括新增 13 项。覆盖中断、失败恢复、拒绝泄漏、重复发布、内容错配、派生集、撤回、摘录降级、旧回执隔离。HTTP 依赖在该组单测中使用模拟。未跑整个财务系统回归。

| 单轮合成 evidence | 行级血缘条数 | SQLite 首次发布耗时 | 行/秒 | 进程峰值 MiB | 库 MiB |
|---:|---:|---:|---:|---:|---:|
| 100000 | 100000 | 1.248 秒 | 80103 | 158.5 | 20.8 |
| 1000000 | 1000000 | 11.826 秒 | 84559 | 1376.3 | 213.4 |

两档各起一个进程。计时覆盖短记录生成、解析、规范化、快照和血缘写入事务，不含启动、事后数量核验、外部网站、跨集语义比对和模型生成。只代表当前机器的单轮测量。全量快照仍驻留内存，跨集语义比对另有配对开销，不能据此推算百万条评测题的吞吐。

## 复用与版本

使用既有 Python 3.13.9、SQLite 3.50.4、标准库 sqlite3 与本机 psutil 7.2.2（仅基准）。评估了 [Huey](https://github.com/coleifer/huey) 与 [Prefect](https://github.com/PrefectHQ/prefect)，它们可提供队列或工作流管理。此处已有独占订阅脚本和 [SQLite 事务](https://docs.python.org/3/library/sqlite3.html)，仅需维护两个固定目标的期望状态与回执，引入额外消费者进程会增加恢复验证成本。未安装依赖。

软件与测试的 SHA-256 如下。

- DDC627A837F006FDB9516BE29D5DB6B4ABAB8A43E484D5CE2B642AB265CC0AB7 E:\Codex\数据中台\infrastructure\ai_delivery.py
- 6E4C8EBF47C4AE87C9FF58AD5D3EF45159C6862B22FBAC47D1EB5A96B8CA734E E:\Codex\数据中台\infrastructure\ai_data.py
- 7D21ABF0E28A8F8FB5478D92BEA2F9B19D7DF0C21BA2AB6021700B2B33EC7E66 E:\Codex\数据中台\infrastructure\ai_subscription.py
- CB4C506D85F6D36CD43DA3A40313367AF05ED3815CBFEA90D4356783470940B6 E:\Codex\数据中台\tests\test_ai_delivery.py
- 00F210887ACC8E5D87E54E5FAC4D4EB6FCC6EA825078E4980BDA0F13AEA97E83 E:\Codex\数据中台\tests\benchmark_ai_delivery.py

## 双站隔离 HTTP 联验
总管理另行用[评测中台 scripts/verify_data_live.py](<E:/Codex/评测中台/scripts/verify_data_live.py>) 联调真实本地服务和临时数据库，使用合成数据，模型调用为 0。确认摘录映射、旧全文级别纠正、重复同步、撤回、下游离线后恢复、生成派生回归集后重读和行级血缘通过。此次不涉及真实业务库或常驻订阅任务。
