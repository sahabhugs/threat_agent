# 正式评分标准：步骤 5 独立 Gold 标注与 Benchmark 基础设施

## 本阶段交付与当前数据缺口

新增 `threat_agent/annotation/`、独立的 `threat_agent/evaluation.py` 和离线命令 `scripts/benchmark_agent.py`，提供标注记录、裁决、划分校验、manifest 与已记录 Agent 输出的评测。原有 `evaluation_training.py` 分类训练工具不变，未增加训练、模型调用或自动标注。

目前没有经两名独立真人标注、第三人裁决的真实 Gold 数据，现有评分标准登记也仍是 UNCONFIRMED。因此本轮没有生成正式 Gold，没有执行真实业务准确率评测，也没有生成校准结论。

`expert_annotations_v1` 的20例是受控仿真、历史 agent 意见和规则裁决试点；2.0.1 更新仍沿用旧意见。其他待人工审定的候选数据也不是 Gold。本轮不转换其来源、不重新命名为真人标签、不用模型预测填充参考答案。

## Gold 数据结构与人工流程

结构契约在 `contracts/gold-sample-v1.schema.json`；Python 常量来源为 `annotation/schema.py`，运行时语义校验在 `annotation/validator.py`。每个样本记录：

- sample_id、trajectory_group_id、显式 split（train / benchmark）及 source_kind（真实观测 / 受控仿真）。
- input_snapshot：完整 fusion、operation、history；source_snapshot_sha256 是对这三个字段组成的整个对象计算的规范 JSON 哈希。
- scoring_standard：standard_id、version、机器表示 sha256；annotation_guideline_version 记录标注指南版本。
- 两份 annotations：不同人工标注者的标识、HUMAN 来源声明、带时区的标注时间及各自 decision。
- adjudication_status、第三名人工裁决者、带时区的裁决时间、理由，以及独立 gold 决策。

decision / gold 包含 label_status、level、risk_score、review_required、evidence_refs、uncertainties。LABELED 必须有合法等级、分数和非空证据；REQUIRES_REVIEW / SKIP_WHITELIST 不得伪填分数或等级。REQUIRES_REVIEW 必须声明 review_required=true。证据指针须解析到实际输入，LABELED 不接受空证据；排除 operation/action_status 作为评分证据。原始该字段可留在完整输入存档中。

采用 `create_sample()` 建立 PENDING 草稿、`record_annotation()` 分别记录两名人工意见，再由 `adjudicate()` 记录第三人的明确裁决。即使两份意见一致，也不自动制造第三人审批。PENDING 不能带 gold 或进入 Benchmark；裁决时间不得早于两次标注，已裁决记录不能通过上述 API 直接追加或覆盖意见。

这些检查只验证登记结构、角色标识不重复及时间关系，不能认证真人身份或证明两人实际独立工作。身份授权、盲标及保存真实审核证据仍需项目方落实。

RAG 案例允许缺标准哈希；Gold 基准则要求固定机器标准哈希，以便重现实际评分依据。它不是 Word 文件字节哈希，也不能直接使用旧试点的 candidate_snapshot_sha256 或 Agent 的 snapshot_sha256：它们覆盖的对象不同。

## 划分、manifest 与泄漏检查

不在评测入口随机拆帧，样本的 train / benchmark 由数据维护者显式登记。`build_benchmark_manifest()` 校验所有记录已裁决、sample_id 唯一、完整输入快照不重复，并拒绝以下跨集合重叠：

- trajectory_group_id。
- 完整 source_snapshot_sha256。
- 当前帧及 history 中的同一观测：有时间戳时以站点、目标标识、事件时间组成身份；无时间戳时以帧内容哈希识别。

manifest 固定样本数、样本 ID、轨迹组、输入/观测哈希、标准身份、指南版本以及完整已校验数据集哈希。后续标签、输入或划分变更都要求重新生成 manifest；评测会重新计算并逐项比较，不接受过期清单。训练部分允许为空，以支持未使用本地训练样本的研究运行；benchmark 不得为空。

后续步骤 6 已增加 calibration 独立分区，三分区两两隔离，manifest / Benchmark 报告升级为 v2；旧清单需要重新生成。运行清单也支持离线消融的显式 REFERENCE_ONLY 模式与推理配置哈希。普通 Benchmark 默认 APPLIED 不变，具体迁移及限制见 [步骤 6 说明](scoring_standard_phase6.md)。

隔离范围是显式登记的数据。不能据此证明基座预训练集、未登记训练数据或外部 RAG 没有暴露过评测信息。轨迹身份的规范化和分组仍需维护者正确登记；缺时间戳或经过不同规范化的观测也可能无法自动识别为同一原始帧。

## 预测配对与运行身份

预测 JSONL 每行包含 `sample_id`、`source_snapshot_sha256`、`agent_result`，契约见 `contracts/benchmark-prediction-v1.schema.json`。agent_result 放入评估服务结果；Kafka / Pipeline envelope 需要先明确取出 agent 部分。预测与 Gold 按样本 ID、完整输入快照哈希严格配对，不按 target_id 或数组位置猜测。未知样本、训练集预测、重复预测或快照不一致均报错。缺少预测允许统计，但保留在主要准确率分母中并列出 ID。

代码审查修复后，可计分候选还必须携带与 Gold 对应的 target_id、fusion_id、plan_id 和 Agent 原生 snapshot_sha256。输入身份与观测内容均需一致，正确的外层包装不能替代内部校验。原生快照按 Agent 的既有序列化方式排除 operation.action_status 后重算，不能直接拿它与 Gold 完整输入哈希比较。用于可计分候选的 Gold 输入须保存 Agent 实际使用的归一化 timestamp / fusionId；缺少补齐后的记录时明确报错，不猜测 Kafka 默认值。已知非法或形状不合法的输出继续按非法结果统计，不贡献正确数或校准拟合。

运行清单可显式设置 assessment_history_mode=CURRENT_FRAME_ONLY，按空历史核对原生快照；默认 SNAPSHOT_HISTORY 按 Gold 的实际历史窗口核对。该声明支持历史关闭的受控消融，不允许静默删历史而继续按完整历史运行计分。

运行清单见 `contracts/benchmark-run-v1.schema.json`，包含 run_id、model_id、model_sha256、prompt_sha256、精确标准身份和 confidence_event。模型权重哈希未知时可为 null，报告明确标记 WEIGHTS_HASH_UNVERIFIED；标准和 Prompt 哈希不得省略。

真实 Benchmark 需提供已声明批准、已生效且等级约定兼容的 ScoringStandard，其 ID/版本/哈希与 Gold、运行清单完全一致。带候选值的 Agent 结果还需包含匹配的标准身份和 rag_audit.prompt_sha256；不能把不同 Prompt 或标准运行混在同一清单中。错误、早退或原始非法输出仍可按记录结构纳入统计。

这些身份字段来自提供的记录，不是数字签名，也不会重新运行每一项事实/评分验证。结果采集者须只把允许的 input_snapshot 内容交给 Agent，不能把 gold、人工意见或裁决理由放入模型上下文。本评测程序只读取已记录输出，不向模型发送样本。

## 指标口径

| 指标 | 分母或条件 |
|---|---|
| Level Accuracy | 全部 LABELED Gold；缺失或非法预测不能贡献正确数 |
| 各级 Recall | 对应等级的全部 Gold，包含缺失或非法预测 |
| Ordinal MAE / 二次加权 Kappa | 有效、成功配对的候选等级，附 paired_n |
| Risk Score MAE / RMSE | 有效、成功配对的候选分数，附 paired_n |
| Claim / 标准一致性 / 标准遵循 / 分数支持率 | 有效候选；读取记录中的验证状态，不伪称重新独立验证 |
| Review Trigger / Invalid Output Rate | 全部 Benchmark 样本；另报缺失预测、失败数及候选覆盖率 |
| False-Assessed Rate | 已标为 ASSESSED 的输出中，误放行数占比 |

误放行判据包括：人工要求复核、Gold 不应评分、等级与 Gold 不符、候选无效、事实或四项结论检查未支持，以及 ASSESSED 却携带复核原因。没有发明分数误差容差，数值误差通过 MAE / RMSE 单独呈现。另报 missed_required_review_rate，其分母是人工要求复核的样本。

缺分母或 Kappa 无定义时返回 null，不伪造 0 或满分。INVALID_MODEL_OUTPUT 即使附带格式正确的数值，也不贡献准确率、分数或置信度条件指标。结构非法和缺失预测单列计数；条件指标必须结合覆盖率阅读。这里评测的是候选值质量，不能把候选准确率当成自动决策已获批准。

## 置信度与后续校准

confidence_event 为 null 时，不计算 Brier / ECE，报告 CONFIDENCE_EVENT_NOT_DEFINED。明确设置 level_exact_match 时，才把原始模型置信度与“候选等级是否精确匹配 Gold”对照，输出二元 Brier、等宽 ECE 和 reliability bins，附有效样本数。默认10个区间，最高区间包含1，其余上界不含。

这是显式选择的研究口径，不证明模型原本自报的“分析置信度”就是该事件的概率，也不表示已经校准。只有实际定义了置信事件、准备独立数据后，才应使用这些指标；校准变换和消融留到下一步骤。

## 命令

以下参数文件需由实际标注和结果采集流程提供，本轮没有生成可冒充真实 Gold 的示例数据：

```powershell
.\scripts\run_python.ps1 scripts\benchmark_agent.py manifest `
  --samples gold-samples.jsonl --output benchmark-manifest.json

.\scripts\run_python.ps1 scripts\benchmark_agent.py evaluate `
  --samples gold-samples.jsonl --predictions agent-predictions.jsonl `
  --manifest benchmark-manifest.json --run-manifest run-manifest.json `
  --standard approved-standard.json --output benchmark-report.json
```

默认拒绝仿真样本冒充真实 Benchmark；显式加 `--allow-simulation` 可评测已完成人工流程的仿真集，但报告标记为 SIMULATED_OR_MIXED_NOT_REAL_WORLD_VALIDATION。它不会绕过人工裁决、标准批准或输入配对检查，也不会转换旧 agent 试点。

CLI 一次读取输入字节，解析与来源哈希复用该快照；报告按 samples / predictions / manifest / run_manifest / standard 角色登记文件哈希，同名文件不会覆盖彼此。输出不能覆盖命令指定的输入路径。

输出保护同时核对文件身份，拒绝输入的硬链接别名；JSON 在同目录临时文件完整写入后原子替换输出目录项，序列化或写入失败不先截断现有报告。

## 本轮验证边界

未新增或修改测试用例；只运行既有回归、语法/导入/JSON 检查和 CLI 帮助入口。没有实际 Gold 与批准标准，因此没有执行实际指标评测，不能用旧测试通过证明新评测分支已被完整覆盖。记录保存于 `baseline/formal-scoring-phase5-20261201/`。

最终既有回归为 189 项全部通过，失败和导入错误均为 0。CLI 帮助入口退出码为0。代码审查发现的“非法输出计入有效候选”和“同名输入哈希覆盖”两项问题已修复，最终复核未发现重要问题。
