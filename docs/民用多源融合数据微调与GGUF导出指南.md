# 民用多源融合数据微调与 GGUF 导出指南

本文以楼宇设备事实归并为例。模型读取同一房间的环境传感器、风机日志和维修工单，直接生成一份固定字段的 JSON。完整流程是制作监督样本、加载可训练底座、训练 LoRA、合并权重，然后导出 GGUF 供 llama.cpp 加载。

## 1. 已完成的本机实验

| 阶段 | 实测结果 |
| --- | --- |
| 输入 | 6 条合成训练样本和 1 条留出样本 |
| 底座 | 随机初始化的 Qwen2，约 39M 参数，使用 Qwen2.5 的 tokenizer |
| 微调 | CPU LoRA，`r=4`，`lora_alpha=8`，学习率 `2e-4`，更新 5 步。LoRA B 矩阵有 1,536 个元素由零变为非零 |
| 导出 | 合并为 Safetensors，转换为 F16 GGUF，再量化为 `Q4_K_M`，最终文件约 36.4 MiB |
| 推理 | llama.cpp 成功加载，生成 80 个 token，输出为换行，留出样本没有得到有效 JSON |

官方 Qwen2.5-0.5B-Instruct 权重下载多次中断。上述实测验证了训练参数更新、权重合并、格式转换和加载，正式底座的任务效果还有待实验。

本机记录位于 `.artifacts/gguf-civil-smoke`。[训练样本](../.artifacts/gguf-civil-smoke/train.jsonl) · [训练记录](../.artifacts/gguf-civil-smoke/probe/training-result.json) · [推理记录](../.artifacts/gguf-civil-smoke/probe/inference-result.json) · [量化模型](../.artifacts/gguf-civil-smoke/probe/civil-q4_k_m.gguf)

## 2. 怎样构建训练样本

### 2.1 先定义一条样本的输入和答案

一条样本对应**一个房间在一个观测窗口内**的数据。输入应能由推理时可获得的记录原样构造。先用房间 ID 和观测窗口对齐各信源，再把已对齐的记录放进 `sources`。如果上游已经提供融合 JSON，可以用其中的观测部分直接构造输入。将人工答案、事后结论和推理时不可用的字段从输入里移出。

| 输出字段 | 类型 | 标注口径 |
| --- | --- | --- |
| `room` | 字符串 | 复制输入的房间 ID |
| `temperature_c` | 数值或 `null` | 有适用的温度记录时保留摄氏数值，缺失时填 `null` |
| `fan` | `"on"`、`"off"` 或 `null` | 取观测窗口内可归属的风机日志，缺失或无法判断时填 `null` |
| `ticket` | `"open"`、`"closed"` 或 `null` | 取该房间对应工单的状态，缺失或无法判断时填 `null` |

对同一字段的冲突先确定标注口径。例如工单状态有两条记录时，可以采用截至观测窗口结束时最后一条已生效的记录。如果时间或来源不足以消解冲突，示范答案填 `null`。记录缺失与实际状态要用不同值表示。例如没有风机日志填 `null`，日志明确记录停机才填 `"off"`。

### 2.2 写成 `messages` JSONL

用 UTF-8 保存，每个物理行是一条完整 JSON。`user.content` 是任务指令加输入 JSON，`assistant.content` 是标准答案 JSON 序列化后的**字符串**。样本使用同一个输出字段清单。下面两行可以保存为 `train.jsonl` 的格式样例。

```jsonl
{"messages":[{"role":"user","content":"归并房间观测，输出 room、temperature_c、fan、ticket 四个 JSON 字段，字段缺失时填 null。\n{\"room\":\"A1\",\"sources\":{\"sensor\":{\"temperature_c\":20},\"fan_log\":{\"fan\":\"on\"},\"work_order\":{\"ticket\":\"open\"}}}"},{"role":"assistant","content":"{\"room\":\"A1\",\"temperature_c\":20,\"fan\":\"on\",\"ticket\":\"open\"}"}]}
{"messages":[{"role":"user","content":"归并房间观测，输出 room、temperature_c、fan、ticket 四个 JSON 字段，字段缺失时填 null。\n{\"room\":\"A2\",\"sources\":{\"work_order\":{\"ticket\":\"closed\"},\"sensor\":{\"temperature_c\":21}}}"},{"role":"assistant","content":"{\"room\":\"A2\",\"temperature_c\":21,\"fan\":null,\"ticket\":\"closed\"}"}]}
```

批量生成时用两次 `json.dumps`，一次序列化输入或答案，一次序列化外层消息。这样原始字符串中的换行、引号和中文会正确保存。

```python
import json

INSTRUCTION = '归并房间观测，输出 room、temperature_c、fan、ticket 四个 JSON 字段，字段缺失时填 null。'

def write_sample(file, observation, answer):
    row = {'messages': [
        {'role': 'user', 'content': INSTRUCTION + '\n' + json.dumps(observation, ensure_ascii=False, allow_nan=False)},
        {'role': 'assistant', 'content': json.dumps(answer, ensure_ascii=False, allow_nan=False)},
    ]}
    file.write(json.dumps(row, ensure_ascii=False) + '\n')
```

在制作正式数据时，`answer` 应来自有明确口径的可追溯标注。用于标注和切分的来源记录 ID、房间分组、窗口时间和数据版本可以保存到旁路清单，方便重做样本。模型实际看见的内容由 `messages` 决定。

### 2.3 切分数据并选取覆盖案例

1. **先切分原始记录，再展开样本。** 需要泛化到新房间时按房间分组。需要泛化到同一房间的未来观测时按时间切分，并让重叠窗口及同一工单的相邻记录留在同一侧。
2. 把样本落为 `train.jsonl`、`val.jsonl` 和 `test.jsonl`。训练集用于更新参数，验证集用于选配置，测试集用于最后的对比。先检查三个集合的分组没有交叉。
3. 有意识地收录全信源、缺失一个或多个信源、字段顺序变化、明确关闭与未知并存等情况。含冲突的输入要有按口径生成的示范答案。不同房间重复同一个值有助于检验模型是否直接从当前输入取值。
4. 用底座的 tokenizer 统计应用聊天模板后的 token 长度。训练和推理应按同一方式抽取窗口与字段。发现超长样本时记录数量，优先缩短输入窗口或移除无关字段。训练脚本会对剩余超长样本报错，以保留完整的答案和结束标记。

## 3. 底座、硬件和依赖

- **LoRA** 从可训练的浮点 Safetensors 权重加载，冻结底座，仅更新 adapter。首次正式实验建议用官方 [Qwen2.5-0.5B-Instruct](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct)。保存下载修订号和 tokenizer。
- **QLoRA** 加载同一类 Hugging Face 权重，再由 bitsandbytes 在训练环境转换成 NF4。GGUF 的 `Q4_K_M` 在训练完成、合并后生成。本机 GTX 950M 的 CUDA 算力为 5.0，低于 bitsandbytes 的 CUDA NF4 要求。若用本机，选择 CPU LoRA。本机实测 BF16 矩阵运算慢，下面的 CPU 示例使用 FP32。0.5B 权重用 FP32 加载时，仅权重约需 2 GB，可用内存建议预留约 4 GiB 后再启动。[PEFT 量化指南](https://huggingface.co/docs/peft/v0.13.0/en/developer_guides/quantization) · [bitsandbytes 硬件支持](https://huggingface.co/docs/bitsandbytes/main/en/installation)
- 现有 1.5B GGUF 可用作推理文件格式参考。本文从官方 Safetensors 开始训练。挂载和合并 adapter 时，使用与训练时相同的底座目录和修订。

在独立实验目录运行以下 PowerShell 示例。示例中的 `py -3.11` 需要已安装 Python 3.11 和 Python Launcher，也可以用已准备好的 Python 3.11 解释器路径创建虚拟环境。

```powershell
py -3.11 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install 'torch==2.4.1' --index-url https://download.pytorch.org/whl/cpu
& $python -m pip install 'transformers==4.46.3' 'peft==0.13.2' 'accelerate==1.0.1' 'huggingface_hub==0.36.2'
& .\.venv\Scripts\hf.exe download Qwen/Qwen2.5-0.5B-Instruct `
  --revision eaa56b503cc0a8a4d15de1dd8bd2a7e95a716be2 --local-dir .\base
```

在受支持的 GPU 主机跑 QLoRA 时，新建 GPU 环境，安装与 CUDA 驱动兼容的 PyTorch 和 bitsandbytes，再安装其余训练依赖。使用本节的固定底座目录，启动时选择 `--mode qlora`。本机实验仅执行过 CPU LoRA。[PyTorch 安装说明](https://pytorch.org/get-started/locally/)

如果模型从镜像或别的机器下载，完整复制权重、配置和 tokenizer 文件。对于上述固定修订，可用 `Get-FileHash -Algorithm SHA256 .\base\model.safetensors` 对照官方公布的值 `fdf756fa7fcbe7404d5c60e26bff1a0c8b8aa1f72ced49e7dd0210fe288fb7fe`。[官方权重文件和哈希](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct/blob/eaa56b503cc0a8a4d15de1dd8bd2a7e95a716be2/model.safetensors)

## 4. 训练和保存 adapter

下面的完整训练示例读取你指定的数据文件。它采用底座的聊天模板，掩掉提问和 padding 的标签，只对 `assistant` 答案与随后的结束标记计算损失。训练时记录验证损失，并保存可续跑的 checkpoint 和最终 adapter。当前示例每条样本有一条 `user` 和一条 `assistant` 消息。[Transformers 聊天模板](https://huggingface.co/docs/transformers/v4.46.3/en/chat_templating)

将代码保存为 `train_civil.py`。

```python
import argparse
import json
from pathlib import Path

import torch
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
from torch.nn.utils.rnn import pad_sequence
from transformers import (
    AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, Trainer, TrainingArguments,
)

parser = argparse.ArgumentParser()
parser.add_argument('--base', default='./base')
parser.add_argument('--train', default='./train.jsonl')
parser.add_argument('--val', default='./val.jsonl')
parser.add_argument('--out', required=True)
parser.add_argument('--mode', choices=['lora', 'qlora'], default='lora')
parser.add_argument('--max-length', type=int, default=384)
parser.add_argument('--epochs', type=float, default=1)
parser.add_argument('--max-steps', type=int, default=-1)
parser.add_argument('--resume-from-checkpoint')
args = parser.parse_args()

output = Path(args.out)
tokenizer = AutoTokenizer.from_pretrained(args.base, local_files_only=True)
if tokenizer.pad_token_id is None:
    tokenizer.pad_token = tokenizer.eos_token


def read_examples(filename):
    examples = []
    for line_number, line in enumerate(Path(filename).read_text('utf-8-sig').splitlines(), 1):
        if not line.strip():
            continue
        messages = json.loads(line)['messages']
        if [message['role'] for message in messages] != ['user', 'assistant']:
            raise ValueError(f'{filename}:{line_number} requires user and assistant messages')
        prompt = tokenizer.apply_chat_template(messages[:-1], add_generation_prompt=True)
        full = tokenizer.apply_chat_template(messages, add_generation_prompt=False)
        if full[:len(prompt)] != prompt or not len(prompt) < len(full) <= args.max_length:
            raise ValueError(f'{filename}:{line_number} has a bad answer boundary or exceeds max length')
        examples.append({
            'input_ids': torch.tensor(full, dtype=torch.long),
            'labels': torch.tensor([-100] * len(prompt) + full[len(prompt):], dtype=torch.long),
        })
    if not examples:
        raise ValueError(f'{filename} contains no samples')
    return examples


def collate(examples):
    inputs = [example['input_ids'] for example in examples]
    return {
        'input_ids': pad_sequence(inputs, batch_first=True, padding_value=tokenizer.pad_token_id),
        'attention_mask': pad_sequence([torch.ones_like(item) for item in inputs], batch_first=True),
        'labels': pad_sequence([example['labels'] for example in examples], batch_first=True, padding_value=-100),
    }


train_rows = read_examples(args.train)
val_rows = read_examples(args.val)
qlora = args.mode == 'qlora'
load_options = {'torch_dtype': torch.float32}
if qlora:
    if not torch.cuda.is_available() or torch.cuda.get_device_capability() < (6, 0):
        raise RuntimeError('CUDA QLoRA requires a supported NVIDIA GPU and CUDA PyTorch')
    load_options = {
        'device_map': {'': 0},
        'quantization_config': BitsAndBytesConfig(
            load_in_4bit=True, bnb_4bit_quant_type='nf4',
            bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.float16,
        ),
    }

torch.manual_seed(42)
model = AutoModelForCausalLM.from_pretrained(
    args.base, local_files_only=True, low_cpu_mem_usage=True, use_safetensors=True, **load_options
)
if qlora:
    model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=False)
model.config.use_cache = False
model = get_peft_model(model, LoraConfig(
    task_type='CAUSAL_LM', r=4, lora_alpha=8, lora_dropout=0.05,
    target_modules='all-linear' if qlora else ['q_proj', 'v_proj'],
))
model.print_trainable_parameters()

settings = TrainingArguments(
    output_dir=str(output / 'checkpoints'), use_cpu=not qlora,
    per_device_train_batch_size=1, per_device_eval_batch_size=1,
    gradient_accumulation_steps=4, learning_rate=2e-4,
    num_train_epochs=args.epochs, max_steps=args.max_steps,
    eval_strategy='epoch', save_strategy='epoch', save_total_limit=2,
    logging_steps=1, report_to='none', label_names=['labels'], seed=42,
)
trainer = Trainer(
    model=model, args=settings, train_dataset=train_rows, eval_dataset=val_rows,
    data_collator=collate, processing_class=tokenizer,
)
trainer.train(resume_from_checkpoint=args.resume_from_checkpoint)
trainer.save_model(str(output / 'adapter'))
trainer.save_state()
```

先在从训练集挑出的小子集上跑几步，确认内存、样本长度和损失。正式运行时去掉 `--max-steps`，按指定 epoch 训练。留出测试集不传给这个脚本。

```powershell
& $python .\train_civil.py --base .\base --train .\train.jsonl --val .\val.jsonl `
  --out .\runs\cpu-check --mode lora --max-steps 5

& $python .\train_civil.py --base .\base --train .\train.jsonl --val .\val.jsonl `
  --out .\runs\civil-v1 --mode lora --epochs 1
```

每个训练 batch 只有 1 条样本，累计最多 4 个 batch 再更新一次参数。`384` 是起始上下文预算，先用实际长度分布与内存检查调整它。`r=4`、`alpha=8`、`2e-4` 和 1 个 epoch 是首轮配置。后续根据验证集结果调整，并使用新的输出目录保留各轮对照。中断后可将已有的 `checkpoint-*` 目录传给 `--resume-from-checkpoint`，保持底座、样本切分和训练配置一致。

## 5. 合并权重并导出 GGUF

训练目录下的 `adapter` 保存 LoRA 权重和配置。要生成单个可加载的 GGUF，在独立进程重新加载原始浮点底座并合并 adapter。LoRA 和 QLoRA 共用此步骤。

保存以下代码为 `merge_civil.py`。

```python
import sys

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

base_path, adapter_path, merged_path = sys.argv[1:]
base = AutoModelForCausalLM.from_pretrained(
    base_path, local_files_only=True, use_safetensors=True,
    torch_dtype=torch.float32, low_cpu_mem_usage=True,
)
model = PeftModel.from_pretrained(base, adapter_path)
model.merge_and_unload(safe_merge=True).save_pretrained(merged_path, safe_serialization=True)
AutoTokenizer.from_pretrained(base_path, local_files_only=True).save_pretrained(merged_path)
```

```powershell
$run = '.\runs\civil-v1'
& $python .\merge_civil.py .\base "$run\adapter" "$run\merged"
```

准备 llama.cpp 的源码目录和同版本的 `llama-quantize`。下例假定 `.\llama.cpp` 是源码目录，`llama-quantize.exe` 可从 `PATH` 调用，并且该版本提供所列的转换依赖清单。若清单路径随版本变化，按该版本的转换说明安装。[llama.cpp 导出与量化说明](https://github.com/ggml-org/llama.cpp/blob/master/tools/quantize/README.md)

```powershell
py -3.11 -m venv .venv-convert
$convertPython = '.\.venv-convert\Scripts\python.exe'
& $convertPython -m pip install -r .\llama.cpp\requirements\requirements-convert_hf_to_gguf.txt
& $convertPython .\llama.cpp\convert_hf_to_gguf.py "$run\merged" `
  --outfile "$run\civil-f16.gguf" --outtype f16
llama-quantize.exe "$run\civil-f16.gguf" "$run\civil-q4_k_m.gguf" Q4_K_M
```

| 文件或目录 | 用途 |
| --- | --- |
| `base/` | 原始 Safetensors、配置和 tokenizer，用于训练及复现合并 |
| `checkpoints/` | 训练状态及 checkpoint，用于训练中断后恢复 |
| `adapter/` | 最终 LoRA 权重，供继续实验或与原始底座合并 |
| `merged/` | 合并后的 Hugging Face 模型目录，用于导出或浮点推理 |
| `civil-f16.gguf` | 高精度 GGUF，用于量化前对照或生成其他量化版本 |
| `civil-q4_k_m.gguf` | 最终量化 GGUF，由 llama.cpp 加载 |

## 6. 如何判断微调是否提升了模型

用留出测试集直接调用底座、合并版和量化版，保持输入与聊天模板一致，使用相同生成预算和确定性解码。把 `assistant` 标准答案留在模型输入之外。模型生成后再统计以下离线指标。

- **JSON 可解析率**。输出能否直接解析成一个 JSON 对象。
- **字段准确率**。比较 `room`、`temperature_c`、`fan` 和 `ticket` 的值与类型，并观察缺失字段是否正确输出 `null`。
- **整条完全匹配率**。忽略键顺序和空白，比较完整字段集合和值。
- **分组结果**。分别看全信源、缺失信源和不同输入顺序的样本，定位变化来自哪里。

底座与合并版的差值反映本轮训练在留出数据上的变化。合并版与量化版的差值可以用来排查量化和推理环境带来的变化。记录数据版本、底座修订、训练参数、量化类型和运行时版本，使比较可以复现。正式评估要覆盖多条独立留出样本。

## 7. 复跑本机已验证的小实验

本节从项目根目录运行，复用现有 `.artifacts/gguf-civil-smoke`、已下载的 tokenizer 和本机两个 Python 环境。新建 `probe-rerun` 保留原始结果。[原训练和合并脚本](../.artifacts/gguf-civil-smoke/smoke.py) · [原量化和推理脚本](../.artifacts/gguf-civil-smoke/gguf_smoke.py)

```powershell
$root = (Resolve-Path .\.artifacts\gguf-civil-smoke).Path
$run = Join-Path $root 'probe-rerun'
$hfPython = 'F:\Anaconda3\envs\counteruav-offline\python.exe'
$nativePython = 'F:\Anaconda3\python.exe'
$pathBefore = $env:Path
$pythonPathBefore = $env:PYTHONPATH
try {
    $env:Path = 'F:\Anaconda3\envs\counteruav-offline\Library\bin;F:\Anaconda3\envs\counteruav-offline\DLLs;' + $pathBefore
    $env:PYTHONPATH = Join-Path $root 'deps'
    & $hfPython -B "$root\smoke.py" init-probe --run-dir $run
    if ($LASTEXITCODE -ne 0) { throw 'Probe initialization failed' }
    & $hfPython -B "$root\smoke.py" train --base "$run\base" --run-dir $run
    if ($LASTEXITCODE -ne 0) { throw 'Training failed' }
    & $hfPython -B "$root\smoke.py" merge --base "$run\base" --run-dir $run
    if ($LASTEXITCODE -ne 0) { throw 'Merge failed' }
    & $hfPython -B "$root\convert_hf_to_gguf.py" "$run\merged" --outtype f16 --outfile "$run\civil-f16.gguf"
    if ($LASTEXITCODE -ne 0) { throw 'Conversion failed' }
    $env:Path = 'F:\Anaconda3\Library\bin;F:\Anaconda3\DLLs;' + $pathBefore
    & $nativePython -B "$root\gguf_smoke.py" quantize --run-dir $run
    if ($LASTEXITCODE -ne 0) { throw 'Quantization failed' }
    & $nativePython -B "$root\gguf_smoke.py" infer --run-dir $run
    if ($LASTEXITCODE -ne 0) { throw 'Inference failed' }
} finally {
    $env:Path = $pathBefore
    $env:PYTHONPATH = $pythonPathBefore
}
```
