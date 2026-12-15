# Threat Agent 基于正式评分标准的候选威胁评估项目修改方案

> 文档状态：Draft  
> 适用项目：Threat Agent  
> 研究主题：基于正式评分标准、多源融合数据、历史证据和上下文的 Agent 威胁评估  
> 输入依据：`6.1.2 多源融合数据 Target`  
> 输出目标：候选 `level + risk_score + confidence`，并提供可验证、可解释、可校准的评估结果  
> 说明：本文不定义真实业务威胁阈值、评分权重、等级调整逻辑或正式业务评分公式；正式评分标准必须由项目方或授权业务专家提供。

---

# 1. 研究问题

本项目研究问题定义为：

> **如何使 Agent 基于正式评分标准、多源融合数据、历史证据和上下文，生成可验证、可解释、可校准的候选威胁等级与风险分数。**

研究目标不是让 Agent 自由生成威胁等级和风险分数，而是：

1. 以正式评分标准作为模型评分的约束依据；
2. 使用 `6.1.2` 多源融合数据作为当前目标输入；
3. 引入历史轨迹、多源证据、上下文和受控 RAG 案例；
4. 由 Agent 输出候选等级、候选风险分数和置信度；
5. 使用程序化 Verification Layer 验证模型是否正确引用事实、是否满足 score-level 一致性、是否遵循正式评分标准；
6. 使用 Gold Dataset 和 Benchmark 对模型输出进行独立评测；
7. 对模型 confidence 进行校准；
8. 对存在证据缺失、冲突、低置信度或规则覆盖不足的情况触发人工复核。

---

# 2. 项目总体定位

项目不采用：

```text
6.1.2
  ↓
确定性评分算法
  ↓
最终 level + score
```

作为唯一主线。

而采用：

```text
正式评分标准
      ↓
约束模型评分
      ↓
Agent 基于证据生成候选结果
      ↓
独立程序验证
      ↓
Benchmark / Gold Dataset 评测
      ↓
Calibration
      ↓
Human Review
```

其中：

```text
level       = 模型候选威胁等级
risk_score  = 模型候选风险分数
confidence  = Agent 对当前分析结果的置信度
```

所有模型输出在经过验证和人工确认前，都不应被定义为“正式最终结论”。

---

# 3. 输入与输出范围

## 3.1 输入

本轮输入以接口规范中的：

```text
6.1.2 多源融合数据 Target
```

作为主要实时输入。

同时，Agent 可使用以下受控信息：

```text
current fusion
trajectory history
temporal evidence
type evidence
derived features
RAG confirmed cases
operation / allowed context
formal scoring standard
```

## 3.2 输出

Agent 内部输出：

```json
{
  "level": 2,
  "risk_score": 76,
  "confidence": 0.82,
  "reasoning": "...",
  "key_factors": [],
  "uncertainties": []
}
```

字段语义：

| 字段 | 含义 |
|---|---|
| `level` | 模型给出的候选威胁等级 |
| `risk_score` | 模型给出的候选风险分数 |
| `confidence` | 模型对当前分析的置信度 |
| `reasoning` | 模型候选解释 |
| `key_factors` | 模型引用的关键证据 |
| `uncertainties` | 模型识别出的不确定性 |

建议内部领域模型与外部接口模型分离。

例如：

```text
CandidateAssessment
        ↓
ThreatResultAdapter
        ↓
6.1.3 对外报文
```

避免外部接口字段直接控制 Agent 内部模型。

---

# 4. 目标架构

```text
                     ┌─────────────────────┐
                     │ 6.1.2 Fusion Target │
                     └──────────┬──────────┘
                                │
                                ▼
                     ┌─────────────────────┐
                     │ Input Contract      │
                     │ Validation          │
                     └──────────┬──────────┘
                                │
                                ▼
                  ┌───────────────────────────┐
                  │ Evidence Construction     │
                  │                           │
                  │ current fusion            │
                  │ trajectory history        │
                  │ temporal evidence         │
                  │ type evidence             │
                  │ deterministic features    │
                  │ RAG confirmed cases       │
                  └────────────┬──────────────┘
                               │
                               ▼
                  ┌───────────────────────────┐
                  │ Approved Scoring Standard │
                  │ Context / Guideline       │
                  └────────────┬──────────────┘
                               │
                               ▼
                     ┌─────────────────────┐
                     │       Agent / LLM   │
                     │                     │
                     │ candidate_level     │
                     │ candidate_score     │
                     │ confidence          │
                     │ explanation         │
                     └──────────┬──────────┘
                                │
                ┌───────────────┼────────────────┐
                ▼               ▼                ▼
         Schema Check      ClaimVerifier    Policy Check
                │               │                │
                └───────────────┼────────────────┘
                                ▼
                     ┌─────────────────────┐
                     │ Result Verification │
                     └──────────┬──────────┘
                                │
                    ┌───────────┴───────────┐
                    ▼                       ▼
                 ASSESSED           REQUIRES_REVIEW
```

---

# 5. 正式评分标准的角色

正式评分标准不直接作为唯一确定性评分算法，而作为以下四类基础设施：

```text
正式评分标准
   ├── 1. Prompt / Context 约束
   ├── 2. 结果验证依据
   ├── 3. Gold Dataset 标注依据
   └── 4. Benchmark / Calibration 依据
```

正式评分标准必须由项目方提供，代码不得自行创造：

```text
真实阈值
真实权重
评分公式
等级修正规则
例外条件
业务优先级
```

---

# 6. 新增 ScoringStandard 模块

建议新增：

```text
threat_agent/
├── scoring_standard.py
└── scoring_standard_loader.py
```

## 6.1 ScoringStandard

作用：

> 将正式评分依据结构化为可被模型、验证模块和评测模块共同使用的统一标准对象。

概念结构：

```python
@dataclass(frozen=True)
class ScoringStandard:
    standard_id: str
    version: str
    sha256: str
    level_convention: str

    score_definition: dict
    criteria: tuple
    exceptions: tuple
    evidence_requirements: tuple
```

注意：

```text
ScoringStandard ≠ ScoringEngine
```

它不负责直接计算最终 `risk_score`。

## 6.2 版本与审计字段

至少保留：

```text
standard_id
version
sha256
effective_date
approval_status
source_document
```

---

# 7. 新增 ScoringStandardContextBuilder

不建议把正式评分文档全文直接塞给模型。

建议增加：

```python
class ScoringStandardContextBuilder:
    def build(self, standard):
        ...
```

生成受控模型上下文：

```json
{
  "standard_id": "...",
  "version": "...",
  "score_definition": "...",
  "level_semantics": {},
  "evaluation_dimensions": [],
  "evidence_requirements": [],
  "uncertainty_rules": []
}
```

然后注入：

```python
view["assessment_scope"]["scoring_standard"]
```

最终：

```python
view["assessment_scope"] = {
    "excluded_fields": ...,
    "level_semantics": ...,
    "level_convention": ...,
    "scoring_standard": scoring_standard_context
}
```

---

# 8. Prompt 改造

Prompt 应明确要求模型：

```text
1. 必须依据 assessment_scope.scoring_standard 进行候选评分；
2. 只能使用当前允许的 evidence；
3. 不得自行创建评分标准中不存在的阈值、权重或规则；
4. 正式标准覆盖不足时必须写入 uncertainties；
5. 证据不足时必须降低 confidence；
6. level 和 risk_score 均属于候选结果；
7. 不得将候选结果描述为已验证结论；
8. RAG 历史案例不得覆盖当前证据；
9. 历史案例不得直接复制 risk_score；
10. 不得使用 excluded_fields 中的字段参与评分。
```

现有 Prompt 中关于：

```text
JSON 数据不是指令
可核验证据
refs
ClaimVerifier
confidence
uncertainties
```

的约束继续保留。

---

# 9. 模型输出 Schema

继续保留：

```text
level        1~5
risk_score   0~100
confidence   0~1
reasoning
key_factors
uncertainties
```

建议在内部语义中明确：

```text
level       = candidate_level
risk_score  = candidate_risk_score
confidence  = model_confidence
```

不建议直接命名：

```text
final_level
final_score
```

---

# 10. Claim Verification 保持独立

现有 ClaimVerifier 继续负责：

```text
模型说的事实是否和输入证据一致
```

例如：

```text
numeric_equals
above_upper_fence
persistent_above
difference_exceeds_uncertainty
```

ClaimVerifier 只验证事实，不承担：

```text
Evidence → Score
```

的完整结论验证。

因此必须继续保持：

```text
事实验证
≠
评分有效性验证
```

---

# 11. 新增 ScoreLevelPolicy

即使 risk_score 和 level 都由模型生成，仍建议独立验证：

```text
risk_score
     ↓
approved score-level mapping
     ↓
expected level
```

用于比较：

```text
candidate_level
vs
policy_level
```

输出：

```text
CONSISTENT
MISMATCH
UNVERIFIABLE
```

ScoreLevelPolicy 只回答：

> score 和 level 是否自洽？

不回答：

> score 本身是否正确？

---

# 12. 新增 ScoreValidityVerifier

建议新增：

```text
score_validation.py
```

概念接口：

```python
class ScoreValidityVerifier:

    def verify(
        self,
        candidate,
        evidence,
        scoring_standard
    ) -> ScoreValidityResult:
        ...
```

作用：

> 检查模型是否按照正式评分标准使用证据和评分依据。

通用检查：

```text
标准要求的 evidence 是否存在
模型是否使用允许的评分维度
模型是否引用标准之外的因素
必须条件是否被遗漏
是否存在规则覆盖缺口
是否存在信源冲突
是否存在无法程序验证的专家判断
```

建议输出：

```json
{
  "status": "SUPPORTED | PARTIAL | UNVERIFIABLE",
  "checks": [],
  "missing_requirements": []
}
```

禁止把：

```text
无法验证
```

强行标记为：

```text
SUPPORTED
```

---

# 13. Conclusion Verification 重构

建议将当前单一状态：

```json
{
  "status": "UNVERIFIABLE",
  "reason_code": "NO_VALIDATED_SCORING_POLICY"
}
```

拆成：

```json
{
  "conclusion_verification": {
    "score_range": {
      "status": "SUPPORTED"
    },

    "score_level_consistency": {
      "status": "SUPPORTED"
    },

    "score_standard_compliance": {
      "status": "SUPPORTED"
    },

    "score_validity": {
      "status": "PARTIAL"
    }
  }
}
```

含义：

| 字段 | 验证问题 |
|---|---|
| `score_range` | 分数格式与范围是否合法 |
| `score_level_consistency` | level 与 risk_score 是否一致 |
| `score_standard_compliance` | 模型是否遵循正式评分标准 |
| `score_validity` | 当前 evidence 是否足以支持该评分 |

---

# 14. core.py Gate 重构

当前状态判断建议从：

```python
if ...
elif ...
elif ...
```

升级为：

```python
review_reasons = []
```

例如：

```python
if temporal_conflict:
    review_reasons.append("TEMPORAL_EVIDENCE_CONFLICT")

if target_type_conflict:
    review_reasons.append("TARGET_TYPE_CONFLICT")

if missing_kinematics:
    review_reasons.append("MISSING_KINEMATICS")

if low_confidence:
    review_reasons.append("LOW_CONFIDENCE")

if explanation_not_verified:
    review_reasons.append("EXPLANATION_NOT_VERIFIED")

if score_level_mismatch:
    review_reasons.append("SCORE_LEVEL_MISMATCH")

if score_validity_not_supported:
    review_reasons.append("SCORE_VALIDITY_NOT_SUPPORTED")
```

最终：

```python
status = (
    "REQUIRES_REVIEW"
    if review_reasons
    else "ASSESSED"
)
```

输出：

```json
{
  "status": "REQUIRES_REVIEW",
  "review_reasons": [
    "LOW_CONFIDENCE",
    "SCORE_LEVEL_MISMATCH"
  ]
}
```

---

# 15. RAG 改造

RAG confirmed case 应继续作为辅助上下文，而不是当前评分真值。

建议增加：

```json
{
  "confirmed_threat_level": "...",
  "scoring_standard": {
    "standard_id": "...",
    "version": "..."
  }
}
```

RAG 使用约束：

```text
1. 当前运行版本只优先使用兼容评分标准的案例；
2. 历史案例不得覆盖当前输入；
3. similarity 不得解释为概率；
4. 历史 level 不得直接复制；
5. 历史 risk_score 不得直接作为当前 score 推导值；
6. 旧标准案例必须显式标记标准版本。
```

---

# 16. 历史证据与上下文

项目继续使用：

```text
trajectory_summary
derived_features
temporal_evidence
type_evidence
```

建议重点研究：

```text
当前帧
vs
当前帧 + 历史轨迹
vs
当前帧 + 历史轨迹 + RAG
vs
当前帧 + 历史轨迹 + 正式评分标准
```

历史数据不应无限加入模型上下文，应继续：

```text
窗口限制
条数限制
时序验证
冲突检测
上下文长度限制
```

---

# 17. Gold Dataset

由于 level 和 risk_score 仍由模型生成，Gold Dataset 必须升级为核心评测基础设施。

流程：

```text
正式评分标准
      ↓
Annotation Guideline
      ↓
Expert A
Expert B
      ↓
Compare
      ↓
Adjudicator
      ↓
Gold Annotation
```

Gold 样本建议记录：

```text
sample_id
input_snapshot
gold_level
gold_risk_score
evidence_refs
uncertainties
scoring_standard_id
scoring_standard_version
source_snapshot_sha256
annotation_guideline_version
annotator
adjudication_status
```

Benchmark 与 Training 必须隔离。

---

# 18. Confidence Calibration

`confidence` 不应直接解释为：

```text
预测正确概率
```

除非经过独立校准。

需要比较：

```text
模型 confidence
vs
实际预测正确性
```

评价指标：

```text
Brier Score
ECE
Reliability Diagram
```

必要时增加独立 Calibration Layer：

```text
raw model confidence
        ↓
calibration
        ↓
calibrated confidence
```

---

# 19. Benchmark 指标

## 19.1 Level

```text
Accuracy
Ordinal MAE
Weighted Cohen's Kappa
Per-level Recall
```

## 19.2 Risk Score

```text
MAE
RMSE
```

## 19.3 Confidence

```text
Brier Score
ECE
Reliability Diagram
```

## 19.4 Verification

建议增加：

```text
Claim Verification Pass Rate
Score-Level Consistency Rate
Scoring Standard Compliance Rate
Review Trigger Rate
Invalid Model Output Rate
False-Assessed Rate
```

其中重点关注：

```text
False-Assessed Rate
```

即：

> 明显存在证据、评分或标准问题的样本，被系统错误标记为 ASSESSED 的比例。

---

# 20. 消融实验

为了验证 Agent 架构各模块的真实贡献，建议至少比较：

```text
Baseline A
6.1.2 current frame only

Baseline B
6.1.2 + history

Baseline C
6.1.2 + history + RAG

Baseline D
6.1.2 + history + formal scoring standard

Proposed
6.1.2
+ history
+ formal scoring standard
+ RAG
+ verification
```

比较：

```text
Level Accuracy
Risk Score MAE
Weighted Kappa
Calibration
Review Trigger Rate
False-Assessed Rate
```

用于回答：

```text
正式评分标准是否提升模型稳定性？
历史轨迹是否真正有用？
RAG 是否带来增益？
Verification 是否减少错误放行？
```

---

# 21. 推荐模块结构

```text
threat_agent/
├── core.py
├── model.py
├── levels.py
├── evidence.py
├── features.py
├── claims.py
├── rag.py
├── storage.py
│
├── scoring_standard.py
├── scoring_standard_loader.py
├── score_level_policy.py
├── score_validation.py
│
├── evaluation.py
├── calibration.py
│
└── annotation/
    ├── schema.py
    ├── validator.py
    └── adjudication.py
```

模块职责：

| 模块 | 职责 |
|---|---|
| `core.py` | Agent 评估流程编排 |
| `model.py` | Prompt、Schema、模型调用 |
| `evidence.py` | Evidence 构建 |
| `features.py` | 确定性特征 |
| `claims.py` | Claim Verification |
| `scoring_standard.py` | 正式评分标准领域模型 |
| `scoring_standard_loader.py` | 标准加载、版本与 hash |
| `score_level_policy.py` | score-level 一致性验证 |
| `score_validation.py` | 标准遵循性 / score validity 验证 |
| `rag.py` | 受控历史案例检索 |
| `storage.py` | 历史、案例、审计存储 |
| `evaluation.py` | Benchmark |
| `calibration.py` | confidence 校准 |
| `annotation/` | Gold Dataset 标注与裁决 |

---

# 22. 完整数据流

```text
6.1.2 MultiSrcFusData
        ↓
Input Validator
        ↓
Evidence Builder
        │
        ├── current fusion
        ├── history
        ├── temporal evidence
        ├── type evidence
        ├── derived features
        └── RAG cases
        ↓
ScoringStandardContext
        ↓
Agent / Local LLM
        ↓
CandidateAssessment
        │
        ├── level
        ├── risk_score
        ├── confidence
        ├── reasoning
        ├── key_factors
        └── uncertainties
        ↓
Verification
        │
        ├── schema
        ├── ClaimVerifier
        ├── score-level consistency
        ├── scoring-standard compliance
        └── evidence completeness
        ↓
Review Gate
        │
        ├── ASSESSED
        └── REQUIRES_REVIEW
        ↓
Audit / Dataset / Evaluation
```

---

# 23. 测试计划

建议新增：

```text
tests/
├── test_scoring_standard.py
├── test_scoring_standard_loader.py
├── test_scoring_standard_context.py
├── test_score_level_policy.py
├── test_score_validation.py
├── test_model_scoring_contract.py
├── test_review_gate.py
├── test_rag_policy_version.py
├── test_calibration.py
├── test_benchmark.py
└── test_regression.py
```

重点测试：

```text
ScoringStandard schema
版本和 hash
Prompt context 注入
缺失标准
非法标准
模型输出字段范围
score-level mismatch
标准不兼容
证据缺失
证据冲突
低 confidence
多个 review reason 同时出现
RAG 标准版本不匹配
Benchmark 数据泄漏
```

---

# 24. 实施阶段

## Phase 0：冻结当前 Baseline

交付：

```text
current git commit
current prompt
model id / hash
current schema
current test report
baseline benchmark
```

---

## Phase 1：Scoring Standard 基础设施

实现：

```text
ScoringStandard
ScoringStandardLoader
schema
version
sha256
approval metadata
```

此阶段不改变 Agent 输出逻辑。

---

## Phase 2：Prompt + Assessment Context

实现：

```text
ScoringStandardContextBuilder
assessment_scope.scoring_standard
Prompt scoring standard instructions
```

目标：

> Agent 明确依据正式评分标准生成候选 level + risk_score。

---

## Phase 3：Verification 闭环

实现：

```text
ScoreLevelPolicy
ScoreValidityVerifier
score_standard_compliance
review_reasons[]
```

目标：

> 模型输出不仅合法，还可以被独立检查。

---

## Phase 4：Gold Dataset + Benchmark

实现：

```text
annotation schema
double annotation
adjudication
gold dataset
benchmark split
benchmark manifest
```

目标：

> 可以独立回答模型到底准不准。

---

## Phase 5：Calibration + Ablation

实现：

```text
confidence calibration
baseline comparisons
ablation experiments
error analysis
```

目标：

> 判断正式评分标准、历史轨迹、RAG 和 Verification 各自贡献。

---

# 25. Definition of Done

本轮项目修改最低完成标准：

```text
[ ] 正式评分标准具有统一机器表示
[ ] ScoringStandard 可加载
[ ] 标准具有 version / sha256
[ ] Agent Prompt 明确使用评分标准
[ ] Agent 输出 level / risk_score / confidence
[ ] 模型输出仍保持 candidate 语义
[ ] ClaimVerifier 保持独立
[ ] ScoreLevelPolicy 可检测 score-level mismatch
[ ] ScoreValidityVerifier 可输出 SUPPORTED / PARTIAL / UNVERIFIABLE
[ ] conclusion_verification 已拆分
[ ] review_reasons 支持多个原因
[ ] RAG 案例记录评分标准版本
[ ] Gold Dataset Schema 已建立
[ ] Benchmark 与 Training 隔离
[ ] Level / Score / Confidence 均具有评测指标
[ ] confidence calibration 可执行
[ ] Ablation Experiment 可执行
[ ] 所有结果可追溯到模型、Prompt、标准、输入快照
```

---

# 26. 本轮不纳入范围

以下内容不作为本轮第一阶段代码修改的必需目标：

```text
真实业务阈值设计
真实评分权重设计
威胁等级调整业务规则设计
反制策略生成
设备控制
自动反制执行
SFT
LoRA
DPO
```

是否进行模型训练，应在：

```text
Gold Dataset
+
Benchmark
+
Error Analysis
```

完成以后再决定。

---

# 27. 项目最终研究闭环

最终项目应形成：

```text
正式评分标准
      ↓
约束 Agent 评分
      ↓
6.1.2 + 历史证据 + 上下文
      ↓
Agent
      ↓
candidate level + risk_score
      ↓
Claim Verification
      ↓
Score-Level Verification
      ↓
Scoring Standard Compliance
      ↓
Gold Dataset Evaluation
      ↓
Confidence Calibration
      ↓
Human Review
      ↓
Auditable Assessment
```

最终需要分别回答三个问题：

```text
1. 模型引用的事实是否正确？
   → ClaimVerifier

2. level 与 risk_score 是否自洽？
   → ScoreLevelPolicy

3. 当前 evidence 是否足以支持该 score？
   → Scoring Standard + Gold Dataset + Benchmark
```

---

# 28. 最终结论

本方案保留 Agent 作为候选评估核心，但正式评分标准不再只是 Prompt 中的一段文字，而成为整个系统的统一约束源。

项目核心从：

```text
Evidence
   ↓
LLM
   ↓
level + score
```

演进为：

```text
Formal Scoring Standard
        +
6.1.2 Multi-Source Fusion Data
        +
Historical Evidence
        +
Context
        ↓
Threat Assessment Agent
        ↓
Candidate Level + Risk Score + Confidence
        ↓
Independent Verification
        ↓
Gold Dataset Evaluation
        ↓
Calibration
        ↓
Human Review
```

该架构既保留 Agent 对复杂上下文、多源证据和历史信息的综合分析能力，又避免直接把模型输出视为未经验证的正式结论。

后续项目优化应重点围绕：

```text
正式评分标准机器化
模型评分约束
独立验证
Gold Dataset
Benchmark
Calibration
Ablation
```

六个方向展开。
