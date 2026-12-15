# shadow.db 数据字典

2026-12-14 只读核对本机 SQLite 主库。行数是核对时的快照，不是固定配置。此文件不含身份令牌、消息原文或业务取值样本。

## 阅读说明

- 初始快照为 13 张业务表、78 个显式列。新增采纳表及人工分数字段后为 14 张业务表、83 个显式列。未声明 NOT NULL 的列还须结合主键和应用约定理解。SQLite 的 TEXT PRIMARY KEY 不等价于显式 NOT NULL。
- INTEGER 时间字段以 Unix 毫秒表示，TEXT 时间使用带时区的 ISO 8601。BLOB 是字节，TEXT 中也有序列化 JSON。REAL 列可保存含小数的分数，空值不代表零。
- inbox 另有唯一约束 (topic, partition_id, offset_id)。review_archive 的主键是 (topic, version)，conversation_message 的主键是 (conversation_id, revision, role)。operations 和 targets 未显式声明主键。
- 声明的外键有 outbox.source_inbox_id → inbox.inbox_id、draft_source.draft_id → draft.id、conversation_message.conversation_id → conversation.id、review_adoption.draft_id → annotation.draft_id。SQLite 外键执行取决于连接设置。其他关联由程序维护。
- 浏览器身份对应浏览器配置，不等于实际人数。Cookie 过期不意味着本地记录被清除。

## inbox · 原始输入消息（2 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `inbox_id` | `INTEGER PRIMARY KEY AUTOINCREMENT` | 自增的本地消息编号 |
| `topic` | `TEXT NOT NULL` | 来源主题 |
| `partition_id` | `INTEGER NOT NULL` | 来源分区编号 |
| `offset_id` | `INTEGER NOT NULL` | 该分区内的消息偏移量 |
| `event_ms` | `INTEGER NOT NULL` | 原始事件时间 |
| `kind` | `TEXT NOT NULL` | 输入消息类别 |
| `body` | `BLOB NOT NULL` | 原始消息字节，可能不是有效 JSON |
| `state` | `TEXT NOT NULL` | 消息处理状态，与发布状态分开 |
| `error` | `TEXT` | 处理失败信息，可空 |
| `created_ms` | `INTEGER NOT NULL` | 首次入库时间 |
| `updated_ms` | `INTEGER NOT NULL` | 处理状态最后更新时间 |

## operations · 上下文快照（1 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `effective_ms` | `INTEGER NOT NULL` | 快照的业务生效时间 |
| `body` | `TEXT NOT NULL` | 快照 JSON 文本 |
| `source_meta` | `TEXT NOT NULL DEFAULT '{}'` | 来源元数据 JSON，默认空对象 |
| `stored_ms` | `INTEGER NOT NULL DEFAULT 0` | 本地保存时间，旧记录可能为 0 |

## targets · 输入记录历史（1 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `station` | `TEXT NOT NULL` | 来源站点标识 |
| `target_id` | `TEXT NOT NULL` | 记录对应的目标标识，单独不唯一 |
| `event_ms` | `INTEGER NOT NULL` | 业务事件时间 |
| `body` | `TEXT NOT NULL` | 输入记录的 JSON 文本 |
| `stored_ms` | `INTEGER NOT NULL DEFAULT 0` | 本地保存时间，旧记录可能为 0 |

## confirmed_cases · 独立的已确认案例库（0 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `case_id` | `TEXT PRIMARY KEY` | 案例唯一标识 |
| `body` | `TEXT NOT NULL` | 案例内容 JSON |
| `embedding` | `TEXT NOT NULL` | 向量数组的 JSON 文本 |
| `embedding_version` | `TEXT NOT NULL DEFAULT 'legacy-unverified'` | 向量格式版本，旧资料可标记为未验证 |
| `level_convention` | `TEXT NOT NULL DEFAULT 'legacy-unverified'` | 等级约定标识，旧资料可标记为未验证 |
| `stored_ms` | `INTEGER NOT NULL` | 本地保存时间 |
| `scoring_standard_id` | `TEXT` | 关联标准编号，旧资料可空 |
| `scoring_standard_version` | `TEXT` | 关联标准版本，旧资料可空 |

## outbox · 输出消息及发布状态（1 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `output_id` | `TEXT PRIMARY KEY` | 输出消息的版本 ID，复核关联使用此值 |
| `source_inbox_id` | `INTEGER NOT NULL` | 引用 inbox.inbox_id |
| `topic` | `TEXT NOT NULL` | 输出主题 |
| `key_bytes` | `BLOB NOT NULL` | 消息键字节，复核结果对应目标编号的 UTF-8 编码 |
| `body` | `BLOB NOT NULL` | 完整输出报文字节，结果正文为 JSON |
| `headers` | `TEXT NOT NULL` | 消息头的 JSON 键值对列表，复核标记在此 |
| `state` | `TEXT NOT NULL` | PENDING 待发布、PUBLISHED 已发布、QUARANTINED 已隔离 |
| `attempts` | `INTEGER NOT NULL DEFAULT 0` | 发布尝试计数，初始为 0 |
| `created_ms` | `INTEGER NOT NULL` | 出站记录创建时间 |
| `published_ms` | `INTEGER` | 确认发布的时间，尚未发布可空 |
| `quarantine_reason` | `TEXT` | 隔离原因，未隔离可空 |

## review_topic · 归档范围（1 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `topic` | `TEXT PRIMARY KEY` | 已登记结果主题 |
| `started_at` | `TEXT NOT NULL` | 首次登记时间，统计覆盖起点，不是最早事件时间 |

## review_archive · 被覆盖或删除版本的摘要（0 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `topic` | `TEXT NOT NULL` | 原结果主题，联合主键之一 |
| `version` | `TEXT NOT NULL` | 原 outbox.output_id，联合主键之一 |
| `record_key` | `BLOB NOT NULL` | 原 outbox.key_bytes |
| `created_ms` | `INTEGER NOT NULL` | 原出站记录的创建时间，不是归档发生时间 |
| `state` | `TEXT NOT NULL` | 删除前最后发布状态 |
| `original_score` | `REAL` | 原分数，无法恢复时为空 |
| `original_level` | `TEXT` | 原等级文本，无法恢复时为空 |
| `original_reason` | `TEXT` | 原理由，无法恢复时为空 |
| `review_required` | `INTEGER` | 人工复核标记，1 是、0 否、NULL 未知 |

## browser_session · 浏览器身份（5 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `id` | `TEXT PRIMARY KEY` | 与本地 Cookie 对应的身份令牌。不是人名，不应公开或导出给其他人 |

## conversation · 会话当前状态（5 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `id` | `TEXT PRIMARY KEY` | 会话编号 |
| `owner` | `TEXT NOT NULL` | 浏览器身份，对应 browser_session.id |
| `revision` | `INTEGER NOT NULL` | 从 0 起的轮次版本，并发更新时检查 |
| `state` | `TEXT NOT NULL` | 最新上下文 JSON，不是逐轮原文 |

## conversation_message · 逐轮会话消息（4 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `conversation_id` | `TEXT NOT NULL REFERENCES conversation(id)` | 引用 conversation.id |
| `revision` | `INTEGER NOT NULL` | 本轮版本号，同轮的用户与助手消息相同 |
| `role` | `TEXT NOT NULL` | user 或 assistant |
| `payload` | `TEXT NOT NULL` | 本条消息的 JSON 文本，包含输入或答复及相关展示数据 |
| `created_at` | `TEXT NOT NULL` | 该轮写入时间，用户和助手共用此时间 |

## draft · 人工复核草稿（0 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `id` | `TEXT PRIMARY KEY` | 草稿编号 |
| `owner` | `TEXT NOT NULL` | 浏览器身份 |
| `record_id` | `TEXT NOT NULL` | 逻辑记录编号，即当前实现的目标编号 |
| `proposed_level` | `TEXT NOT NULL` | 建议等级文本，1 至 5，单独建议分数时用 inherit 表示保存时沿用当前等级，旧版中文值不自动转换 |
| `reason` | `TEXT NOT NULL` | 用户填写的建议理由 |
| `proposed_score` | `REAL CHECK (proposed_score BETWEEN 0 AND 100)` | 人工建议分数，未提出时为 NULL |

## draft_source · 草稿对应的原始版本（0 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `draft_id` | `TEXT PRIMARY KEY REFERENCES draft(id)` | 引用 draft.id，每份草稿最多一份来源 |
| `version` | `TEXT NOT NULL` | 原 outbox.output_id，原报文覆盖后仍保留 |
| `evaluated_at` | `TEXT NOT NULL` | 由原报文 sendTime 转成的 UTC 时间 |
| `level` | `TEXT NOT NULL` | 原始等级 |
| `reason` | `TEXT` | 原始理由，可空 |
| `score` | `REAL` | 原始分数，历史缺失为 NULL |

## annotation · 已确认的人工建议（0 行）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `sequence` | `INTEGER PRIMARY KEY` | 本表整数主键，用于确定确认顺序 |
| `draft_id` | `TEXT NOT NULL UNIQUE` | 唯一草稿编号，重复确认不会新增一行 |
| `owner` | `TEXT NOT NULL` | 浏览器身份 |
| `record_id` | `TEXT NOT NULL` | 逻辑记录编号，跨版本相同 |
| `proposed_level` | `TEXT NOT NULL` | 确认时的建议等级文本 |
| `reason` | `TEXT NOT NULL` | 确认时的人工理由 |
| `saved_at` | `TEXT NOT NULL` | 确认成功的 UTC 时间 |
| `proposed_score` | `REAL CHECK (proposed_score BETWEEN 0 AND 100)` | 人工建议分数，未提出时为 NULL |

## review_adoption · 离线复核采纳记录（新增）

| 字段 | SQL 声明 | 含义 |
|---|---|---|
| `draft_id` | `TEXT PRIMARY KEY REFERENCES annotation(draft_id)` | 已保存建议的唯一编号。通过关联建议和来源表获取本人身份、等级、理由和版本。 |
| `adopted_at` | `TEXT NOT NULL` | 首次采纳该建议的 UTC 时间。每个版本取本人已采纳建议中 sequence 最大的一条作为离线正式复核结果。 |
| `effective_score` | `REAL CHECK (effective_score BETWEEN 0 AND 100)` | 本人采纳后的离线分数。未建议分数时沿用同版本上次采纳分数或原分数，无法追溯时为 NULL。 |

## sqlite_sequence · SQLite 系统表（1 行）

| 字段 | 说明 |
|---|---|
| name | 使用 AUTOINCREMENT 的表名。当前建表语句中为 inbox。 |
| seq | SQLite 维护的自增序号，不是现存记录总数。 |

## JSON 字段和独立列的区别

| 位置 | 内容及口径 |
|---|---|
| outbox.body → sendTime | 报文时间，Unix 毫秒，区别于 outbox.created_ms 和 published_ms。 |
| outbox.body → threatAssessment[0] | 当前报文中观察到 level（文本）、score（当前样本为整数）、assess_reasoning（文本）、AI_confidence（数值）、threat_type（文本）。它们不属于 outbox 表独立列。 |
| outbox.headers | agent-review-required 对应 true 或 false 文本。接口以布尔值或 null 表示，归档以整数或 NULL 表示。 |
| conversation.state | 随对话变化，可含 page_record_id、record_id、listed_target_ids 和 pending。依次对应已打开的记录、最近解析记录、最近列表及尚未完成的复核信息。 |
| conversation_message.payload | 用户消息可含 kind、text、page_record_id、selected_record_id。助手消息可含 kind、text、source、records、target_ids、draft、options、annotations 或 statistics，随答复类型变化。并非每行都有全部字段。 |

## 追溯和统计边界

- 记录编号 record_id 关联同一目标，version 区分每次结果。查已确认建议的原始分数、等级和理由时，按 annotation.draft_id 关联 draft_source.draft_id。旧建议可能没有对应来源。
- 结果主题已登记时，archive_review_version 在 outbox 删除一行后将其摘要写入 review_archive。同一主题和版本再次冲突时仅更新 state。普通状态更新并不生成独立的历史行。摘要无法还原原始报文，且未单独记录删除时间。
- 点击确认写入 annotation，不改写 outbox。已确认草稿仍在 draft 中，不能把草稿总数当成待确认数。confirmed_cases 是另一张表，确认网页建议不会自动在其中增加案例。
- level_format、has_more、partial 是接口计算值，不是表列。旧会话没有逐轮原文时不补造；新会话每个成功轮次写入两条消息。会话和归档目前不自动清理。

## 显式索引

以下 9 个索引来自实际库，不计 SQLite 因主键或唯一约束创建的自动索引。

```sql
CREATE INDEX idx_targets_history ON targets(station, target_id, event_ms);
CREATE INDEX idx_inbox_state ON inbox(state, event_ms);
CREATE INDEX idx_inbox_waiting_created ON inbox(state, created_ms) WHERE state='WAITING_OPERATION';
CREATE INDEX idx_outbox_state ON outbox(state, created_ms);
CREATE INDEX idx_cases_scoring_standard ON confirmed_cases(scoring_standard_id, scoring_standard_version);
CREATE INDEX annotation_history ON annotation(owner, record_id, sequence);
CREATE INDEX review_latest ON outbox(topic, key_bytes, created_ms);
CREATE INDEX review_order ON outbox(topic, created_ms);
CREATE INDEX conversation_owner ON conversation(owner);
```
