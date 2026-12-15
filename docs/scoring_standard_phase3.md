# 正式评分标准：步骤 3 验证基础设施与复核门禁

## 当前行为

事实核验通过不再足以产生 `ASSESSED`。服务分别检查分数范围、分数与等级一致性、标准遵循性和评分证据支持度，合并事实、业务、辅助审阅及评分问题到 `review_reasons`。任一问题存在即 `REQUIRES_REVIEW`，兼容结果报文为 `null`；候选 `level/risk_score/confidence` 仍保留供复核。`human_review_required` 始终为 true。

当前来源登记仍为 `UNCONFIRMED`，条款未机器化，故默认评估会因标准缺失或未批准转人工。这里实现的是独立验证和门禁的基础设施，不代表真实业务标准已接入或真实评分准确性已获验证。

## 分数与等级一致性

`score_level_policy.py` 的 `ScoreLevelPolicy.verify(candidate, scoring_standard)` 返回 `CONSISTENT / MISMATCH / UNVERIFIABLE`。仅批准、等级约定兼容且已生效的标准可供验证；不内置业务阈值。

支持的机器表示是 `score_definition.level_mapping`：五个区间对象，每个对象必须且只能包含 `level`、`minimum`、`maximum`、`include_minimum`、`include_maximum`。五个等级各出现一次；区间必须完整覆盖 0 至 100，不能有重叠或缺口，接壤点必须明确由一侧包含。上下界为有限数，包含标记必须是布尔值。

不存在映射、结构不受支持或边界非法时返回 `UNVERIFIABLE`，不推断默认阈值。映射只检验数值自洽，不能证明分数正确；额外等级修正、例外适用性仍须正式业务验证器核验。本阶段对映射不一致保守转人工，不自动改写候选等级或分数。

## 评分有效性与标准遵循

`score_validation.py` 的 `ScoreValidityVerifier.verify(candidate, evidence, scoring_standard)` 返回评分支持状态、检查列表、缺失要求，以及独立的 `standard_compliance` 状态。通用检查包括：

- 标准上下文可用性。
- `evidence_requirements` 中 `id/ref` 指向的证据存在且非空；数值 0 和布尔 false 不作为缺失处理。
- `criteria` 中 `id/evidence_refs` 声明的证据范围，与模型引用是否一致。
- 禁用字段、非证据元数据引用、时序/目标类型冲突，以及模型报告的不确定性。

无法识别的条款结构不能通过通用检查。对额外业务条件、规则覆盖、例外及计分正确性，不能仅凭字段存在或引用在范围内认定支持；这些必须由标准专用验证器负责。ClaimVerifier 继续独立验证事实，不作为评分验证器使用。

默认未登记任何业务验证器：标准不可用时为 `UNVERIFIABLE`；通用检查可完成但没有专用验证器时，评分支持最多为 `PARTIAL`，标准遵循性仍是 `UNVERIFIABLE`，因此仍转人工。

经授权实现的本地可信验证代码，可通过 `ScoreValidityVerifier(standard_validators=...)` 按 `(standard_id, version, sha256)` 精确登记，并通过 `AssessmentService(..., score_validity_verifier=...)` 注入。环境变量和标准 JSON 不具备导入或执行代码的能力，默认运行组装也不会自动登记验证器。验证器接收候选与证据的独立副本及不可变标准，必须分别返回：

```text
score_standard_compliance: {status, reason_code}
score_validity: {status, reason_code}
```

两项状态仅允许 `SUPPORTED / PARTIAL / UNVERIFIABLE`。通用检查发现缺口时不会调用专用验证器；专用验证器异常、结果格式非法或标准遵循性未获支持时，也不能放行候选评分。完整业务规则验证必须由项目方实际实现并审查，本轮没有模拟一个返回 SUPPORTED 的默认验证器。

## 输出与兼容

`conclusion_verification` 包含以下四项，均有 `status/reason_code`：

| 项目 | 检查范围 |
|---|---|
| `score_range` | 已通过候选 Schema 的数值范围 |
| `score_level_consistency` | 标准映射的自洽性；另保留原始 `policy_status` |
| `score_standard_compliance` | 是否有足够检查证明标准遵循性 |
| `score_validity` | 当前证据能否支持分数，附 checks/missing_requirements |

保留汇总 `status/reason_code` 供旧读取方识别：全部子项为 SUPPORTED 才汇总为 SUPPORTED；有 UNVERIFIABLE 则汇总 UNVERIFIABLE；其他未完全支持情况为 PARTIAL。映射 MISMATCH 在子项中对应 CONTRADICTED。汇总状态不替代逐项复核。

`error_code` 保留为 `review_reasons` 的首项，既有事实/业务原因优先级不变。辅助审阅仍在原有事实/业务门禁通过后执行，其后再合并评分原因，因此辅助审阅 SUPPORTED 不会为评分背书。结果只输出模型不确定性的原因标记，不把未经验证的模型自由文字发布为事实。

无数据、零信源、模型不可用和非法输出等早退路径继续沿用原语义，不伪造候选或结论子验证；复核路径追加相应原因数组。存储与传输按原流程处理，无数据库迁移。

## 本轮边界与验证

未新增测试文件或测试用例，已修改既有用例中的以下断言：

- 无可用评分标准时，原先预期 `ASSESSED`（候选通过程序检查，仍需人工确认）的场景改为预期 `REQUIRES_REVIEW`（发现缺口，必须人工复核）；相关用例检查 `review_reasons`（复核原因列表）包含 `SCORE_VALIDITY_NOT_SUPPORTED`（尚无充分验证支持当前候选评分，不等于已证明评分错误）。
- 原先读取兼容报文中分数或解释的场景，改为检查 `compatibility is None`（Python 断言：兼容报文为空；序列化到 JSON 时对应 `null`，本次不提供该兼容结果），并从候选 `risk_score`（模型给出的风险分数，尚非正式结论）或程序核验后的 `reasoning`（根据已通过核验的事实生成的说明，不是模型自由文本）检查原有内容。
- 白名单正常级场景仍检查等级 5（正常）的编码语义；缺标准时检查 `error_code=SCORING_STANDARD_NOT_CONFIGURED`（主要错误码为“未配置评分标准”）。`error_code` 记录首个复核原因，其他原因仍保存在 `review_reasons`；等级为正常不代表可以跳过评分依据检查。
- API（服务接口）和持久化（数据库保存与重放）流程中的无标准场景同步改为预期 `REQUIRES_REVIEW`（必须人工复核）。原有事实核验、候选分数、事实/业务错误码和辅助审阅结果检查继续保留，未把辅助审阅统一改为跳过。

这里的“断言”是测试对实际结果的检查，例如“状态必须等于 REQUIRES_REVIEW”“复核原因必须包含指定错误码”。任何一项实际结果不符合预期，该用例就会失败；修改断言是为了让测试对应新的门禁要求。

这些调整使既有测试符合新的复核门禁，不表示删除或放宽事实核验。变更前基线与现有测试报告存于 `baseline/formal-scoring-phase3-20261201/`。

最终回归为 189 项全部通过，失败和导入错误均为 0；测试用例数量未增加。新模块语法及导入检查通过，独立代码审查未发现重要问题。未加载真实模型权重，未以这些工程检查代替真实评分标准验证。

没有导入 Word 业务条款、设计真实阈值、修改源规则、添加金标或宣称真实模型遵循能力。RAG 标准版本兼容与过滤按已确定的后续阶段处理；本轮也不涉及 Gold、Benchmark 或校准。
