# 正式评分标准：步骤 2 交付

## 本阶段范围

新增 `ScoringStandardContextBuilder`，通过 `AssessmentService(..., scoring_standard=...)` 注入标准，在 `assessment_scope.scoring_standard` 向模型提供结构化上下文。HTTP / Kafka 的统一运行组装支持从环境变量加载标准；标准文件内容仍是用户消息中的数据，系统 Prompt 保持固定，不拼接来源文件正文。

未新增或修改测试用例；未实现 ScoreLevelPolicy、ScoreValidityVerifier、评分结论拆分或多原因复核门禁。模型响应 Schema、ClaimVerifier、历史轨迹处理、RAG 检索与零信源计数专用分支保持原样。

## 标准可用性

- 未配置：`status=UNAVAILABLE`，`reason_code=SCORING_STANDARD_NOT_CONFIGURED`。
- 未批准、等级约定不兼容、尚未生效：返回对应原因码及标准身份元数据，不向模型传递评分条款。
- 已声明批准、等级约定兼容且已生效：`status=AVAILABLE`，提供分数定义、评价条款、例外、证据要求和等级语义。`evaluation_dimensions` 是对标准中 `criteria` 的直接映射，不推断新规则。

生效日期以生成上下文时的 UTC 日期判断，`as_of_date` 随上下文记录；离线调用可向 builder 显式传入 `datetime.date`。这是本阶段的运行时日期语义，不表示已实现历史标准版本选择。`AVAILABLE` 只表示可提供上下文，不证明审批真实性、条款业务完整性或候选评分正确。

来源路径和 Word 正文不进入模型；结构化条款不静默截断，标准上下文和其余证据共同受既有 24,000 字符门槛约束。超长时沿用 `CONTEXT_LIMIT` 处理。

## 配置

从 `agent-service` 目录运行，先显式设置环境变量；项目不会自动读取 `.env.example`：

```powershell
$env:AGENT_SCORING_STANDARD_PATH = 'docs/scoring_standards/ig2-v1.0.2.source-registration.json'
$env:AGENT_SCORING_STANDARD_SHA256 = 'a7d2efa06d9f4c30ce356bf5d9f851b434eaefec67fb903a41cce14a9e88c646'
```

上述文件是未批准的来源登记，只会产生 `SCORING_STANDARD_NOT_APPROVED`，不包含可执行评分依据。省略两个变量时保持“未配置”；`AGENT_SCORING_STANDARD_SHA256` 可省略，但单独设置而没有 PATH 会报错。显式配置的文件非法、无法读取或哈希不一致时，运行组装报错，不静默回退，也不自动选择仓库里的草稿。

## Prompt 与结果语义

Prompt 要求依据可用标准和允许证据生成候选，禁止编造阈值、权重、公式或等级调整；标准缺失或覆盖不足须在模型 `uncertainties` 披露并降低自报置信度。历史案例不能覆盖当前证据、替代标准或被直接复制等级和分数。候选结果不能被描述为已验证结论，confidence 不能直接解释为正确概率。

正常评估结果追加 `scoring_standard` 身份/状态摘要；标准不可用时，服务端还会将对应原因码加入结果 `uncertainties`，避免依赖模型自行披露。早退的无数据、零信源和错误路径沿用原报文，不强行补齐标准摘要。对外不转发完整评分条款或来源路径。

本阶段尚未更改既有 Gate：即使标准不可用，旧流程仍可能输出 `ASSESSED`，它仍只是通过已有程序检查的候选；`conclusion_verification` 继续为 `UNVERIFIABLE`，`human_review_required` 继续为 true。降低 confidence 是 Prompt 要求，尚无新程序检查保证模型遵循。下一阶段再实现标准遵循验证和复核门禁，不能声称本阶段已完成评分闭环。

## 验证与已知事项

基线、修改后的 Prompt 与既有测试报告保存在 `baseline/formal-scoring-phase2-20261201/`。不加载真实模型权重，也不以固定响应模型的现有测试证明真实模型会遵守新增 Prompt。

本阶段语法/导入、来源登记加载和上下文构建检查完成：实际登记产生 `UNAVAILABLE / SCORING_STANDARD_NOT_APPROVED`，条款未暴露给模型。重跑既修改有测试 189 项，187 项通过、2 项失败、0 项导入错误；失败项仍为既有来源哈希锁定与标注产物再生比较，没有新增失败。模型响应 Schema 的前后快照逐字节一致，现有测试文件哈希均未变化。

步骤 2 只读核对时发现 `contracts/assessment-output-v1.schema.json` 的 level 范围为 `minimum=5, maximum=1`，且 `level_convention` 仍是旧常量。后续按用户指示修正为 `minimum=1, maximum=5` 和 `external-6.1.3-threat-level-v1`，等级描述同步为 1 超严重、5 正常；未修改业务评分或模型输出。
