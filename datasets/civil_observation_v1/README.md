# 民用观测数据质量试验集 v1

用于离线验证报文和历史记录：按站点与目标 ID 隔离观测，识别时间断档、重复、乱序、迟到、同一时刻的运动字段冲突，并记录当前帧哪几个信源数组为空。结果不连接现有服务、消息队列或执行流程。

| 文件 | 事件组数 | 用途 |
|---|---:|---|
| `simulation_train.jsonl` | 6 | 仿真开发侧，24帧 |
| `simulation_evaluation.jsonl` | 4 | 仿真留出侧，18帧 |
| `blind_simulation_inputs.jsonl` | 10 | 同一批仿真输入的无标签副本，供独立标注 |
| `uzh_reference_train.jsonl` | 3 | 按飞行归档分组的公开实测参考，开发侧 |
| `uzh_reference_evaluation.jsonl` | 2 | 其余完整飞行归档，留出侧 |
| `telemetry_reference.jsonl` | 2个源目录 | Zenodo 独立外部参考，785帧，不纳入6:4；源记录页未确认它们是两个独立飞行事件 |

仿真用例使用无地理意义的标识和相对时间。四位信源标记按雷达、光电、无线电信号、`sourceRadioPhotoTargetEntitys` 排列；16种组合均有用例。报文缺键是接口错误，空数组仅表示本帧没有该结构的记录。仿真 RF 字段为占位值；不能据此断定链路类型或物理行为。重复指同一身份、同一时间且参与时序比较的运动字段一致；该口径不判断整包每个字段相等。对同一组内先到达的报文，离线入口只从事件时间位于当前时间向前10秒且不超过20条的记录构造历史；默认最大相邻间隔5秒，允许迟到2秒。事件切分只用于此试验版本，不说明测试样本代表现实分布。

16种信源组合是两侧的合计；不同组合和少数异常没有在两侧重复采样。两侧用于分开的开发与留出回归验证，不能用于比较模型在各类信源组合上的准确率。见[三方盲标记录](annotation_review.md)。

输入契约的参考是 Java `FusionWireContractValidator.java` 的可空文本规则。离线入口接受存在的 `aircraft_type` 为字符串或 `null`，保留该值，也兼容旧报文省略它；离线入口额外要求显式事件时间。Java 严格外部报文要求此键出现；本兼容层不宣称完整实现 Java 外部报文契约，也没有修改线上 Python 评估入口。

## 实测来源与字段

- [University of Zurich FPV Drone Racing Dataset](https://fpv.ifi.uzh.ch/datasets/)，Delmerico 等，ICRA 2019，[CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/)。本目录的两个 `uzh_reference_*.jsonl` 是保留相同许可的非商业实测摘编，共412帧（开发侧296帧，留出侧116帧）。文件中记录原 ZIP 的 SHA-256、归档成员和原始行号。源数据为 Leica 棱镜局部坐标（米）；保留有效状态的非零测量，每个序列首次有效测量作为相对时间零点，之后按至少间隔1秒保留下一条，可能包含起飞前后静止记录。局部 Z 没有映射到融合报文高度；未把 Leica 观测改写成系统雷达、光电或无线电来源。
- [Díez Tomillo、Sáez Pérez、Salva-Garcia：UAV Telemetry Dataset with Waypoint Navigation](https://doi.org/10.5281/zenodo.15912415)，2025，**CC BY 4.0**。校验原归档 MD5，保留 SHA-256 和成员名。经纬度来自原遥测，事件时间来自成员文件名，不是经验证的传感器时钟。公开记录未标定机型和高度基准。原始云台俯仰、偏航与机身航向仅保留为来源记录，未映射成站点观测方位角和俯仰角。距离、飞行速度和图传、遥控状态没有从缺失字段推断。

公开实测增加了室内、室外和多旋翼飞行记录，但没有经过验证的固定翼、多站并发实测或四路融合实测。仿真覆盖这些接口组合中的信源缺失和并发轨迹隔离；它不构成真实覆盖或概率校准。公开遥测的四路空数组是格式兼容占位，本身不代表当时四台传感器都没有观测。

## 复现

按 `UZH_FLIGHTS` 中的序列名从 [UZH 官方下载页](https://fpv.ifi.uzh.ch/datasets/) 获取 Leica 原始 ZIP，另从 [Zenodo 原始文件](https://zenodo.org/records/15912415/files/telemetry_UAV_plan.zip?download=1) 获取遥测 ZIP。在项目目录运行：

```powershell
python -B -m datasets.build_civil_corpus --out datasets/civil_observation_v1 --uzh-archive-dir path/to/uzh-zips --zenodo-zip path/to/telemetry_UAV_plan.zip
python -B -m unittest discover -s tests -p 'test_civil_*.py' -v
```

两个实测输入参数可以省略，仅构建仿真数据。若希望输出目录只包含本次生成的文件，指定新目录。标签是按明示时序口径构造的回归期望，未用于微调 GGUF。
