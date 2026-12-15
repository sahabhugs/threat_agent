# 评估 Agent 与离线复核服务输入输出接口规范

> 依据仓库当前实现整理，核对日期：2026-12-15。本文描述已实现的接口；业务 Topic、模型和数据库路径以运行环境配置为准。示例使用虚构数据。

## 1. 范围与数据流

| 组件 | 输入 | 输出 | 用途 |
| --- | --- | --- | --- |
| 主评估 Agent | Kafka 融合数据、Kafka 作战要素；可选本机调试 HTTP | Kafka 评估结果或错误；本机调试响应 | 按融合事件时间绑定作战要素并评估 |
| 离线复核服务 | 浏览器或 HTTP 客户端请求、同一 SQLite 数据库 | HTTP JSON、网页展示、复核记录 | 查询已保存结果和输入，进行人工复核 |

主评估 Agent 的 Kafka 消费、评估、持久化和发布通过 Inbox/Outbox 流程连接。离线复核服务不直接消费 Kafka；它读取 SQLite 中的结果、融合输入及作战要素。主 Agent **按融合事件时间**选择作战要素；复核服务查询“当前作战要素”时，选择**查询时刻已生效的最新快照**。两者可能不是同一版本。

实现依据：[Kafka 消费与发布](../threat_agent/kafka_app.py)、[评估与校验](../threat_agent/core.py)、[复核数据读取](../offline_review/storage.py)。

## 2. 主评估 Agent：Kafka 输入

### 2.1 Topic、编码与消息元数据

消息体均为 UTF-8 JSON 对象。消费者读取 Kafka Record Timestamp、Topic、分区和位点；融合消息的 Kafka Key 不参与输入校验或目标选择。一个融合消息触发一次评估，一个作战要素消息更新快照。

| 方向 | 影子模式固定 Topic | 显式业务模式默认 Topic | 用途 |
| --- | --- | --- | --- |
| 输入 | `agent.test.fusion.v1` | `MultiSrcFusData` | 融合目标报文 |
| 输入 | `agent.test.operations.v1` | `OperationalElements` | 作战要素快照或增量 |
| 输出 | `agent.test.threat-results.v1` | `threatResult` | 评估结果 |
| 输出 | `agent.test.errors.v1` | `agent.threat.errors.v1` | 拒绝或处理失败 |

默认 `AGENT_PUBLISH_MODE=shadow` 且 `AGENT_FIXTURES_ONLY=true`，只接受内置虚构样例。业务模式要求显式设置 `AGENT_PUBLISH_MODE=business`、`AGENT_FIXTURES_ONLY=false`、Broker 地址及允许的 Broker 主机；业务 Topic 可用环境变量覆盖。配置见 [routing.py](../threat_agent/routing.py) 和 [.env.example](../.env.example)。

### 2.2 融合数据报文

顶层只允许下列字段；未知字段拒绝。表中“可选”指字段可以缺省，不代表其值在任何类型下都有效。

| 字段 | 必填 | 实现中的主要约束或作用 |
| --- | --- | --- |
| `target_id` | 是 | 非空字符串，目标标识 |
| `reportingStation` | 是 | 非空字符串，来源站 |
| `blacklisted` | 是 | 布尔值；代码内规范为白名单语义，不改写原输入 |
| `sourceRadarTargets` | 是 | 雷达目标数组，可为空 |
| `sourceOpticTargets` | 是 | 光电目标数组，可为空 |
| `sourceRadioSignalEntitys` | 是 | 无线电信号数组，可为空 |
| `sourceRadioPhotoTargetEntitys` | 是 | 无线电测向目标数组，可为空 |
| `fusionId` | 否 | 非空字符串；缺省时由输入身份补齐 |
| `timestamp` | 否 | 非负 Unix 毫秒；缺省时用 Kafka Record Timestamp |
| `sendTime` | 否 | 非负 Unix 毫秒 |
| `target_type` | 否 | 整数 0–4 |
| `aircraft_type` | 否 | 字符串或 `null` |
| `speed`、`altitudeM`、`horizontalRangeM`、`distanceToDeviceM` | 否 | 非负有限数 |
| `confidence` | 否 | 0–1 的有限数 |
| `heading` | 否 | 0–360 的有限数 |
| `latitude`、`longitude` | 否 | 分别为 -90–90、-180–180 的有限数 |

四路信源记录的允许字段如下；数组元素还必须包含对应的必填字段。

| 信源数组 | 元素必填字段 | 其他允许字段 |
| --- | --- | --- |
| `sourceRadarTargets` | `target_id`, `quality_meta`, `lon`, `lat`, `alt_m`, `radial_speed_m_s` | `azimuth_deg`, `elevation_deg`, `slant_range_m`, `vx_m_s`, `vy_m_s`, `vz_m_s`, `rcs`, `target_type`, `raw_payload` |
| `sourceOpticTargets` | `target_id`, `quality_meta`, `lon`, `lat`, `alt_m`, `ptz_azimuth_deg`, `ptz_elevation_deg`, `estimatedRange` | `img_x0`, `img_y0`, `img_x1`, `img_y1`, `detect_confidence`, `target_type`, `thumbnail_jpeg`, `visibleImage`, `infraredImage`, `visibleWidth`, `visibleHeight`, `infraredWidth`, `infraredHeight`, `thermalSignature`, `raw_payload` |
| `sourceRadioSignalEntitys` | `signal_id`, `quality_meta`, `center_freq_hz`, `bandwidth_hz`, `power_dbm`, `Link_Type`, `recog_confidence` | `doa_azimuth_deg`, `doa_elevation_deg`, `lon`, `lat`, `alt_m`, `modulation_type`, `signal_label`, `duration_ms`, `target_model`, `remote_control`, `video_transmission`, `protocolType`, `raw_payload` |
| `sourceRadioPhotoTargetEntitys` | `target_id`, `Sn`, `Link_Type`, `quality_meta`, `lon`, `lat`, `Altitude`, `Height`, `Yaw`, `center_freq_hz`, `bandwidth_hz` | `VelNorth`, `VelEast`, `VelUp`, `Factory`, `Type`, `raw_payload` |

每个 `quality_meta` 必须包含 `source_id`（非空字符串）、`sensor_time_us`（非负整数，微秒）、`gateway_recv_time_us`（非负整数，微秒）、`trust_level`（0–3）和 `verify_status`（0–3）。还允许 `snr_db`、`signal_power`、`msg_version`、`remark`。`Link_Type` 若出现，必须是字符串编码 `"0"`–`"5"`；`detect_confidence`、`recog_confidence` 若出现，范围为 0–1。`raw_payload`、`thumbnail_jpeg`、`visibleImage`、`infraredImage` 在模型输入投影时要求有效 Base64 字符串，并以“存在／字节数”替代原始编码。**并非上表所有可选信源字段都有逐字段类型校验**，不能把字段名推断成未实现的约束。

校验源：[core.py](../threat_agent/core.py)。

### 2.3 作战要素报文

完整快照必须包含全部七个顶层字段，且不能有未知字段。

| 字段 | 类型与约束 |
| --- | --- |
| `plan_id` | 非空字符串；计划标识 |
| `zone_id` | 整数 1–6 |
| `mode` | 整数 1 或 2 |
| `work_mode` | 整数 0 或 1 |
| `defense_center` | 恰好一个对象的数组；对象含 `lat`、`lon`、`hight`，均为有限数；经纬度受坐标范围约束 |
| `protected_zone` | 恰好一个对象的数组；对象含非负有限数 `radius_Y`、`radius_G`、`radius_J`，且 `radius_J ≤ radius_G ≤ radius_Y` |
| `action_status` | 恰好一个对象的数组；对象含 `Status_1` 至 `Status_8`，每项为整数 0 或 1 |

同一 `plan_id` 的后续消息可仅包含待更新字段；`defense_center` 和 `protected_zone` 支持单对象内的叶子字段合并，`action_status` 整体替换。首次消息或新 `plan_id` 必须形成完整快照。空更新、`null` 更新被拒绝。作战要素的生效时间取 Kafka Record Timestamp；评估选择 `effective_ms ≤ fusion.timestamp` 的最新快照。见 [合并规则](../threat_agent/core.py) 和 [消费入口](../threat_agent/kafka_app.py)。

## 3. 主评估 Agent：Kafka 输出

### 3.1 影子模式结果

结果 Topic 的 JSON 外层包含：

| 字段 | 含义 |
| --- | --- |
| `schema_version` | 固定 `agent-threat-v1` |
| `agent` | 评估结果对象，含 `status`、目标身份、候选等级／分数、证据、理由、复核原因等；具体字段随评估状态变化 |
| `source` | 原融合消息的 `topic`、`partition`、`offset`、`timestamp` |
| `message_id` | 根据输入 Topic／分区／位点构造的稳定消息 ID |

`agent.human_review_required` 为 `true`。影子结果的 Kafka Key 为 UTF-8 `reportingStation:target_id`。发布前移除兼容业务报文字段。可核对 [pipeline.py](../threat_agent/pipeline.py) 与 [输出 Schema](../contracts/assessment-output-v1.schema.json)。

### 3.2 业务模式结果

结果 JSON **复制融合输入字段**，将 `sendTime` 更新为生成结果的 Unix 毫秒，并新增一个元素的 `threatAssessment` 数组。以下是字段结构示意，`...` 不是实际 JSON 字段：

```json
{
  "target_id": "DEMO-OBJECT",
  "reportingStation": "DEMO-STATION",
  "blacklisted": false,
  "sourceRadarTargets": [],
  "sourceOpticTargets": [],
  "sourceRadioSignalEntitys": [],
  "sourceRadioPhotoTargetEntitys": [],
  "sendTime": 1791943200100,
  "threatAssessment": [{
    "level": "3",
    "score": 72,
    "assess_reasoning": "虚构的评估理由",
    "threat_type": "2",
    "AI_confidence": 92.0
  }]
}
```

上例只说明**输出字段形状**；四路信源均为空的真实处理会产生 `NO_SENSOR_EVIDENCE`，业务模式不会发布上例这样的评估结果。

| `threatAssessment[0]` 字段 | 约束 |
| --- | --- |
| `level` | 必填，字符串 `"1"`–`"5"` |
| `score` | 必填，有限数，0–100 |
| `assess_reasoning` | 必填，非空字符串 |
| `threat_type` | 可选，字符串 `"0"`–`"4"` |
| `AI_confidence` | 可选，有限数，0–100 |

业务消息 Key 为 UTF-8 `target_id`。`agent-message-id`、`agent-assessment-status`（`ASSESSED` 或 `REQUIRES_REVIEW`）、`agent-review-required`（`true`／`false`）及 `source-topic`、`source-partition`、`source-offset` 放在 Kafka Header。业务 JSON 不含 Agent 私有 `message_id`、`status`、`agent`、`audit` 字段。[业务适配](../threat_agent/response_adapter.py) · [发布校验](../threat_agent/kafka_app.py)

### 3.3 错误与投递语义

错误 Topic 的 JSON 包含 `schema_version: "agent-error-v1"`、`error_code`、`source` 和稳定 `message_id`；`source` 给出输入 Topic、分区、位点和时间戳。常见错误码包括 `INVALID_JSON`、`VALIDATION_ERROR`、`PROCESSING_ERROR`、`SANDBOX_FIXTURE_REJECTED`。缺少作战要素时融合消息先进入 `WAITING_OPERATION`，待要素到达后重处理；并非立即作为错误发布。

发布采用 **at-least-once**：Broker 已确认但 Outbox 尚未标记完成时，重启后可能重发。下游应按 `agent-message-id` Header 去重。不可发布的本地 Outbox 记录会隔离；暂时性传输失败保留待重试状态。[处理流程](../threat_agent/pipeline.py) · [Kafka 发布](../threat_agent/kafka_app.py)

## 4. 主评估 Agent：本机诊断 HTTP

这是主 Agent 的另一入口，默认绑定 `127.0.0.1:8090`，与离线复核服务的 `8091` 不同。

| 方法与路径 | 输入 | 输出／条件 |
| --- | --- | --- |
| `GET /health/live` | 无 | `{"status":"live"}` |
| `GET /health/ready` | 无 | 就绪时返回状态、存储计数、模型加载状态；未就绪返回 HTTP 503 |
| `POST /debug/v1/operations?event_ms=<毫秒>` | 作战要素 JSON 对象 | 仅 `AGENT_DEBUG_ENABLED=true` 时注册；使用独立调试库 |
| `POST /debug/v1/assess` | 融合数据 JSON 对象 | 仅调试模式注册；使用同一持久化处理链 |

调试提交返回处理状态，例如 `DONE`、`WAITING_OPERATION` 或带 `error_code` 的 `FAILED`。默认仅接受内置沙箱样例；不应作为业务报文提交入口。见 [api.py](../threat_agent/api.py)。

## 5. 离线复核服务：HTTP 输入输出

服务默认绑定 `127.0.0.1:8091`，使用浏览器 Cookie 识别复核人。它读取与主 Agent 共用的 SQLite 数据库；结果 Topic 取 `AGENT_RESULT_TOPIC`，代码默认值为 `threatResult`，需与实际主 Agent 输出 Topic 一致。历史会话返回保存时的原回答，重新提问才刷新查询结果。[app.py](../offline_review/app.py) · [复核说明](../offline_review/README.md)

### 5.1 路由清单

| 方法与路径 | 请求参数或请求体 | 成功响应 |
| --- | --- | --- |
| `GET /` | 无 | 复核网页 |
| `GET /v1/review/records` | 可选 `limit`（1–200）、`offset`（≥0） | `records`；分页时含 `has_more` |
| `GET /v1/review/records/{record_id}` | 评估记录 ID | `record`、当前浏览器的 `annotations` |
| `GET /v1/review/statistics` | 无 | 记录数、版本数、状态计数、本人建议数等 |
| `GET /v1/review/conversations` | 当前浏览器身份 | `conversations` 列表 |
| `GET /v1/review/conversations/{conversation_id}` | 会话 ID | `messages`、`page_record_id`、`pending`、`partial` |
| `POST /v1/review/chat` | `ChatInput` JSON | `conversation_id`、`pending`、`kind`、`text` 及按回答类型附加的数据 |
| `POST /v1/review/annotations` | `{"draft_id":"..."}` | 确认草稿结果 |
| `POST /v1/review/adoptions` | `{"draft_id":"..."}` | 旧建议采纳结果 |

`/annotations` 与 `/adoptions` 的 `draft_id` 长度均为 32。参数无效返回 HTTP 422；记录或会话不存在可返回 404；会话并发更新或草稿过期可返回 409；本机模型不可用／超时分别可返回 503／504。各路由的准确条件见 [app.py](../offline_review/app.py)。

### 5.2 问答请求

`POST /v1/review/chat` 接收：

| 字段 | 类型 | 约束与用途 |
| --- | --- | --- |
| `message` | 字符串或 `null` | 最长 1000 字符；问题、建议或确认命令 |
| `page_record_id` | 字符串或 `null` | 最长 128 字符；页面选中的**评估记录 ID**，不是通用作战要素版本号 |
| `conversation_id` | 字符串或 `null` | 最长 32 字符；追问时沿用会话 |
| `confirm_draft_id` | 字符串或 `null` | 32 字符；确认界面所展示的草稿 |
| `selected_record_id` | 字符串或 `null` | 最长 128 字符；从待选记录中选择一条 |

`message` 与 `selected_record_id` 必须恰好提供其一。可在问题中明确写目标 ID；否则使用页面或会话上下文。示例：

```json
{
  "message": "目标 T-20261014-001 的作战要素全部字段",
  "conversation_id": null,
  "page_record_id": null
}
```

### 5.3 字段查询响应

字段查询的 `kind` 通常为 `answer`；找不到目标记录时可返回 `clarification`。关键字段：

| 响应字段 | 含义 |
| --- | --- |
| `text` | 给用户的说明或摘要；不在文本中直接铺开图片和 Base64 |
| `fields` | 真正查到的值，按 `融合输入`、`当前作战要素` 分组；指定类别时只查该类别 |
| `status` | 查询状态，见下表 |
| `missing_fields` | 本次请求但未在所选结果中找到的字段名 |
| `full_query` | 是否识别为全量类别查询 |
| `summary_only` | 是否默认先显示摘要、折叠字段表 |
| `target_id`、`station` | 目标和来源站 |
| `event_ms` | 最新融合输入的事件时间戳，Unix 毫秒 |
| `operation_effective_ms` | 当前作战要素生效时间戳；没有快照时为 `null` |

| `status` | 含义 |
| --- | --- |
| `ok` | 所查字段或类别有值 |
| `partial` | 部分所查字段缺失 |
| `field_empty` | 字段存在但其值为空 |
| `missing_record` | 未找到目标记录 |
| `missing_category` | 查询作战要素时，当前没有已生效的作战要素快照 |
| `missing_field` | 记录存在，但没有所问字段 |
| `category_mismatch` | 所问字段只存在于另一类别；不会用另一类别结果代替 |
| `unsupported` | 未识别要查的字段或类别 |

只指定数据类别时，页面先显示摘要，可展开字段表；明确要求“全部字段”时默认显示字段表。字段表包含中文名、原始字段路径、值和单位，并可展开原始 JSON。图片、二进制和 Base64 值默认折叠。未收录的中文名或单位明确标为“未收录”或“—”。页面展示规则不改变 `fields` 中的原始数据。见 [查询逻辑](../offline_review/dialogue.py) 与 [页面渲染](../offline_review/web/review.js)。

### 5.4 时间口径与历史回答

离线复核服务取目标的**最新一条融合输入**，再取提问时 `effective_ms ≤ 当前时间` 的**最新作战要素**。回答中的两个时间戳是上下文信息；是否返回作战要素必须看 `fields["当前作战要素"]`。历史会话保存当时的响应，不自动重算；旧版回答若把作战要素问题错误地答成融合输入，页面会标出类别不一致并默认隐藏错配数据，但保留原回答供追溯。

依据：[storage.py](../offline_review/storage.py)、[dialogue.py](../offline_review/dialogue.py)、[review.js](../offline_review/web/review.js)。
