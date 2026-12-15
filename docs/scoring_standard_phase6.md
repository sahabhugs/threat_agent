# 正式评分标准：步骤 6 离线校准、消融比较与错误分析

## 本轮范围

材料清单和填写示例先保存于 `formal_scoring_materials_examples.md`。本阶段随后增加 `calibration.py`、`ablation.py` 和 `scripts/experiment_agent.py`，只处理离线记录；没有修改运行服务、原始 confidence、评分结果、生产复核 Gate 或部署配置。

当前没有真实人工 Gold、完整批准标准、独立校准数据或实际消融记录，因此没有拟合真实校准器、执行真实模型消融或测量效果。现有规则/agent 试点未被升级为真人 Gold，也未用于生成校准参数。

## 三个独立分区与清单迁移

Gold 的 split 现在允许 train、calibration、benchmark。三个分区两两检查样本/轨迹组、完整快照、当前帧和历史观测的重叠；校准分区不能被拿来报告独立 Benchmark 效果。

manifest 升级为 `agent-benchmark-manifest-v2`，包含 calibration 分区并固定所有分区的数据哈希；即使 calibration 为空，旧 v1 manifest 也需用现有 manifest 命令重新生成。Benchmark 报告升级为 v2，新增 evaluation_partition、逐样本错误分析和明确标准使用模式。原有 Gold 记录仍可保持原 split，新增的 JSON Schema 已同步允许 calibration。

拟合命令读取完整分区数据集用于隔离与身份检查，但只从 calibration 分区提取有效 LABELED 候选及其等级正确性；不以 benchmark 标签拟合参数。复用的校验接口要求 benchmark 非空，因此不能只传一个没有独立保留集的 calibration 文件。

## 校准事件和运行身份

只支持显式 `confidence_event=level_exact_match`，即“候选等级是否与 Gold 完全一致”。它不是威胁发生概率，也不是整体说明正确概率。没有定义此事件时不能拟合。普通 Benchmark 仍可将 confidence_event 设为 null 并跳过置信度指标。

校准需要完整且固定的 model_id、model_sha256、prompt_sha256、inference_config_sha256、参考标准 ID/版本/哈希和 assessment_standard_mode。推理配置哈希用于固定实际后端/解码参数，例如温度、种子、上下文与输出设置；不应把不同参数下的置信度混在一个校准器中。其对应配置需由采集流程留档，单独的哈希声明不是执行真实性证明。

model_sha256 未确认或 inference_config_sha256 缺失时，普通 Benchmark 仍可使用原有受限口径，但校准和严格消融比较会拒绝。run_id 可以不同，其他校准身份必须一致，不能把一个 Prompt 或模型的映射用于另一个运行。

assessment_history_mode 单独记录历史输入投影：默认 SNAPSHOT_HISTORY，显式 CURRENT_FRAME_ONLY 才按空历史核对 Agent 快照。该模式也绑定到校准身份，消融计划的 history 声明必须与其一致。旧校准产物没有这个可选字段时按完整历史解释，不能将旧产物隐式用于当前帧模式。

## 校准方法与产物

使用无第三方依赖的 isotonic PAVA：按原始置信度聚合等级正确数，将相邻下降的经验正确率块合并，得到单调、取值0至1的阶梯映射。不改变候选 level 或 risk_score。

产物 `confidence-calibrator-v1` 保存块的置信度支持范围、样本数、正确数、拟合值、拟合分区身份、数据与源文件哈希及运行身份。加载时验证内容哈希、块顺序/单调性、概率与计数一致性。产物哈希覆盖除顶层 sha256 外的全部字段；它不是签名，不能认证实际标注者或运行者。

产物还保存 fit_run_id、完整拟合运行清单哈希以及按 sample_id 排序的拟合预测记录哈希，区分相同模型/参数下不同的实际输出。应用时不要求 run_id 相同，但必须匹配校准身份并通过 held-out 隔离检查。

只在拟合支持范围内应用映射；相邻块支持之间以中点划分，恰在中点时取右侧块。超出全局支持范围返回 OUTSIDE_FIT_SUPPORT、calibrated_confidence=null，不外推，也不把原始值冒充校准值。没有有效标注配对时直接报错，不输出默认或空校准器。

产物始终标记 EXPERIMENTAL_OFFLINE_ONLY；只有一个置信度取值或单一正确性结果时，经验映射可能退化为常量，这种记录也不意味着具有部署或泛化依据。程序不凭样本数自动批准上线。

`transform_confidence()` 是数学变换接口，单独调用不证明当前模型身份匹配。完整 held-out 入口会额外验证模型/Prompt/推理配置/标准/event，并核对拟合与 Benchmark 的 sample ID、轨迹、快照和观测隔离。若当前数据还携带 calibration 分区，则其记录哈希必须与拟合时一致，否则要求显式重拟合。

历史拟合分区也必须与当前登记的 train 分区逐项隔离；即使当前 calibration 为空，也不能把旧拟合样本同时登记为训练数据。没有携带 calibration 分区的独立 Benchmark 仍可评测，但不会绕过这项检查。

## 独立评测与可靠性数据

held-out 报告保留完整原始 Benchmark，并另报 raw_confidence 与 calibrated_confidence。同一可应用样本子集上的 Brier/ECE 差值使用“校准后减原始”；不能用不同样本子集制造改善。另给出可应用覆盖率、无支持范围样本以及 reliability_bins。没有可应用样本时指标为 NOT_COMPUTABLE / null，不伪造零误差。

原始指标标记 RAW_UNCALIBRATED_MODEL_CONFIDENCE；校准后指标标记 ISOTONIC_PAVA_CALIBRATED_CONFIDENCE，并关联 calibrator_sha256。reliability_bins 为后续标准绘图工具提供数据；本轮没有实际数据，不生成虚构曲线。

默认拒绝仿真数据充当真实验证。显式 `--allow-simulation` 可处理已完成人工流程的仿真数据，但仿真拟合产物的 held-out 报告仍明确标记 SIMULATED_FIT_NOT_REAL_WORLD_CALIBRATION，不称为真实部署校准。

## 消融比较

比较入口读取已记录的 Benchmark v2 报告，不调用模型，也不自动切换组件。可登记文档中的五种配置：

| 配置 | history | rag | scoring_standard | verification |
|---|---|---|---|---|
| 当前帧 | false | false | false | false |
| 当前帧与历史 | true | false | false | false |
| 历史与 RAG | true | true | false | false |
| 历史与标准 | true | false | true | false |
| 完整方案 | true | true | true | true |

这些是采集流程必须实际实现并留档的实验声明，不是比较工具执行组件开关的证据。没有实际对应输出时，不得复制同一份结果并修改声明来声称完成消融。本轮不关闭生产 Gate。

评分标准关闭的实验显式使用 `assessment_standard_mode=REFERENCE_ONLY`：正式标准仍是离线 Gold 参照，但不声称已给在线模型提供标准条款。候选必须记录其在线标准上下文为 UNAVAILABLE；普通运行默认 APPLIED，仍要求候选标准身份可用且一致。两种模式都必须有批准、有效的正式参考标准和人工 Gold，不是绕过评测依据的开关。

消融计划格式见 `contracts/ablation-plan-v1.schema.json`。下面是仅改变 RAG 的局部计划示例，report_file 应指向实际实验报告：

```json
{
  "schema_version": "ablation-plan-v1",
  "reference_run": "full",
  "varying_features": ["rag"],
  "runs": [
    {
      "name": "full",
      "report_file": "full-report.json",
      "features": {"history": true, "rag": true, "scoring_standard": true, "verification": true}
    },
    {
      "name": "without-rag",
      "report_file": "without-rag-report.json",
      "features": {"history": true, "rag": false, "scoring_standard": true, "verification": true}
    }
  ]
}
```

比较要求同一 Gold/manifest、参考标准、样本身份和人工结论，以及相同模型权重、推理配置、confidence event；varying_features 之外的声明配置不能变化。Prompt 哈希各自记录，实际 Prompt 改动是否仅来自声明因素，程序不能自动证明。

主要准确率与覆盖率保留全样本口径。条件 MAE/Kappa/Brier/ECE 在所有运行共同有效 LABELED 样本交集上重新计算，避免每种配置只挑自己有输出的不同子集；交集为空时不计算。差值均为“该运行减参照”，不自动选赢家；复核率降低也不自动视为改进。报告 causal_attribution_verified=false，多因素组合比较不构成某一模块的单独因果贡献。

## 错误分析

Benchmark v2 逐样本输出 sample_id、输入哈希、Gold 与有效候选值、原始置信度和诊断标签。包括缺失预测、非法模型输出、没有候选、等级不符、分数与参考不同、要求复核和误放行。分数不相等是诊断标签，不是自行设定容差后的业务错误判决；未验证的模型自由说明不复制为事实。

## 命令

下列文件须由实际数据和运行采集流程提供，本轮没有生成伪造的拟合数据：

```powershell
# 三分区清单；旧 v1 清单需重新生成
.\scripts\run_python.ps1 scripts\benchmark_agent.py manifest `
  --samples gold-samples.jsonl --output benchmark-manifest.json

# predictions 文件只放 calibration 分区对应的输出
.\scripts\run_python.ps1 scripts\experiment_agent.py fit-calibration `
  --samples gold-samples.jsonl --predictions calibration-predictions.jsonl `
  --manifest benchmark-manifest.json --run-manifest calibration-run.json `
  --standard approved-standard.json --output calibrator.json

# predictions 文件只放独立 benchmark 分区对应的输出
.\scripts\run_python.ps1 scripts\experiment_agent.py evaluate-calibration `
  --samples gold-samples.jsonl --predictions benchmark-predictions.jsonl `
  --manifest benchmark-manifest.json --run-manifest benchmark-run.json `
  --standard approved-standard.json --calibrator calibrator.json --output calibration-report.json

.\scripts\run_python.ps1 scripts\experiment_agent.py compare-ablation `
  --plan ablation-plan.json --output ablation-comparison.json
```

拟合和 held-out 运行清单均需显式 confidence_event、模型权重及推理配置哈希；拟合与 held-out 的其他校准身份必须相同。报告文件路径按计划文件所在目录解析；所有来源按角色记录读取字节快照的哈希，同名文件不会互相覆盖，输出不得覆盖输入或消融报告。

两个 CLI 共用硬链接身份检查和原子 JSON 发布：先完整写入同目录临时文件，再替换输出目录项。输入别名会被拒绝，失败时不会先截断原始输入或既有输出。

## 验证边界

不新增或修改测试用例。既有回归、语法/导入/JSON 检查以及三个子命令的帮助入口用于工程验证，不证明新统计分支已被完整覆盖。记录位于 `baseline/formal-scoring-phase6-20261201/`。真实拟合、独立校准效果和消融结论仍需正式数据及对应运行记录；代码交付不等于研究效果已获验证。

最终既有回归为189项全部通过，失败与导入错误均为0；旧测试文件哈希未变化。三个实验子命令及根帮助入口均正常返回。代码审查发现的校准后指标来源标记问题已修复，最终复核未发现重要问题。
