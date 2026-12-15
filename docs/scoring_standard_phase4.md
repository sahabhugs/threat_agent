# 正式评分标准：步骤 4 RAG 版本兼容与审计

## 已确认的政策

案例以评分标准 ID 和版本判断兼容。哈希为可选信息：双方都有时必须一致；缺少哈希不直接排除案例。旧案例不自动补写当前标准身份。没有可用的批准标准时，历史案例可以作为明确标记的背景，不能替代评分依据；步骤 3 的强制复核门禁保持生效。

本步骤不涉及 Gold、Benchmark 或校准，不新增测试用例，也不导入真实业务阈值。

## 案例身份

`validate_confirmed_case()` 新增可选 `scoring_standard`，格式如下：

```json
{
  "standard_id": "IG2.482.062/V1.0.2",
  "version": "1.0.2",
  "sha256": null
}
```

这里的 sha256 是案例所采用评分标准的机器表示哈希，不是案例内容哈希或 Word 字节哈希；可以省略。填写时必须为64位小写十六进制。ID 和版本必须为非空、可严格编码为 UTF-8 的字符串。整个字段缺失或为 null 时表示历史标准未知，读取后显式规范为 null；不伪造来源或审批状态。

案例仍需经过原有人工确认、等级编码、行为摘要、特征白名单、向量与长度检查。没有新增 API/Kafka 写入入口；现有程序调用 `add_confirmed_case()` 方式保持兼容。

## 检索与模型侧筛选

`MemoryStore` 和 `SQLiteStore` 都接收可选 `scoring_standard_context`。评估服务只构建一次当前标准上下文，供检索和 Prompt 使用。仅当上下文为 AVAILABLE（已声明批准、等级约定兼容且已生效）时，启用当前标准匹配。

| 兼容状态 | 中文含义 | 有当前可用标准时 |
|---|---|---|
| `MATCHED_CONTENT` | ID、版本、双方哈希均一致 | 可用作参考 |
| `MATCHED_VERSION_CONTENT_UNVERIFIED` | ID、版本一致，至少一方未提供哈希，内容一致性未验证 | 可用作参考 |
| `STANDARD_IDENTITY_MISSING` | 历史标准身份缺失 | 排除 |
| `STANDARD_ID_MISMATCH` | 标准 ID 不一致 | 排除 |
| `STANDARD_VERSION_MISMATCH` | 标准版本不一致 | 排除 |
| `STANDARD_CONTENT_MISMATCH` | 双方有哈希但内容不一致 | 排除 |

当前标准不可用时不宣称匹配：旧案例标记 `STANDARD_UNKNOWN`（标准未知），有历史标准身份的案例标记 `CURRENT_STANDARD_UNAVAILABLE`（当前没有可比较的可用标准）。这两类只作为兼容性未验证的背景。

存储检索先完成过滤，再按余弦相似度降序和 case_id 稳定排序，返回 Top-K；默认3条，程序接口最多10条。被排除的高相似度案例不会占用名额。模型消息构建器再次校验案例与兼容性，不信任上游提供的 `standard_compatibility` 标记；最多检查前10个候选，过滤后最多发送3条。

共享的 `build_case_context()` 同时生成模型投影和审计选择，保留标准身份及兼容状态。模型侧只使用 case-1 至 case-3 引用，实际 case_id 留在审计中；人工确认人员标识与来源文档路径不进入投影。没有案例时，实际 user 消息不包含 rag_context。

system Prompt 保持固定，案例只在 user JSON 中出现。Prompt 明确区分版本匹配、内容匹配和未验证背景；任何状态都不等于当前评分正确，历史等级/分数不能直接复制。

## SQLite 迁移

为 confirmed_cases 增加三个可空列：`scoring_standard_id`、`scoring_standard_version`、`scoring_standard_sha256`，并增加 ID/版本索引。旧行新增列均为 NULL，body、向量与人工确认记录不重写。数据库角色门禁仍先于迁移执行，不绕过未分类旧原型数据库的拒绝规则。

新写入同时保存规范化 body 与标准列；检索时重新校验 body，并核对列与 body 一致性，损坏或矛盾的记录不参与检索。标准匹配使用参数化 SQL，再由共享兼容函数复核。旧记录保留，不因标准不兼容而删除；本次不修改案例保留期限或覆盖写入语义。

## 审计范围

产生候选的结果增加 `rag_audit`，记录：

- 固定检索政策版本 `standard-aware-cases-v1`，当前匹配模式与哈希政策。
- 最终投影中的案例 ID、case-N 引用、相似度、历史标准身份和兼容状态；不把初始召回但最终被过滤的案例算作已选案例。
- `context_sha256`：规范化 RAG 投影的哈希；没有投影时，对 JSON null 计算。
- `model_messages_sha256`：内置 `build_messages(view)` 产生的完整规范 messages 数组哈希，覆盖标准上下文、当前证据与最终 RAG 投影。
- `prompt_sha256`：固定 SYSTEM_PROMPT 的 UTF-8 哈希。

前两种 JSON 内容哈希使用 `json.dumps(..., ensure_ascii=False, sort_keys=True, separators=(',', ':'))` 编码为 UTF-8。来源身份哈希与这些运行输入哈希含义不同。

`model_call_status` 标记 RETURNED（返回可解析候选）、FAILED（模型调用失败）或 INVALID_OUTPUT（候选未通过契约校验）。后两类也保留该次调用准备的 RAG 选择审计，但不能据此证明模型实际收到或使用了内容。零信源、缺数据和上下文超限等调用前早退路径不伪造 RAG 使用记录。

messages 哈希对应内置适配器使用的规范消息，不是完整 HTTP 请求、模型权重或模型真实行为的证明；自定义模型实现是否遵守 build_messages 约定也不能由该哈希证明。原有 snapshot_sha256 语义不变，仍只覆盖排除 action_status 后的 fusion/operation/history。

## 验证

基线和现有测试报告保存于 `baseline/formal-scoring-phase4-20261201/`。仅调整现有 RAG 完整 user JSON 断言，明确新增身份、兼容标记和政策字段；保留 Top-3、固定 system 消息、非法案例/相似度拒绝及历史摘要检查。不新增测试文件或测试用例，不以工程回归证明真实业务准确率。

最终回归：现有 189 项全部通过，失败和导入错误均为 0。语法、导入和 JSON 解析检查通过；代码审查发现的标准身份非法 Unicode 编码问题已修复，最终复核未发现重要问题。未加载真实模型权重，也没有以当前标准身份给旧案例补写来源。
