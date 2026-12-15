# 正式评分标准：步骤 0 / 1 交付

本轮只增加独立领域模型、加载器和机器表示契约。未修改 Agent、Prompt、模型输出、运行配置、ClaimVerifier、RAG 或复核门禁。未新增或修改测试。

## 基线

`baseline/formal-scoring-phase0-20261201/` 保存修改前的 Prompt、模型输出 Schema、模块与现有测试文件 SHA-256、Python 版本和既有测试报告。Git HEAD 属于父仓库，本目录在记录时尚未被 Git 跟踪，因此同时记录文件哈希；未提交、暂存或回退已有改动。

未加载真实模型，模型 ID / 权重哈希未验证；示例配置不代表运行状态。没有独立批准的 Gold Benchmark，本轮未生成基准准确率或校准结果。

既有测试发现 115 项，结果为 2 项失败、6 项模块导入错误。失败项是专家标注产物与登记来源哈希不同步；导入错误涉及本机 Anaconda SQLite DLL。补充 DLL 搜索路径后错误仍存在，未修改环境安装或项目数据。原始报告保留为 `existing-tests-initial.txt`，补充搜索路径后的报告为 `existing-tests.txt`。这些问题在基线中已存在，本轮不扩展处理范围。

后续环境修复（2026-12-01）：本机未激活 Conda 时 PATH 缺少 `F:\Anaconda3\Library\bin`；此 Python 构建仅调用 `os.add_dll_directory()` 无法解决。现增加 `scripts/run_python.ps1`，为 Python 进程临时补齐安装目录及 DLL 路径，执行后恢复原 PATH。SQLite 3.35.4、存储、API 和 Kafka 模块导入已成功；使用该脚本重跑既有测试共 189 项，187 项通过、2 项失败、无导入错误。剩余两项仍为来源版本锁定与标注产物过期问题，未改动登记哈希或数据集。最新报告见 `baseline/sqlite-environment-repair-20261201/`；此前基线报告保留原样。运行方式见 README 快速验证部分。

## 标准契约与加载

- `threat_agent/scoring_standard.py`：不可变 `ScoringStandard`、结构校验、稳定内容哈希与可序列化副本。嵌套对象和数组也被冻结。
- `threat_agent/scoring_standard_loader.py`：UTF-8 JSON 文件或文本加载；拒绝重复键、非有限数、未知/缺失字段、非法日期、非法哈希及内容哈希不匹配。
- `contracts/scoring-standard-v1.schema.json`：机器表示的 JSON Schema。运行时校验不依赖额外第三方库；内容哈希、重复键等仍由加载器校验。

字段包括 `standard_id`、`version`、`level_convention`、`score_definition`、`criteria`、`exceptions`、`evidence_requirements`、`effective_date`、`approval_status`、`source_document` 和 `sha256`。

`criteria`、`exceptions` 和 `evidence_requirements` 当前约束为非空 JSON 对象组成的数组，内部条款语义留待正式标准结构化及后续验证阶段确定。本轮不解释或执行条款。

`approval_status` 可为 `UNCONFIRMED`、`DRAFT`、`APPROVED`、`REJECTED`、`RETIRED`。生效日期未知时必须显式填写 `null`，不从封面月份推断日期。`APPROVED` 至少要求有效日期、非空分数定义与条款；这只是结构门槛，不是审批真实性、业务完整性或当前适用性的证明。

## 两类哈希

- `source_document.sha256`：来源文件原始字节哈希。
- `sha256`：机器表示删除顶层 `sha256` 后，按 `json.dumps(ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)` 编码为 UTF-8 的 SHA-256。所有其他字段，包括审批状态、来源路径和条款，都参与哈希；对象键顺序、空白排版不参与。

输入可省略顶层 `sha256`，加载器会计算；显式提供时必须吻合。可信调用方可提供 `expected_sha256` 固定预期版本。哈希用于内容追溯，不是电子签名，不能证明审批或阻止有权改写文件的人同时重算哈希。修改版本内容时应由维护方更新版本。

## 来源登记与使用

`scoring_standards/ig2-v1.0.2.source-registration.json` 仅迁移已登记的来源信息；审批状态为 `UNCONFIRMED`，业务条款为空。它不是已获批准、可用于模型评分的完整标准。未读取或改写 Word 源文件，也未从旧 DRL 复制阈值和公式。

```python
from threat_agent.scoring_standard_loader import ScoringStandardLoader

loader = ScoringStandardLoader()
standard = loader.load(
    'docs/scoring_standards/ig2-v1.0.2.source-registration.json',
)
audit_document = standard.to_dict()
```

可选 `source_path` 参数对调用方明确提供的本地来源文件进行字节哈希比对。加载器不会自动打开 JSON 内的 `source_document.path`，不会主动访问网络、读取 Word 正文、加载环境配置或连接 Agent。未提供 `source_path` 时，来源哈希仅为登记值，不能声称已重新核验来源文件。

下一阶段再增加 ContextBuilder 与 Prompt 注入；缺失标准、标准未批准或不适用时的运行门禁将在后续阶段处理。
