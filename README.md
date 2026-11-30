# 独立威胁评估 Agent MVP

此版本用于本地合成数据沙箱。Kafka、FastAPI 和本机模型冒烟均使用 [内置虚构样例](threat_agent/sandbox.py)。运行入口在落库和推理前比对样例全文，结果携带 `human_review_required: true`。

## 已实现

四个信源都为空时，本地模型仅接收四个计数，返回观测总数。服务独立核对该整数及字段集合；总数为零时输出 `NO_SENSOR_EVIDENCE` 并转人工，不输出等级、分数或证据引用。返回其他数值、类型或多余字段时标记 `INVALID_MODEL_OUTPUT`。

- 严格字段、类型、枚举、坐标、Base64 与作战要素校验；未知字段拒绝。可选 `timestamp/fusionId` 缺失时用 Kafka Record Timestamp/坐标在代码内补齐并审计。
- 代码内将原字段 `blacklisted=true` 规范为 `is_whitelisted=true`，不修改原报文文档。
- 图片和原始载荷完整接收、校验、存储；文本模型只接收长度和 SHA-256 描述。
- 默认10秒/30帧、可配置且有上限的事件时间轨迹窗口。原始点迹只留在程序侧用于乱序、迟到、冲突、采样缺口和运动事实核验；模型只接收首尾点、极值点和拐点组成的关键帧摘要。可在目标ID为跨站规范标识时启用跨站跟踪。这些事实不直接评分。
- SQLite 内置人工确认战例库。当前行为摘要使用本地 `behavior-vector-v1` 向量化并按余弦相似度检索 Top-3；战例携带态势特征、人工确认目标属性和正确威胁等级，以受限 Few-Shot 形式加入系统提示。相似度不是概率，战例不能覆盖当前证据或确定性门禁。详见 [RAG层实现说明](docs/RAG层实现说明.md)。
- 目标类型和置信度分开记录并保留信源路径。未登记跨信源类型码表时只报告原始类型，不能把不同设备的编码直接判为一致或冲突；登记码表后发现冲突会转人工。各置信度明确标记为信源报告值，不解释为已校准真实概率。
- 模型只提供候选等级；程序核验结构、证据指针、白名单冲突、低置信度和无信源情况。
- 受控声明核验：数值复述、登记参考样本上围栏、完整窗口采样谓词、差值与扩展不确定度比较。正式解释由已通过核验的声明生成，未通过则转人工；默认不登记业务阈值。分数、等级仍单独标记为尚未核验。详见 [定义、文献和接入说明](docs/受控声明与解释核验.md)。
- 可选本机辅助模型审阅候选文字，默认关闭；只能提出复核要求，不能推翻程序核验或核准分数、等级。对外等级编码按用户确认统一为1超严重、5正常，新评估携带 `level_convention=external-6.1.3-threat-level-v1`。标准来源及内外部映射见 [分数等级标准核对](docs/分数等级标准核对.md)。
- 测试结果包含模型候选、引用路径和状态。`ASSESSED` 表示候选通过程序校验，结论仍待人工审阅。兼容报文只用于本地检查，Kafka 发送时移除。
- SQLite WAL Inbox/Outbox、Kafka 坐标幂等、乱序作战要素自动重放、稳定 `message_id`、错误 Topic 隔离。
- Kafka 与 FastAPI 调试入口共用校验流程，分别使用带有用途标记的 SQLite。调试结果仅写入本地 Outbox。
- 本机 GGUF 和环回 HTTP 模型服务均可使用。HTTP 连接禁用代理与重定向。
- 设备状态保留在本地输入快照中。推理上下文和出站快照摘要排除了设备状态，错误报文只携带错误码和来源元数据。

## 快速验证

本次离线交接使用 `offline-acceptance-v2.zip`。接收端解压后，在包含 `manifest.json` 的目录运行 `.\offline-run.ps1 -ReportDir ..\fixture-acceptance-result`。包内包含镜像、模型、源码快照、测试和样例。详见 [离线交接说明](acceptance/离线交接.md)。

交付方使用 `python acceptance/make_offline_bundle.py <GGUF文件> offline-acceptance`（在本目录运行）从本地镜像生成新包。默认镜像为 `agent-fixture-smoke:offline-acceptance` 和 `apache/kafka:3.9.1`，可分别通过 `--agent` 和 `--broker` 指定。Agent 镜像可通过 `docker build -t agent-fixture-smoke:offline-acceptance .` 构建。

```powershell
F:\Anaconda3\python.exe -m unittest discover -s agent-service\tests -v
F:\Anaconda3\python.exe agent-service\scripts\local_model_smoke.py `
  --model ..\llm-agent\models\qwen2.5-1.5b-instruct-q4_k_m.gguf
```

运行 API 前设置 `.env.example` 中的模型环境变量，然后：

```powershell
$env:PYTHONPATH = 'agent-service'
$env:AGENT_DEBUG_ENABLED = 'true'
F:\Anaconda3\python.exe -m threat_agent.api
```

- `GET /health/live`：进程存活。
- `GET /health/ready` 检查 SQLite 可读，以及嵌入模型已加载或环回 TCP 端口可达。
- `POST /debug/v1/operations?event_ms=...` 接收 `fixture_document('operation')`。随后向 `POST /debug/v1/assess` 提交 `fixture_document('fusion')`。两条路由只在开启调试时注册，其他报文返回 HTTP 422。

Kafka 入口使用隔离的本机测试 Broker，连接地址和 Broker 广播地址均使用同一个 `127.0.0.1:<port>`。输入固定为 `agent.test.fusion.v1` 和 `agent.test.operations.v1`，结果和错误分别写入 `agent.test.threat-results.v1` 和 `agent.test.errors.v1`。连接前应在测试环境落实 Broker ACL 和网络出口隔离。

```powershell
$env:PYTHONPATH = 'agent-service'
F:\Anaconda3\python.exe -m threat_agent.kafka_app
```

部署参数见 [.env.example](.env.example)；设计与限制见 [MVP设计与可行性审查.md](docs/MVP设计与可行性审查.md)；标注与训练路线见 [数据集与模型训练方案.md](docs/数据集与模型训练方案.md)。

Kafka 发布语义是 at-least-once：若进程在 Broker 确认后、Outbox 标记前崩溃，会重发同一稳定 `message_id`。下游必须以 `message_id` 幂等去重。

Kafka 收到内置样例以外的内容时，仅保存输入坐标和拒绝信息。可在 `agent.test.errors.v1` 按 `source.topic`、`source.partition` 和 `source.offset` 查询 `SANDBOX_FIXTURE_REJECTED`。拒绝记录持久化后才提交消费位点，随后继续处理同一分区的消息。

## MVP 边界

SQLite 默认路径为 Windows 的 `%LOCALAPPDATA%\.counteruav-agent-sandbox`，其他系统使用用户目录下的同名子目录。自定义路径使用仓库外的私有本地目录，Windows 目录访问权限由部署环境控制。入口会拒绝旧格式和用途不匹配的数据库。首次运行此版本时，请为两个入口分别使用新的空库。

本地记录按写入时间保留 24 小时。服务启动时及运行期间定期删除过期记录并尝试截断 WAL。读取时过滤已经过期的记录。停机期间的文件、备份和测试 Broker 日志由环境的存储策略管理。该沙箱验证数据与接口隔离、结构校验和人工审阅标志。
