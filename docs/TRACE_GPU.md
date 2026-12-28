# Helios 四个生产 GPU 集群的作业轨迹

[数据准备与核对](../results/README.md) · [转换脚本](../tools/trace_gpu.py) · [测试](../tests/test_trace_gpu.py)

## 来源和许可

采用商汤 SenseTime 发布的 Helios Slurm 作业数据。Venus、Saturn、Earth、Uranus 是四个独立集群。作者公开的数据包括作业表和按天记录的集群及虚拟集群 GPU 配置。[原始仓库与字段说明](https://github.com/S-Lab-System-Group/HeliosData#schema-and-description) [固定版本](https://github.com/S-Lab-System-Group/HeliosData/tree/159f0caeec16600b9b6017862952a36aae01c43f)

请引用 Qinghao Hu、Peng Sun、Shengen Yan、Yonggang Wen 和 Tianwei Zhang，*Characterization and Prediction of Deep Learning Workloads in Large-Scale GPU Datacenters*，SC 2021。[会议原文页](https://sc21.supercomputing.org/proceedings/tech_paper/tech_paper_pages/pap594.html) [论文 DOI](https://doi.org/10.1145/3458817.3476223)

仓库的许可文件为 CC BY 4.0。随衍生数据保留作者、原始链接、许可和下述改动说明。[仓库许可](https://github.com/S-Lab-System-Group/HeliosData/blob/159f0caeec16600b9b6017862952a36aae01c43f/LICENSE.txt)

固定提交为 `159f0caeec16600b9b6017862952a36aae01c43f`。[源压缩包](https://raw.githubusercontent.com/S-Lab-System-Group/HeliosData/159f0caeec16600b9b6017862952a36aae01c43f/data.zip) 大小 36,437,672 字节，SHA-256 为 `3d22a5f6c0ae669e2fcbfe4200fa9c48664507bc397c677bad8f085222c032ac`。脚本仅读取包内各集群指定的两份 CSV。原始包、本地说明及许可文件、两份解压后 CSV 内容和两个衍生表的摘要写入各集群的 JSON。

## 实际覆盖

每个集群可在本地生成七列 CSV、对应 VC 表和统计 JSON。行数按作业计。无 GPU 一栏含所有 `gpu_num=0` 记录。未终结一栏只统计申请了 GPU 的作业。

| 集群数据 | 原始 | 无 GPU | 未终结 | 保留 | 用户 | 每日总 GPU 范围 |
|---|---:|---:|---:|---:|---:|---:|
| Venus | 246,708 | 121,405 | 0 | 125,303 | 276 | 968–1,264 |
| Saturn | 1,753,078 | 1,054,182 | 0 | 698,896 | 333 | 2,056–2,104 |
| Earth | 872,886 | 445,738 | 0 | 427,148 | 200 | 784–1,232 |
| Uranus | 490,309 | 161,192 | 54 | 329,063 | 308 | 2,072–2,256 |
| 总计 | 3,362,981 | 1,782,517 | 54 | **1,580,410** | 各自编码 | 独立集群 |

保留的终态有 `COMPLETED` 986,777、`CANCELLED` 348,873、`FAILED` 239,322、`NODE_FAIL` 3,589 和 `TIMEOUT` 1,849 条。所有保留记录都有正时长，`duration=end_time−start_time` 且 `queue=start_time−submit_time≥0`。已将四份导出与源包逐行交叉核对，包括两表 ID、秒值、申请 GPU、用户映射、VC 及状态计数。

* Uranus 原始表有 76 条 `SUSPENDED`、2 条 `RUNNING`，其中 53 和 1 条分别申请了 GPU。仓库说明对暂停次数的描述与当前行数有出入。即使记录有结束时间，仍无法确认终止和连续占用，故单列排除。其余无 GPU 记录已计入第一项，不重复扣除。
* Saturn 原始表中两条数据共用一个作业号，均为零 GPU。未发现重复 GPU 作业号。脚本遇到新的重复 GPU 作业号会停止，避免把重试相加或擅自保留最后一次。
* 每份 JSON 的 `raw_state`、`kept_state` 和 `excluded_by_state` 给出逐状态核算。`missing_by_field` 覆盖原始各列，`kept_gpu_num`、`kept_cpu_num`、`kept_node_num` 给出保留作业的资源频数。`diagnostics` 记录时间覆盖和重复 ID 等情况。

## 规范化规则

保留一个终态作业的一个观测区间。原始时间没有时区偏移，统一取源时钟 2020-03-01 00:00:00 为零点，使用整数秒，不假定 UTC。CSV 使用 UTF-8、无 BOM，按 `submit,id` 排序。四份表独立使用。多 GPU 轨迹不可直接导入单机交期演示页。

| 列 | 原始字段及变换 |
|---|---|
| `id` | 从 1 开始的本地原始数据行序号，不含表头，过滤后有空号 |
| `submit` | `submit_time` 减时间原点 |
| `start` | `start_time` 减时间原点，历史结果，只供核对 |
| `run` | `duration`，历史执行区间秒数。只在模拟执行及完工后的统计中使用 |
| `units` | `gpu_num`，原始要求的整 GPU 数。直接读取，无事后重建 |
| `request` | 无事先申请的执行时长字段，全列留空 |
| `group` | 按提交顺序将原匿名用户 `user` 重编码为集群内首见序号，缺失时空白 |

原始字段说明见[Helios 作业表](https://github.com/S-Lab-System-Group/HeliosData#cluster_logcsv)。另存同名 `.vc.tsv`，严格两列 `id` 和 `vc`，顺序逐行对应，保留公开的匿名 VC 标识供联接。不能按相同的用户序号跨集群合并。

## 动态容量与解释边界

每份 JSON 顶层 `capacity` 是 `null`。`daily_capacity` 含 181 天，每项的 `date` 为源日期，`start` 为当日零时秒数，`capacity` 为集群 `total`，`vc` 是该日各 VC 的原始数值字典，保留零值。各日 VC 数量之和等于总数。按天使用时取半开区间 `[start,start+86400)`，日内不变是回放假设。源表见 [Helios 配置说明](https://github.com/S-Lab-System-Group/HeliosData#cluster_gpu_numbercsv)。

配置只覆盖 2020-04-01 至 2020-09-28。保留的作业中有 590 条在覆盖前提交，532 条在覆盖前开工，363 条在覆盖后结束。三项可能重叠。边界外缺失的配置没有补值。若裁剪窗口，应保留窗口开始时仍未结束的历史占用，标记首尾截断。若把单个历史峰值当容量，应注明其校准窗口和情境假设。

`units × run` 合计 77,980,396,185 个申请 GPU 秒，仅描述按申请量乘以观测区间的工作量。源表未逐时记录实际分配和利用率，未提供逐次尝试、暂停恢复或弹性扩缩的完整时间线，不能据此还原每张卡。虚拟集群的每日配置也不能自行证明严格的即时上限。CPU、内存、分布式放置、借用资源与重试均可能影响排队。换序时保持时长、失败和取消时刻的相对间隔固定属于情境假设，历史记录本身无法识别换序后的因果收益。

## 复核和复建

请按[复现说明](../results/README.md)下载固定版本。默认仅使用本地数据，显式指定 --fetch 才会下载。可指定 --clusters Venus 先只重建一个集群。
