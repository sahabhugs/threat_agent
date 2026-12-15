# Qwen 本地微调与 Kafka 等级评估实施指南

更新日期：2026-12-04。用途：指导首次微调、后续重复训练以及训练产物的服务接入。

**本文是已核对现状的实施指南，不是已完成训练或已上线新流程的报告。** 本次只新增本文，未安装依赖、下载权重、执行训练或修改运行服务。附录提供可保存为脚本的参考实现；仅完成静态检查，尚未在完整训练环境运行。

## 1. 已确定的目标

- 使用 Qwen 本地生成模型进行参数高效微调，优先普通 LoRA。
- 模型输入同时包含当前融合数据 fusion 和对应的完整要素快照 operation。
- 模型预测 0～100 的 risk_score；程序根据固定映射计算 level，1 超严重、2 严重、3 中等、4 轻微、5 正常。
- 要素只在初始化及参数变化时下发。接收后更新缓存；正常情况下每条融合消息不必附带或重新请求要素。
- 监听融合数据 Kafka Topic，每次融合消息到达触发评估，绑定一份有效要素快照。
- 最小评估链路取消独立证据核验和人工复核放行流程，保留输入格式、数值范围、模型调用错误等程序检查。
- 四路信源数组为空不能单独作为拒绝评估条件；外层速度、距离、位置等有效字段仍作为输入。
- 先使用现有可评分仿真/agent 标签做训练流程验证，保留来源；不把它们称为真人专家 Gold。

第一阶段验收的是“真实参数更新 → 保存 → 新进程加载 → 实际模型推理 → 返回分数和映射等级”。真实业务准确率需要后续独立数据评测。

## 2. 当前实现与目标的差异

| 项目 | 当前核查结果 | 需要完成的工作 |
|---|---|---|
| 本地模型推理 | model.py 支持 llama_cpp GGUF 和本地 OpenAI 兼容服务 | 接入微调后的基座+适配器或合并模型 |
| 现有训练入口 | train_evaluation_model.py 训练 GaussianThreatClassifier，只使用 fusion 特征预测等级 | 新建 Qwen 微调流程，不能复用其结果声称完成 LLM 微调 |
| 要素存储 | runtime.py 使用 SQLiteStore | 内存缓存完整当前快照，并明确持久恢复或启动重放方式 |
| 要素有效期 | 读取与清理均受本地写入时间 24 小时限制 | 当前有效配置不能因观测数据 TTL 被删除 |
| 要素选择 | 按 fusion.timestamp 选 effective_ms 不晚于该时刻的最新快照 | 保留事件时间语义，缓存需支持必要的版本历史 |
| 更新语义 | 同 plan 支持部分更新；首次或换 plan 要求完整初始化 | 合并并校验后原子替换，不能直接用增量覆盖完整快照 |
| 空信源 | core.py 提前进入只计算 observation_counts 的分支 | 改为检查整体可用字段，将外层信息交给模型 |
| 模型输出 | 当前包含 level、score、claim、解释等，随后进入核验 | 精简为分数预测；服务计算等级 |
| 发布 | 影子发布要求 human_review_required=true；业务适配也依赖状态 | 同步修改结果契约、Kafka 发布校验，不能只删 core.py 的复核代码 |
| 等级映射 | 标准 JSON 有评分条款，仍 UNCONFIRMED，缺少 level_mapping | 单独确认完整五级区间及边界 |

依据文件：`threat_agent/core.py`、`storage.py`、`runtime.py`、`pipeline.py`、`kafka_app.py`、`model.py`、`response_adapter.py`、`evaluation_training.py`。本文相对路径均以 agent-service 为根，文末有可点击链接。

## 3. 要素缓存与 Kafka 触发流程

```mermaid
flowchart TD
  O[初始化或要素更新消息] --> V[合并及校验完整快照]
  V --> C[原子更新内存版本缓存]
  V --> P[保存恢复记录或确保可重放]
  F[融合 Topic 新消息] --> S[读取对应要素快照]
  C --> S
  S --> I[统一输入投影]
  I --> M[已加载的 Qwen 和 LoRA]
  M --> R[解析并校验 risk_score]
  R --> L[固定映射计算 level]
  L --> K[发布结果 Topic]
```

### 3.1 要素更新

1. 初始化时接收完整要素。当前完整契约还包含 work_mode 等字段，以实际 validate_operation 为准，不只复制旧样例。
2. 同一 plan 的增量先与已有快照合并，再校验完整结果。当前 defense_center、protected_zone 支持单元素对象叶子合并；action_status 是整体替换，不能只给一项；null 与空更新会被拒绝。
3. 校验成功后生成本地 operation_version、内容哈希和生效时间，再原子替换缓存。版本号可作为内部元数据，不要求外部现有报文立即增加字段。
4. 一次评估开始时复制或固定不可变快照；推理期间新配置到达不能改变本次输入。
5. 更新要素本身不为所有目标生成新等级。对于已经等待初始化要素的融合消息，可以在要素到达后恢复处理；这是补处理已有融合事件。

### 3.2 时间与乱序

推荐沿用当前语义：融合事件时间为 t，使用 effective_ms <= t 的最新要素。不能把 t 之后的新配置应用到旧融合事件。

只保留一个 latest_operation 无法正确处理迟到融合消息。最小实现可缓存当前和必要的历史版本；保留窗口需覆盖允许迟到范围。当前增量更新并不自动重建后续快照，因此不要声称任意乱序增量都能正确处理。第一版建议规定要素更新有序；检测到乱序增量时请求完整快照或明确报错。

Kafka 不同 Topic/分区之间没有可依赖的全局到达顺序。消费者启动后，应先恢复完整配置或等待首次有效配置；不能因为收到了一条 fusion 就假定初始化已经完成。

### 3.3 长期有效和重启

要素不变化时应持续有效，直到明确更新、撤销或业务定义的失效时刻。观测数据 24 小时清理策略不能清掉当前配置。

推荐“内存用于评估读取 + 本地持久快照用于重启恢复”。这符合下发后存内存的使用方式，也避免进程重启后空缓存。若要求纯内存，部署方必须保证每次启动重放完整初始化；单靠已提交消费位点的普通 Kafka 消费不能保证收到旧初始化。

增量 Topic 不能简单按 plan_id 压缩后只保留最后一个 patch，那可能丢失初始化字段。需要持久化完整快照、独立完整快照 Topic 或显式初始化接口。

在没有任何有效要素时，融合消息进入有上限的等待队列/持久待处理记录；超过约定时限返回技术错误。该等待是输入同步，不是人工复核。

### 3.4 并发和发布

- 模型进程启动时加载一次，不能逐消息加载权重。
- Kafka 接收与推理解耦，采用有界队列；融合消息入队时固定要素版本。
- 第一版可使用单推理 worker，先保证串行正确；负载测试后再提高并发。
- 保留 source topic/partition/offset、fusion ID、operation 版本、模型版本、映射版本，便于复现。
- 继续使用持久 inbox/outbox 与稳定 message_id。提交消费位点和重试要保持现有可恢复语义，不能通过“收到即提交”丢失评估。

## 4. 当前机器检查结果与训练路线

2026-12-04 实测：

| 项目 | 结果 |
|---|---|
| GPU | NVIDIA GeForce GTX 950M，2048 MiB |
| 驱动 | 537.58 |
| 默认 Python | F:\Anaconda3\python.exe，3.8.8 |
| PyTorch | 2.4.1+cpu，CUDA 不可用 |
| Transformers | 元数据版本 4.46.3，但实际导入失败，缺 OfflineModeIsEnabled |
| PEFT / Accelerate / bitsandbytes / TRL | 未安装 |
| Qwen 资产 | 已有 qwen2.5-1.5b-instruct-q4_k_m.gguf；所检查模型目录及默认 HF 缓存未发现 Qwen HF 训练权重 |
| 系统内存 | 未确认，系统查询被拒绝；CPU 训练前需另行确认可用 RAM |

因此当前环境不能直接执行推荐 GPU 微调，也不能仅凭 pip list 判定环境可用。

路线建议：

1. **正式实验：** 在有足够显存且 CUDA/PyTorch 兼容的机器上做 Qwen2.5-1.5B-Instruct 普通 LoRA；先跑一个训练步测峰值显存，不承诺固定显存容量适合所有序列长度。
2. **限定本机：** 新建独立环境，使用 CPU、FP32、小批量做少量训练步，验证参数更新和产物加载。耗时与 RAM 尚未实测，不保证本机能完成。
3. **QLoRA：** 仅在普通 LoRA 的显存预算不足、且目标 GPU/驱动/bitsandbytes 兼容时再选。不能把本机 2GB 显存视为可用 QLoRA 训练条件。

LoRA 保存额外适配器参数，推理仍需匹配的基座；QLoRA 则在量化基座上训练适配器。[PEFT 官方说明](https://huggingface.co/docs/peft/quicktour)、[量化微调说明](https://huggingface.co/docs/transformers/quantization/bitsandbytes)。

## 5. 准备独立训练环境和基座

以下命令是后续操作步骤，本次未执行。使用 Python 3.11 独立环境，避免直接修补当前服务环境。命令在 agent-service 目录执行；先确认机器上已安装对应 Python。

```powershell
py -3.11 -m venv .venv-qwen-train
$trainPython = Join-Path $PWD '.venv-qwen-train\Scripts\python.exe'
& $trainPython -m pip install --upgrade pip
# CPU流程验证；GPU环境应按PyTorch官方安装选择器安装匹配的CUDA构建
& $trainPython -m pip install torch --index-url https://download.pytorch.org/whl/cpu
& $trainPython -m pip install 'transformers>=4.46,<5' 'peft<1' 'accelerate<2' huggingface_hub safetensors
& $trainPython -m pip check
& $trainPython -c 'import torch,transformers,peft,accelerate; print(torch.__version__,transformers.__version__,peft.__version__,accelerate.__version__); print(torch.cuda.is_available())'
```

这些范围是首次构建候选环境，不是经过本机训练验证的版本锁。通过导入、一个训练步、保存和重载检查后，把实际版本固定到本次 run 的 requirements-lock.txt。之后重训使用同一锁文件及相同 Python/CUDA 构建；更换依赖后重新验证。

PyTorch 构建选择依据：[官方安装页](https://pytorch.org/get-started/locally/)。不要在没有核对驱动兼容性的情况下，把 CPU 命令直接替换成任意 CUDA wheel。

基座选择 `Qwen/Qwen2.5-1.5B-Instruct` 的 Hugging Face 格式：config、tokenizer、chat template、safetensors 权重。已有 GGUF 用于推理，不能直接作为下述 Trainer 的训练目录。BGE 嵌入模型也不能替代 Qwen 基座。[Qwen 官方模型卡](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct)。

联网机器可用 huggingface_hub.snapshot_download 下载；记录模型仓库的实际 commit revision，后续固定同一 revision。离线机器复制完整模型目录，并校验文件哈希。

```python
from huggingface_hub import HfApi, snapshot_download
model_id = "Qwen/Qwen2.5-1.5B-Instruct"
revision = HfApi().model_info(model_id).sha
print("Record this revision:", revision)
snapshot_download(model_id, revision=revision,
                  local_dir="models/Qwen2.5-1.5B-Instruct-hf")
```

后续加载使用本地目录和 local_files_only=True，不需要训练数据上传到远端。

## 6. 制作 fusion + operation 训练样本

### 6.1 每条样本必须绑定完整要素

线上 operation 低频下发不意味着训练样本可以省略 operation。制作离线样本时，需要按每条 fusion 的时刻关联、还原完整要素快照，然后把两者放入同一条样本。

推荐每行 JSONL 包含：sample_id、trajectory_group_id、operation_version、input、target、provenance。结构示意如下；空对象和字符串占位不能直接训练。

```json
{
  "sample_id": "case-001",
  "trajectory_group_id": "trajectory-001",
  "operation_version": "snapshot-001",
  "input": {"fusion": {}, "operation": {}},
  "target": {"risk_score": "替换为真实数值标签"},
  "provenance": {"kind": "SIMULATION_AGENT_LABEL"}
}
```

sample_id、分区和答案等审计字段不交给模型。模型只接收 input；目标文本仅为 `{"risk_score": 数值}`。

### 6.2 当前数据提取规则

输入来源：datasets/expert_annotations_v1/train.jsonl 与 evaluation.jsonl。

- fusion 来自原记录 fusion。
- operation 来自原记录 operation，保留原始快照用于审计。
- score 来自 adjudicated_label.score；仅保留 label_status=LABELED 且 score 为 0～100 有限数值的样本。
- SKIP_WHITELIST、REQUIRES_REVIEW 以及空分数不擅自填 0。
- 旧数据 operation 可能不满足更新后的完整 wire schema；数据迁移应记录新增字段来源，不能无记录地伪造初始配置。
- 当前 train 中可评分样本只有 6 条、3 条轨迹；evaluation 原集合继续留作测试。训练侧再按完整轨迹划出验证集；这个规模只能证明流程可运行。
- 不随机按帧切分。同一轨迹及其变体必须在同一集合，不能把相邻两帧分别放进训练和测试。

### 6.3 标签与新映射存在历史冲突

当前训练记录 TRAJ-07-F1 与 TRAJ-07-F2 都是 65.25 分，但等级分别为 2 和 1；后一条包含 RADIAL_SPEED_OVER_120_KMH 调级。当前标准草案也有映射后再上浮等级的条款。

这与已确定的“一个分数固定对应一个等级”不兼容。第一阶段可用原 score 做分数训练流程验证；原 level 仅作历史审计，不能直接拿它评测新映射的准确率。正式等级评测前，要确认新的区间和例外是否通过分数体现，并重新审定冲突标签，保留变更记录；不能暗中重算后仍称原始标签。

### 6.4 统一输入投影

训练与在线必须调用同一个输入整理函数和同一版 system prompt。建议第一版只用当前帧与完整 operation，不加历史和 RAG。必须检查标签是否依赖历史：依赖历史的样本应剔除或按当前帧重新标注；若确需保留原标签，就要把必要历史同时加入训练和推理，不能仅删除历史输入而沿用答案。

对于模型输入：保留有意义的数值、类别和任务上下文；图片/Base64/raw_payload 不直接塞入文本模型；使用明确的缺失标记，不用 0 替代 null。哪些字段保留应形成版本化白名单。当前服务排除了 action_status，该设备状态是否加入需要明确任务价值，不能因“要素完整”便把所有二进制和设备控制状态都塞给模型。

数据集原始快照可以完整保存；模型投影与原始快照是不同产物，应分别记录哈希。

四路明细为空且外层有效的样本应单独覆盖。删掉已有明细后不能无条件沿用原分数标签：若标签依赖被删字段，必须重新标注或只用作无标签推理测试。

## 7. 执行 LoRA 微调

### 7.1 建立运行目录

每次使用新 run_id，例如 outputs/qwen-sft/run-20261204-001。至少归档：

```text
run-.../
  train.jsonl / validation.jsonl / test.jsonl
  dataset-manifest.json
  prompt.txt / projection-version.txt
  train-config.json / environment.json / requirements-lock.txt
  checkpoints/
  adapter/
  baseline-predictions.jsonl / adapted-predictions.jsonl
  metrics.json / release-manifest.json
```

manifest 记录数据文件哈希、基座 revision、适配器哈希、训练参数、随机种子、分区组列表和分数等级映射版本。日志中保存真实训练步数、loss 和峰值资源，而不只保留“训练完成”文字。

### 7.2 初始参数建议

下面是流程试验起点，不是调优结果：LoRA r=8、alpha=16、dropout=0.05，先对 q_proj/v_proj 插入适配器；学习率 1e-4、每设备 batch=1、梯度累积4、seed=42。先做1～2步冒烟，再按验证集表现尝试1～3轮。小样本不要用几十轮训练制造低loss。

实际最大序列长度以完整 token 化统计为准，先测最长样本。输入+答案超长时应报告并调整投影或上下文预算，不静默截去 operation 或训练答案。CPU 用 FP32；GPU 精度按硬件支持选择。r、目标模块、长度、精度变化都需要重新做内存检查。

训练损失只计算 assistant 的分数答案，system/user token 和 padding 标签设为 -100。这里训练的是生成数值 JSON 的语言模型，交叉熵 loss 并不等于分数 MAE；必须另做生成评测。

### 7.3 参考脚本的使用

附录 A 是完整的最小普通 LoRA 训练参考，保存为新脚本后运行。它读取已经完成统一投影的 train/validation JSONL，不负责读取 Kafka、生成标签或实现当前服务改造。

```powershell
# 本节路径是附录保存后的文件，不是仓库已实现命令
& $trainPython .\train_qwen_reference.py --base .\models\Qwen2.5-1.5B-Instruct-hf --train .\prepared\train.jsonl --validation .\prepared\validation.jsonl --out .\outputs\qwen-sft\smoke-001 --max-steps 2 --device cpu
# 冒烟通过后，从同一基座开始新的正式实验；不要复用smoke输出目录
& $trainPython .\train_qwen_reference.py --base .\models\Qwen2.5-1.5B-Instruct-hf --train .\prepared\train.jsonl --validation .\prepared\validation.jsonl --out .\outputs\qwen-sft\run-001 --epochs 3 --device cpu
```

GPU 环境通过验证后改为 --device cuda。CPU 指令不构成本机资源足够的保证。

通过条件：有非零可训练参数；optimizer 执行真实步骤；loss 有限；LoRA 参数发生变化；生成 adapter_model.safetensors 和 adapter_config.json。loss 下降本身不证明业务效果改善。

## 8. 新进程重载、推理和等级映射

1. 结束训练进程，在新进程中加载相同 revision 的 HF 基座。
2. 用 PeftModel.from_pretrained(base_model, adapter_dir) 加载适配器，调用 eval()。
3. 使用同一 tokenizer、chat template、system prompt 和输入投影。
4. 以 do_sample=False 做可比较的生成；明确 max_new_tokens 和总 token 预算。
5. 只解析新生成文本，要求恰含 risk_score，值为有限数且位于0～100。布尔值不能作为数值接受。
6. 解析失败可进行一次明确记录的格式修复重试，不能无限重试或把默认分数当成功结果。
7. 程序使用确认后的五级映射计算等级。映射完整覆盖0～100，无缺口、重叠；边界只有一侧包含。

附录 B 给出分数重载推理参考。保存脚本及单条 sample.json 后可运行：

```powershell
& $trainPython .\infer_qwen_reference.py .\models\Qwen2.5-1.5B-Instruct-hf .\outputs\qwen-sft\run-001 .\prepared\sample.json
```

当前标准 JSON 缺少 level_mapping，本文不编造具体分界线。映射未确定时可以验收分数训练连通性，但“返回正确映射等级”的验收尚未完成。

### 推理接入选择

优先以 Transformers+PEFT 新后端接入，或封装成本地 HTTP 服务供现有适配器调用，避免第一轮同时调试 GGUF 转换。现有响应 Schema 仍要求 claim 等字段，必须同步更新，不能只改模型地址。

若后续必须部署 GGUF，需先加载基座和适配器合并，再用与模型架构兼容的 llama.cpp 转换/量化工具处理。记录转换工具版本，并比较量化前后分数误差、映射等级和边界样本。把旧 GGUF 路径改名不会加载 LoRA；本文不将尚未验证的转换指令写成已可用步骤。

## 9. 最小闭环验收

| 检查 | 通过依据 |
|---|---|
| 训练发生 | 非零参数更新、实际步数、适配器产物 |
| 重载正确 | 新进程加载固定基座及新适配器，记录版本 |
| 融合触发 | 已初始化operation后，fusion到达触发一次评估 |
| 要素复用 | 多条fusion复用同一版本，不要求重复下发 |
| 要素更新 | 更新前后输入快照版本正确，推理中的快照不变化 |
| 长期有效 | 超过24小时无更新仍能使用有效配置 |
| 重启 | 缓存恢复或初始化重放完成后才能评估 |
| 空明细 | 四路空但外层有效仍产生模型分数 |
| 映射 | 分数到等级的边界测试全部符合配置 |
| 错误 | 调用失败、解析失败、缺初始化不伪造成成功数值 |
| 发布 | 结果契约与Kafka发布器接受新的自动评估输出 |
| 去重 | 重复消费不造成不可识别的重复结果 |

对同一固定留出集保存微调前后逐样本输出。报告：有效JSON比例、合法分数比例、分数MAE、耗时分布、调用失败数；映射及标签一致后再报告等级结果。不能把输出失败样本从总体统计中悄悄删除。

现有样本量只支持流程演示，不据此声称模型已学会真实威胁判断。置信度若无可信监督，第一版可以只返回缺失/质量标记；不能人为添加0.9作为准确概率。

## 10. 后续重新训练

1. 新建run目录，保留当前已部署产物。
2. 追加并核对新的fusion-operation配对，记录标签来源；不要从生产模型自己的输出直接生成独立测试答案。
3. 固定测试轨迹，新数据中的同轨迹变体不得进入训练侧；验证集用于选超参数，测试集只做最终比较。
4. 使用同一基座revision、环境锁和输入投影；有变化时作为新的实验因素记录。
5. 默认从固定基座重新训练新LoRA，以便比较。若继续训练旧LoRA，显式记录父适配器、输入数据和可训练加载方式。
6. 断点恢复使用包含optimizer、scheduler、trainer state等的checkpoint；只有adapter目录不等于完整断点。参考脚本未实现resume参数，不能声称其支持精确断点恢复。
7. 重复冒烟、训练、新进程重载、留出评测及Kafka回放。
8. 满足预定条件后，在worker空闲点切换新模型并保留旧版本回退；每条结果记录实际模型版本，不能推理中途替换权重。
9. 归档锁文件、运行配置、数据/基座/适配器哈希和逐样本结果。

## 11. 故障定位

| 现象 | 优先检查 |
|---|---|
| Transformers导入错误 | 独立环境的hub/transformers版本一致性，先做真实import和pip check |
| cuda=False | 是否安装CPU版torch；驱动、设备是否支持目标构建 |
| 显存或RAM不足 | 序列长度、批量、精度、梯度检查点；本机2GB GPU不能承诺可训练 |
| loss=NaN或无变化 | 训练标签mask、有效目标token、dtype、学习率、trainable参数 |
| 输出总是相同分数 | 样本太少、标签分布集中、过拟合或实际没有加载adapter |
| 生成说明而非JSON | 训练/推理prompt是否一致，答案格式及生成长度 |
| Kafka有消息但不评估 | operation是否已恢复、事件时间是否有对应版本、样例限制是否开启 |
| 一天后突然缺要素 | 当前24小时配置快照TTL尚未改造 |
| 空信源直接失败 | core.py旧observation_counts提前返回分支尚未替换 |
| score正确但level不符 | 映射边界、旧标签额外升级规则、线上映射版本 |

## 附录 A：普通 LoRA 训练参考

保存为 `train_qwen_reference.py`。输入JSONL的input是已整理的模型输入，target.risk_score是有效标签；训练前已按轨迹分区。代码不自动处理原始Base64，也不自动转换现有数据集。

```python
import argparse
import json
import math
from pathlib import Path

import torch
from peft import LoraConfig, TaskType, get_peft_model
from transformers import AutoModelForCausalLM, AutoTokenizer, Trainer, TrainingArguments, set_seed

SYSTEM = ('根据融合数据fusion和当前有效要素operation预测分数。'
          '只输出JSON对象，恰含risk_score，取值0至100。'
          '缺失字段保持未知；信源明细为空时仍使用有效外层融合字段。')

def messages(value):
    return [{'role': 'system', 'content': SYSTEM},
            {'role': 'user', 'content': json.dumps(value, ensure_ascii=False, sort_keys=True)}]

def prepare(path, tokenizer, max_length):
    rows = []
    for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        value = row['input']
        if not all(isinstance(value.get(k), dict) and value[k] for k in ('fusion', 'operation')):
            raise ValueError('fusion and operation must be populated objects')
        score = row['target']['risk_score']
        if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 100:
            raise ValueError('invalid target score')
        prompt = messages(value)
        prefix = tokenizer.apply_chat_template(prompt, tokenize=True, add_generation_prompt=True)
        full = tokenizer.apply_chat_template(
            prompt + [{'role': 'assistant', 'content': json.dumps({'risk_score': score})}],
            tokenize=True, add_generation_prompt=False)
        if full[:len(prefix)] != prefix or len(full) <= len(prefix):
            raise ValueError('chat-template answer boundary mismatch')
        if len(full) > max_length or len(prefix) + 64 > max_length:
            raise ValueError('sample exceeds token budget; revise projection, do not truncate silently')
        rows.append({'input_ids': full, 'attention_mask': [1] * len(full),
                     'labels': [-100] * len(prefix) + full[len(prefix):]})
    if not rows:
        raise ValueError('no usable examples')
    return rows

def main():
    p = argparse.ArgumentParser()
    for key in ('base', 'train', 'validation', 'out'):
        p.add_argument('--' + key, required=True)
    p.add_argument('--device', choices=['cpu', 'cuda'], default='cpu')
    p.add_argument('--max-length', type=int, default=2048)
    p.add_argument('--epochs', type=float, default=3)
    p.add_argument('--max-steps', type=int, default=-1)
    args = p.parse_args()
    output = Path(args.out)
    if output.exists() and any(output.iterdir()):
        raise ValueError('use a new empty run directory')
    output.mkdir(parents=True, exist_ok=True)
    if args.device == 'cuda' and not torch.cuda.is_available():
        raise RuntimeError('CUDA requested but unavailable')
    set_seed(42)
    tokenizer = AutoTokenizer.from_pretrained(args.base, local_files_only=True)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = 'right'
    train = prepare(args.train, tokenizer, args.max_length)
    validation = prepare(args.validation, tokenizer, args.max_length)
    use_bf16 = args.device == 'cuda' and torch.cuda.is_bf16_supported()
    dtype = torch.bfloat16 if use_bf16 else (torch.float16 if args.device == 'cuda' else torch.float32)
    base = AutoModelForCausalLM.from_pretrained(args.base, torch_dtype=dtype, local_files_only=True)
    model = get_peft_model(base, LoraConfig(task_type=TaskType.CAUSAL_LM,
        r=8, lora_alpha=16, lora_dropout=0.05, target_modules=['q_proj', 'v_proj']))
    model.config.use_cache = False
    model.print_trainable_parameters()
    before = {n: t.detach().cpu().clone() for n, t in model.named_parameters() if t.requires_grad}
    if not before:
        raise ValueError('no trainable parameters')

    def collate(examples):
        length = max(len(x['input_ids']) for x in examples)
        pads = {'input_ids': tokenizer.pad_token_id, 'attention_mask': 0, 'labels': -100}
        return {key: torch.tensor([x[key] + [pad] * (length - len(x[key])) for x in examples])
                for key, pad in pads.items()}

    settings = TrainingArguments(output_dir=str(output / 'checkpoints'),
        use_cpu=args.device == 'cpu', bf16=use_bf16,
        fp16=args.device == 'cuda' and not use_bf16,
        per_device_train_batch_size=1, per_device_eval_batch_size=1,
        gradient_accumulation_steps=4, learning_rate=1e-4,
        num_train_epochs=args.epochs, max_steps=args.max_steps,
        eval_strategy='epoch', save_strategy='epoch', save_total_limit=2,
        logging_steps=1, report_to='none', seed=42, dataloader_num_workers=0,
        label_names=['labels'],
        gradient_checkpointing=True,
        gradient_checkpointing_kwargs={'use_reentrant': False})
    trainer = Trainer(model=model, args=settings, train_dataset=train,
                      eval_dataset=validation, data_collator=collate)
    result = trainer.train()
    changed = any(not torch.equal(before[n], t.detach().cpu())
                  for n, t in model.named_parameters() if n in before)
    if not changed:
        raise RuntimeError('no adapter parameter changed')
    if not math.isfinite(result.training_loss):
        raise RuntimeError('non-finite training loss')
    adapter = output / 'adapter'
    model.save_pretrained(adapter)
    tokenizer.save_pretrained(adapter)
    (output / 'prompt.txt').write_text(SYSTEM, encoding='utf-8')
    (output / 'train-config.json').write_text(json.dumps(vars(args), indent=2), encoding='utf-8')
    (output / 'train-metrics.json').write_text(json.dumps(
        {'parameters_changed': changed, 'global_step': result.global_step,
         'metrics': result.metrics, 'history': trainer.state.log_history}, indent=2), encoding='utf-8')

if __name__ == '__main__':
    main()
```

参考实现使用 Transformers Trainer 与 PEFT 的普通LoRA接口。具体依赖组合需在独立环境先验证并锁定。[Trainer官方文档](https://huggingface.co/docs/transformers/main_classes/trainer)。

## 附录 B：新进程 CPU 重载推理参考

保存为 `infer_qwen_reference.py`，参数依次为基座目录、run目录、含input字段的单条JSON样本路径。该示例输出模型分数，等级由已确认映射的服务层补齐。

```python
import json
import math
import sys
from pathlib import Path
import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

base_dir, run_dir, sample_path = sys.argv[1:]
run = Path(run_dir)
tokenizer = AutoTokenizer.from_pretrained(run / 'adapter', local_files_only=True)
base = AutoModelForCausalLM.from_pretrained(base_dir, torch_dtype=torch.float32, local_files_only=True)
model = PeftModel.from_pretrained(base, str(run / 'adapter'), local_files_only=True).eval()
value = json.loads(Path(sample_path).read_text(encoding='utf-8-sig'))['input']
messages = [
    {'role': 'system', 'content': (run / 'prompt.txt').read_text(encoding='utf-8')},
    {'role': 'user', 'content': json.dumps(value, ensure_ascii=False, sort_keys=True)}]
text = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
inputs = tokenizer(text, return_tensors='pt', add_special_tokens=False)
config = json.loads((run / 'train-config.json').read_text(encoding='utf-8'))
if inputs['input_ids'].shape[1] + 64 > config['max_length']:
    raise ValueError('inference token budget exceeded')
with torch.inference_mode():
    output = model.generate(**inputs, do_sample=False, max_new_tokens=64,
                            pad_token_id=tokenizer.pad_token_id)
new_tokens = output[0, inputs['input_ids'].shape[1]:]
reply = json.loads(tokenizer.decode(new_tokens, skip_special_tokens=True).strip())
if not isinstance(reply, dict) or set(reply) != {'risk_score'}:
    raise ValueError('invalid output fields')
score = reply['risk_score']
if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 100:
    raise ValueError('invalid output score')
print(json.dumps(reply, ensure_ascii=False))
```

## 12. 实施前待确认项

不阻碍保存本指南、检查环境和准备数据，但决定完整服务行为：

1. 五级分数区间及等号边界；历史“同分不同级”的例外如何迁移。
2. 当前机器CPU小样本验证，还是提供兼容GPU训练环境；本机RAM尚未确认。
3. 同一时间只有一套有效要素的假设，以及要素更新是否保证有序。若有多个plan并存，需显式选择关联，不能靠站点字段猜测。
4. 要素跨重启的恢复来源，以及初始化等待上限、允许迟到窗口。

## 本地资料与核查入口

- [运行组装](../threat_agent/runtime.py)
- [Kafka消费者与发布器](../threat_agent/kafka_app.py)
- [输入持久化与等待恢复](../threat_agent/pipeline.py)
- [评估与要素增量合并](../threat_agent/core.py)
- [快照存储与清理](../threat_agent/storage.py)
- [模型提示和后端](../threat_agent/model.py)
- [现有训练器](../threat_agent/evaluation_training.py)
- [现有试验集说明](../datasets/expert_annotations_v1/README.md)
- [标准草案](scoring_standards/ig2-v1.0.2.source-registration.json)

以上链接供Markdown阅读器在仓库目录内解析；对外复制文档时应同时携带对应文件或改为目标仓库链接。
