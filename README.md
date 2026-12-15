# 独立威胁评估 Agent MVP

此版本用于本地合成数据沙箱。Kafka、FastAPI 和本机模型冒烟均使用 [内置虚构样例](threat_agent/sandbox.py)。运行入口在落库和推理前比对样例全文，结果携带 `human_review_required: true`。

## 已实现

已匹配作战要素快照且四个信源都为空时，服务跳过模型推理，直接返回 `REQUIRES_REVIEW` 和 `NO_SENSOR_EVIDENCE`，结果省略等级、分数和证据引用。影子和调试模式保留复核状态，业务 Kafka 将 `NO_SENSOR_EVIDENCE` 发往错误 Topic。独立的 GGUF 冒烟命令仍会实际执行一次仅含虚构计数的模型推理。

- 严格字段、类型、枚举、坐标、Base64 与作战要素校验；未知字段拒绝。可选 `timestamp/fusionId` 缺失时用 Kafka Record Timestamp/坐标在代码内补齐并审计。
- 代码内将原字段 `blacklisted=true` 规范为 `is_whitelisted=true`，不修改原报文文档。
- 图片和原始载荷完整接收、校验、存储；文本模型只接收存在标记和长度。
- 默认10秒/30帧、可配置且有上限的事件时间轨迹窗口。原始点迹只留在程序侧用于乱序、迟到、冲突、采样缺口和运动事实核验；模型只接收首尾点、极值点和拐点组成的关键帧摘要。可在目标ID为跨站规范标识时启用跨站跟踪。这些事实不直接评分。
- SQLite 内置人工确认战例库。当前行为摘要使用本地 `behavior-vector-v1` 向量化并按余弦相似度检索 Top-3；战例携带态势特征、人工确认目标属性和正确威胁等级，以受限 Few-Shot 形式加入系统提示。相似度不是概率，战例不能覆盖当前证据或确定性门禁。详见 [RAG层实现说明](docs/RAG层实现说明.md)。
- 目标类型和置信度分开记录并保留信源路径。未登记跨信源类型码表时只报告原始类型，不能把不同设备的编码直接判为一致或冲突；登记码表后发现冲突会转人工。各置信度明确标记为信源报告值，不解释为已校准真实概率。
- 模型只提供候选等级；程序核验结构、证据指针、白名单冲突、低置信度和无信源情况。
- 受控声明核验：数值复述、登记参考样本上围栏、完整窗口采样谓词、差值与扩展不确定度比较。正式解释由已通过核验的声明生成，未通过则转人工；默认不登记业务阈值。分数、等级仍单独标记为尚未核验。详见 [定义、文献和接入说明](docs/受控声明与解释核验.md)。
- 可选本机辅助模型审阅候选文字，默认关闭；只能提出复核要求，不能推翻程序核验或核准分数、等级。对外等级编码按用户确认统一为1超严重、5正常，新评估携带 `level_convention=external-6.1.3-threat-level-v1`。标准来源及内外部映射见 [分数等级标准核对](docs/分数等级标准核对.md)。
- 测试结果包含模型候选、引用路径和状态。`ASSESSED` 表示候选通过程序校验，结论仍待人工审阅。影子模式发送前移除兼容报文；显式业务模式则通过响应适配层发布 6.1.3 报文。
- SQLite WAL Inbox/Outbox、Kafka 坐标幂等、乱序作战要素自动重放、稳定 `message_id`、错误 Topic 隔离。
- Kafka 与 FastAPI 调试入口共用校验流程，分别使用带有用途标记的 SQLite。调试结果仅写入本地 Outbox。
- 本机 GGUF 和环回 HTTP 模型服务均可使用。HTTP 连接禁用代理与重定向。
- 设备状态保留在本地输入快照中。推理上下文和出站快照摘要排除了设备状态，错误报文只携带错误码和来源元数据。

运行日志记录 `assessment_model_call` 的耗时（毫秒）和 `assessment_context_limit` 的上下文字符数。FastAPI 的 `/health/ready` 返回主数据库的队列指标。

## 快速验证

本次离线交接使用 `offline-acceptance-v2.zip`。接收端解压后，在包含 `manifest.json` 的目录运行 `.\offline-run.ps1 -ReportDir ..\fixture-acceptance-result`。包内包含镜像、模型、源码快照、测试和样例。详见 [离线交接说明](acceptance/离线交接.md)。

交付方使用 `python acceptance/make_offline_bundle.py <GGUF文件> offline-acceptance`（在本目录运行）从本地镜像生成新包。默认镜像为 `agent-fixture-smoke:offline-acceptance` 和 `apache/kafka:3.9.1`，可分别通过 `--agent` 和 `--broker` 指定。Agent 镜像可通过 `docker build -t agent-fixture-smoke:offline-acceptance .` 构建。

```powershell
.\scripts\run_python.ps1 -m unittest discover -s tests -v
.\scripts\run_python.ps1 scripts\local_model_smoke.py `
  --model ..\llm-agent\models\qwen2.5-1.5b-instruct-q4_k_m.gguf
```

以上命令在 `agent-service` 目录运行。Windows 启动脚本会临时将 Python 安装目录、`Library\bin` 和 `DLLs` 加入子进程的 DLL 搜索路径，解决未激活 Conda 时的 SQLite DLL 导入问题；执行后恢复原 PATH。默认使用 `F:\Anaconda3\python.exe`，其他安装位置可通过 `-PythonExecutable` 指定。直接调用未激活的 Anaconda Python 仍可能遇到 DLL 错误。

运行 API 前设置 `.env.example` 中的模型环境变量，然后：

```powershell
$env:PYTHONPATH = '.'
$env:AGENT_DEBUG_ENABLED = 'true'
.\scripts\run_python.ps1 -m threat_agent.api
```

- `GET /health/live`：进程存活。
- `GET /health/ready` 检查 SQLite 可读，以及嵌入模型已加载或环回 TCP 端口可达。
- `POST /debug/v1/operations?event_ms=...` 接收 `fixture_document('operation')`。随后向 `POST /debug/v1/assess` 提交 `fixture_document('fusion')`。两条路由只在开启调试时注册，其他报文返回 HTTP 422。

就绪检查成功返回 HTTP 200，包含 `status=ready`、`storage` 和 `model_loaded=true`。已知依赖不可用时返回 HTTP 503，包含 `status=not_ready` 和以下稳定的 `reason`。原先依赖异常类名的监控规则需同步调整。

| reason | 含义 |
|---|---|
| `STORAGE_NOT_READY` | 主库探测或队列计数失败 |
| `DEBUG_STORAGE_NOT_READY` | 已开启的调试库探测失败 |
| `MODEL_NOT_LOADED` | 未加载模型 |
| `MODEL_NOT_READY` | 模型就绪检查未通过 |

数据库异常堆栈只写入服务端日志。未预期的程序错误交由框架处理。离线复核的接口、共库字段和性能测试见 [复核服务说明](offline_review/README.md#接口与共库约定)。

Kafka 入口使用隔离的本机测试 Broker，连接地址和 Broker 广播地址均使用同一个 `127.0.0.1:<port>`。输入固定为 `agent.test.fusion.v1` 和 `agent.test.operations.v1`，结果和错误分别写入 `agent.test.threat-results.v1` 和 `agent.test.errors.v1`。连接前应在测试环境落实 Broker ACL 和网络出口隔离。

```powershell
$env:PYTHONPATH = '.'
.\scripts\run_python.ps1 -m threat_agent.kafka_app
```

### 6.1.3 业务发布模式

默认仍为 `shadow`。只有同时设置 `AGENT_PUBLISH_MODE=business`、`AGENT_FIXTURES_ONLY=false`、业务 Broker 地址及 `AGENT_KAFKA_ALLOWED_HOSTS` 后，Kafka 入口才消费真实业务 Topic。默认业务路由为 `MultiSrcFusData`、`OperationalElements`、`threatResult` 和 `agent.threat.errors.v1`，均可由 `.env.example` 所列变量覆盖。

`threatResult` 的消息体保留融合报文字段并添加 `threatAssessment`。当前稳定输出 `level`、`score`、`assess_reasoning`，可获得时输出 `threat_type`、`AI_confidence`；暂不伪造 `indicator_scores`、`rule_confidence`、`matched_rules`。`REQUIRES_REVIEW` 候选也会发布，状态只写 Kafka Header：`agent-assessment-status` 和 `agent-review-required`。无法形成完整候选的结果只进入错误 Topic。

业务消息 Key 为 `target_id`。稳定消息 ID、源 Topic、分区和位点也只写 Header，业务 JSON 不携带 Agent 私有的 `message_id`、`status`、`agent` 或 `audit` 字段。发布语义为 at-least-once，下游应使用 `agent-message-id` Header 幂等去重。

部署参数见 [.env.example](.env.example)；设计与限制见 [MVP设计与可行性审查.md](docs/MVP设计与可行性审查.md)；标注与训练路线见 [数据集与模型训练方案.md](docs/数据集与模型训练方案.md)。

正式评分标准可通过 `AGENT_SCORING_STANDARD_PATH` 显式加载，按标准 ID 和版本识别。当前试运行允许模型提出候选分数与等级，并用已登记的五级区间检查基础分档；未批准标准与专用评分验证器均不作为放行依据，结果始终为 `REQUIRES_REVIEW`。登记文件为 `DRAFT`，登记的生效日期为 `2026-12-14`；草稿状态不能将试运行结果称为按正式标准核验通过。历史设计记录见 [步骤 2 说明](docs/scoring_standard_phase2.md)和[步骤 3 说明](docs/scoring_standard_phase3.md)。

RAG 案例按标准 ID/版本筛选；旧案例保留标准未知标记。结果中的 `rag_audit` 记录最终案例投影和兼容状态。迁移、背景模式及审计边界见 [步骤 4 说明](docs/scoring_standard_phase4.md)。

独立人工 Gold 的双标/裁决、训练与 Benchmark 分组隔离、清单和离线指标入口见 [步骤 5 说明](docs/scoring_standard_phase5.md)。`scripts/benchmark_agent.py` 只评测已记录输出，不训练或调用模型；真实 Gold 与批准标准缺失时不会生成业务准确率结论。

已有两版离线分数时，使用 `compare-scores` 按样本编号和完整输入快照配对。两版预测 JSONL 均使用 [预测记录契约](contracts/benchmark-prediction-v1.schema.json)。仅有分数时，`agent_result` 写成 `{"risk_score": 42.5}`，输入样本保留模型实际使用的快照。报告给出逐样本分差、有效配对数和双侧状态计数。正式等级的核对沿用经批准的评分标准。

```powershell
.\scripts\run_python.ps1 .\scripts\benchmark_agent.py compare-scores --samples samples.jsonl --predictions-a a.jsonl --predictions-b b.jsonl --output comparison.json
```

待提供材料及字段示例见 [材料清单](docs/formal_scoring_materials_examples.md)。独立 calibration 分区、离线单调置信度校准、同基准消融报告比较和错误分析见 [步骤 6 说明](docs/scoring_standard_phase6.md)。`scripts/experiment_agent.py` 不更改在线输出或生产门禁；实际校准与消融效果仍需真实数据和运行记录。

Kafka 发布语义是 at-least-once：若进程在 Broker 确认后、Outbox 标记前崩溃，会重发同一稳定消息 ID。影子模式可从 JSON `message_id` 获取；业务模式从 `agent-message-id` Header 获取。下游必须据此幂等去重。

本地出站校验永久失败时，记录进入 `QUARANTINED`，SQLite 的 `outbox.quarantine_reason` 保存失败原因，发布器继续检查后续记录。暂时性传输错误的记录保留 `PENDING`，Kafka 运行循环稍后重试，确认成功后标记为 `PUBLISHED`。

Kafka 收到内置样例以外的内容时，仅保存输入坐标和拒绝信息。可在 `agent.test.errors.v1` 按 `source.topic`、`source.partition` 和 `source.offset` 查询 `SANDBOX_FIXTURE_REJECTED`。拒绝记录持久化后才提交消费位点，随后继续处理同一分区的消息。

## MVP 边界

SQLite 默认路径为 Windows 的 `%LOCALAPPDATA%\.counteruav-agent-sandbox`，其他系统使用用户目录下的同名子目录。自定义路径使用仓库外的私有本地目录，Windows 目录访问权限由部署环境控制。入口会拒绝旧格式和用途不匹配的数据库。首次运行此版本时，请为两个入口分别使用新的空库。

本地原始证据、输入状态和评估结果暂不设到期时间，服务不会自动清理数据库。对同一目标再次成功形成的业务结果报文会覆盖旧结果，因此该目标的结果表只保留最新报文。停机期间的文件、备份和测试 Broker 日志由环境的存储策略管理。该沙箱验证数据与接口隔离、结构校验和人工审阅标志。
