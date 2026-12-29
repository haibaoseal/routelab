# 复算与数据来源

[回到项目首页](../README.md) · [轨迹分析](../docs/TRACE_SHADOW.md) · [研究实验记录](../docs/EXPERIMENTS.md)

## 只核对汇总数据

运行 `python3 -B tools/verify_shadow_v4.py` 核对 [SHADOW-04 汇总](shadow_v4.json)和[新版交互页](../RouteLab-Shadow-v4.html)。需要重建时加 `--build`。详见[调度验证与合成示例](../docs/TRACE_SHADOW_V4.md)。

- `traces` 的开发期候选值依次为总等待秒数、回填超时百分比。选型只用开发期。验证期的两个基准按总秒数汇总后计算相对变化。
- `columns` 给出 `grid` 每行的字段顺序。可用 `dict(zip(data["columns"], row, strict=True))` 读取。共 10 个对照、120 个非抢占配置和 45 个抢占模拟配置。`all`、`stable`、`drift`、`excl` 分别表示验证期全体、配额稳定组、漂移组和剔除 Saturn 的样本。
- `matrix` 和 `parity` 记录历史实验的分组核验数量，`latency` 为本机微基准。只附聚合结果，不含集群账本、逐作业输出或编译产物。

### SHADOW-01 基础汇总

在仓库根目录执行 `python3 -B tools/verify_summary.py`。只需 Python 3.10+ 标准库。脚本核对 [JSON](summary.json)、[72 行场景表](stable.csv)与[离线页面](../RouteLab-Shadow.html)，按总秒数计算比例，并检查各场景提前、推迟和不变的件数。该命令不重建原始作业事件。

| 文件 | 能复核什么 |
|---|---|
| [summary.json](summary.json) | primary 为七条主回放，stable 为事后筛选的四集群子集，exchange 为固定占用的换序，walltime 为超算预测敏感性 |
| [stable.csv](stable.csv) | 四个 GPU 集群 × 三种排序 × 六档借用额度。各行均以本集群 fit 的零借用方案为损害基准 |
| [plan.json](plan.json) · [quality.json](quality.json) · [borrow-plan.json](borrow-plan.json) | 主比较、输入排除规则及追加借用情境的设计时间与假设 |
| [experiments.json](experiments.json) | 本地编译实验、装箱五臂统计、历史研究复核、单机调度测试。与真实轨迹分开计量 |

## 从作业事件复跑

在 Linux 或 WSL2 上使用 Python 3.12、GCC 和 Clang，支持 C++17。运行目录需有数 GB 可用空间。以下命令在仓库根目录执行。公开仓库不含逐作业文件。请遵守来源条款，只处理有权使用的日志。建议用新建的本地目录，避免覆盖已有转换结果。

### 先跑一个 GPU 集群

```bash
python3 -B tools/trace_gpu.py runs/venus/gpu --clusters Venus --fetch
python3 -B tools/replay_public.py runs/venus --case helios_venus
```

首条命令显式下载 [HeliosData 固定版本](https://github.com/S-Lab-System-Group/HeliosData/tree/159f0caeec16600b9b6017862952a36aae01c43f) 的数据包、说明和许可，按固定 SHA-256 校验。已按要求放置本地文件时可去掉 `--fetch`。原始数据来自 Hu、Sun、Yan、Wen 和 Zhang 的 [SC 2021 论文](https://doi.org/10.1145/3458817.3476223)，依 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 提供。我们筛选可回放作业、重排和局部匿名编号，再发布汇总统计。详见[字段及范围](../docs/TRACE_GPU.md)。

### 完整七条轨迹

先在 `runs/public/hpc/` 中准备下列来源文件。表中的说明页请保存页面源码，使用指定文件名。转换器核对已固定的压缩包，记录说明页摘要。原站若替换版本，请先核实差异。

| 来源 | 说明页本地文件名 | 另需保存的原文件 |
|---|---|---|
| [KTH](https://www.cs.huji.ac.il/labs/parallel/workload/l_kth_sp2/index.html) | `l_kth_sp2.html` | [KTH-SP2-1996-2.swf.gz](https://www.cs.huji.ac.il/labs/parallel/workload/l_kth_sp2/KTH-SP2-1996-2.swf.gz) · [KTH-SP2-1996-0.gz](https://www.cs.huji.ac.il/labs/parallel/workload/l_kth_sp2/KTH-SP2-1996-0.gz) |
| [SDSC](https://www.cs.huji.ac.il/labs/parallel/workload/l_sdsc_sp2/index.html) | `l_sdsc_sp2.html` | [SDSC-SP2-1998-4.swf.gz](https://www.cs.huji.ac.il/labs/parallel/workload/l_sdsc_sp2/SDSC-SP2-1998-4.swf.gz) · [format.txt](https://www.cs.huji.ac.il/labs/parallel/workload/l_sdsc_sp2/format.txt) 保存为 `sdsc-format.txt` |
| [HPC2N](https://www.cs.huji.ac.il/labs/parallel/workload/l_hpc2n/index.html) | `l_hpc2n.html` | [HPC2N-2002-2.swf.gz](https://www.cs.huji.ac.il/labs/parallel/workload/l_hpc2n/HPC2N-2002-2.swf.gz) · [HPC2N-2002-0.gz](https://www.cs.huji.ac.il/labs/parallel/workload/l_hpc2n/HPC2N-2002-0.gz) |

感谢 Lars Malinowsky、Victor Hazlewood、Ake Sandgren 与 Michael Jack。参考 [Parallel Workloads Archive](https://doi.org/10.1016/j.jpdc.2014.06.013)、[清洗规则](../docs/TRACE_HPC.md)和 [SDSC JOBLOG 使用声明](sdsc.NOTICE.txt)。使用 SDSC 数据请保留原版权声明与引用。

```bash
python3 -B tools/trace_hpc.py --folder runs/public/hpc
python3 -B tools/trace_gpu.py runs/public/gpu --fetch
python3 -B tools/replay_public.py runs/public --workers 3
```

最后一条命令依次执行数据切分、预测、双编译器事件模拟、独立区间核验、配额下界、固定占用换序和附加分析。新建 `runs/public/results/`，拒绝复用同名结果目录。内存有限可指定 `--workers 1`。仅测试 KTH 时使用 `python3 -B tools/trace_hpc.py kth --folder runs/kth/hpc` 和 `python3 -B tools/replay_public.py runs/kth --case kth`。

单轨迹模式核对主比较各策略的作业数、总等待、P95、P99 和窗末未启动数。完整模式额外比较所有汇总 JSON 字段。首轮发布验证使用已存档的上游压缩包，未重新从网站下载。

## 计量边界

原始时长决定释放事件。策略只能使用已到达作业和可见状态。每项等待截止于评估窗末端，未开工数单列。所有数字以作业秒统计，再除以 3,600 得作业小时。资源总量、各队列配额、排序和借用条件分别记录。事后筛选的 44 个队列不能代表全体队列，更不能推导实际机房支出。
