# 威胁等级专家标注试验集来源

## 项目内部来源

| 来源 | 版本或 SHA-256 | 用途 |
|---|---|---|
| `数据分析中心-威胁评估与反制策略-内部-1104(1).docx` | `IG2.482.062/V1.0.2`；登记 SHA-256 `cb2ee1a1974d5486bb8bb11811c3fa837a363256f18bcd2467340a1cdd5ea007` | 五维结构、权重、分档、名单和上浮规则 |
| `docs/接口示例/多源数据融合威胁评估请求示例.json` | `e466901d0c09ad384d8fe0750f88afdb538d8c40c1741f291b36420730c8829a` | 仿真报文结构和基础字段 |
| `docs/接口示例/作战要素请求示例.json` | `d95b216d9d1e528528921e93dc52ee1a79b35a6f5c9330c92a8bb697c7da28b2` | 防护中心、半径和区域字段 |
| `threat_level_assessment.drl` | `c0eae2e91fc4b59edf6326f5bc54f676ef35e64c875fea89db3e7a94d741e9cb` | 五维可执行计分与等级上浮 |
| `ThreatAssessmentRequestMapper.java` | `a273e1dbaf826410eee5788c4eab6f62097e27d4f3b8e99fab9de5447115b466` | 报文字段、单位、类型、链路和区域映射 |
| `ThreatLevel.java` | `50f6f3a941786d6088e8b30501f164cc9fd95d94158712e12c31b765aa5be35c` | LOW至CRITICAL内部枚举及标签，不直接作为外发数值 |
| `ThreatAssessmentFusionTarget.java` | `cc8257e95fdccc8c58708151b7fb6757f02fbf4e2c72a795ee466482fe1463e7` | 6.1.3对外等级映射：CRITICAL=1、LOW=5 |

内部 Word 文档在生成本数据集时被其他进程占用，未重新计算文件哈希；本表使用仓库审查文档已登记的版本与哈希。正文和8个表格已通过只读结构提取复核，未核对版式或页码。

## 外部正式依据

外部资料用于限定标注方法、场景维度和结论边界，不提供本项目的0至100分阈值，也不替代内部规则。

访问日期：2026-11-20。外部材料仅作方法和结论边界依据；其中未取得可离线核对的条款页码者，不作为任何具体分值的直接依据。

- [无人驾驶航空器飞行管理暂行条例](https://www.caac.gov.cn/PHONE/XXGK_17/XXGK/FLFG/202401/t20240115_222642.html)：支持把管制空域、飞行活动要求和识别信息作为场景事实；不定义本项目五级威胁分数。
- [民用无人驾驶航空器运行安全管理规则 CCAR-92](https://www.caac.gov.cn/XXGK/XXGK/MHGZ/202401/t20240103_222566.html)：明确面向运行场景、基于风险、分级分类管理；不定义本项目威胁分档。
- [GB 42590-2023 民用无人驾驶航空器系统安全要求](https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=0DC41035BA23EF2C5B94E6482492AF1E)：证明电子围栏、远程识别、数据链保护等是正式安全维度；本数据集没有把缺失这些字段自动解释为恶意。
- [FAA UAS Detection, Mitigation, and Response](https://www.faa.gov/airports/new_entrants/uas_detection_mitigation_response)：明确检测系统不能单独确定无人机意图或威胁等级，因此标注不得从雷达、光电或无线电数值臆断恶意意图。
- [NIST AI RMF 1.0](https://nvlpubs.nist.gov/nistpubs/ai/NIST.AI.100-1.pdf)：要求准确性评测配套明确、现实、接近预期使用条件的测试集，并按数据分段报告结果。本版仅满足可重复的工程试验，不满足真实部署代表性。
