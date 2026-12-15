# RAG 层实现说明

## 两级上下文

`SQLiteStore.context_for()` 一次完成两级上下文构建。它仍读取原始轨迹供程序执行时序冲突和受控声明核验，但不会把原始 `history` 发送给模型。

第一级使用 `trajectory-keyframes-v1`：在最多30个点中保留首尾点、速度/高度/设备距离极值点，以及航向变化不小于30度、高度变化不小于20米或速度变化不小于10米每秒的事件点。模型收到结构化关键帧和 `T-Ns` 事件摘要。

第二级使用 `behavior-vector-v1`：将样本数、时长、速度范围、末端航向、高度范围、距离和事件计数编码为固定18维本地向量。SQLite 的 `confirmed_cases` 表保存人工确认战例及向量、向量版本和等级约定，查询时计算取值为 -1 至 1 的余弦相似度并稳定返回 Top-3。该向量只用于近邻检索，不表示真实概率；旧版本或损坏向量不会参与检索。

步骤 4 增加评分标准身份、兼容过滤与审计，详见 [评分标准步骤 4](scoring_standard_phase4.md)。启用当前标准时先筛选兼容案例，再按相似度取 Top-3。案例标准 ID 和版本用于匹配，哈希可选；双方都有哈希时再比较。旧案例保留为标准未知，不自动补写身份。

## 战例写入

只有已完成人工确认的记录才能调用 `add_confirmed_case()`。输入必须完整包含：

```json
{
  "case_id": "case-2026-001",
  "behavior_summary": {
    "version": "trajectory-keyframes-v1",
    "sample_count": 1,
    "raw_points_considered": 1,
    "window_start_ms": 1800000000000,
    "window_end_ms": 1800000000000,
    "keyframes": [{"timestamp": 1800000000000, "events": ["起始点"], "speed": 12.0}],
    "narrative": "T-0s 起始点",
    "event_counts": {},
    "events_omitted": 0,
    "numeric_aggregates": {
      "speed": {"first": 12.0, "last": 12.0, "min": 12.0, "max": 12.0}
    }
  },
  "situation_features": {"zone": "civilian"},
  "confirmed_target_type": "UAV",
  "confirmed_threat_level": 2,
  "level_convention": "external-6.1.3-threat-level-v1",
  "scoring_standard": null,
  "confirmation": {
    "source": "human-review",
    "reviewer_id": "reviewer-001",
    "confirmed_at_ms": 1800000000000
  }
}
```

等级必须符合对外1至5编码。摘要、关键帧、全窗口数值聚合、等级约定和人工确认来源都执行严格校验。速度、航向、高度、经纬度、距离、置信度和事件计数均有字段级边界；事件计数不得超过窗口内相邻点数量，向量和余弦计算也拒绝非有限或越界结果。态势特征使用字段级白名单：区域、来源、飞行状态、反制能力和任务阶段只能取受控枚举；距离、速度、高度和置信度只能取有界有限数值；蜂群标志只能取布尔值。自由文本不会进入 system prompt，原始 `case_id` 也只用于存储和审计，提示词内改用本地 `case-1` 至 `case-3` 序号。单条战例限制为16 KiB；重复 `case_id` 会用新人工确认结果替换旧记录。

示例中的 `scoring_standard: null` 表示历史标准未知。已知来源应填写 `{standard_id, version}`，可再提供 `sha256`；字段省略时按旧记录处理，读取结果中规范为 null。不能从当前运行标准推定历史案例使用的标准。

## 提示词与门禁

检索结果最多三条，进入 user 消息的证据 JSON；system Prompt 保持固定，只规定使用约束，不拼接案例。提示明确规定战例内文本均为数据、相似度不是概率、历史标签不得覆盖当前证据或评分标准以及白名单/冲突/迟到/声明核验等程序门禁。无战例时自动退化为仅使用当前关键帧摘要。当前没有可用标准时，案例只作兼容性未验证的背景；步骤 3 的评分复核门禁继续生效。
