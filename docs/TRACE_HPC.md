# 三份 HPC 生产日志的来源与回放输入

2026-12-28 · 公开档案研究 · [输入说明](../results/README.md) · [离线转换器](../tools/trace_hpc.py) · [测试](../tests/test_trace_hpc.py)

保留 **623,501** 条具有正占用时长、合法历史开工时刻及有效处理器分配的作业。原站提供的完整 SWF 转换版已包含档案方的修正。HPC2N 中 77 条时长由档案方估算，另列`hpc2n.estimated.tsv`，便于排除。SDSC 有 35 条保留记录缺少事前时长。三份日志均存在历史重叠占用高于标称容量的时段。

## 选取与署名

资料来自 [Parallel Workloads Archive](https://www.cs.huji.ac.il/labs/parallel/workload/) 的[生产日志目录](https://www.cs.huji.ac.il/labs/parallel/workload/logs.html)。采用完整转换版以保留活动突发、失败与取消后的实际占用。档案方推荐的 `cln` 版会剔除部分剧烈活动。结果仅代表这里指定的版本。档案使用与质量问题参见 Dror G. Feitelson、Dan Tsafrir、David Krakov 的 [Experience with using the Parallel Workloads Archive](https://doi.org/10.1016/j.jpdc.2014.06.013)，JPDC 74(10)，2014，2967–2982。容量取各文件头 `MaxProcs` 并与该文表 1 核对。

| 系统及原站说明 | 完整文件及覆盖时间，按 SWF 文件头 | 名义处理器数 | CSV、申请宽度与元数据 |
|---|---|---:|---|
| [KTH IBM SP2](https://www.cs.huji.ac.il/labs/parallel/workload/l_kth_sp2/index.html) | [KTH-SP2-1996-2.swf.gz](https://www.cs.huji.ac.il/labs/parallel/workload/l_kth_sp2/KTH-SP2-1996-2.swf.gz) · 1996-09 至 1997-08 | 100 | `kth.csv` · `kth.requested.tsv` · `kth.json` |
| [SDSC IBM SP2](https://www.cs.huji.ac.il/labs/parallel/workload/l_sdsc_sp2/index.html) | [SDSC-SP2-1998-4.swf.gz](https://www.cs.huji.ac.il/labs/parallel/workload/l_sdsc_sp2/SDSC-SP2-1998-4.swf.gz) · 1998-04 至 2000-04 | 128 | `sdsc.csv` · `sdsc.requested.tsv` · `sdsc.json` |
| [HPC2N Seth](https://www.cs.huji.ac.il/labs/parallel/workload/l_hpc2n/index.html) | [HPC2N-2002-2.swf.gz](https://www.cs.huji.ac.il/labs/parallel/workload/l_hpc2n/HPC2N-2002-2.swf.gz) · 2002-07 至 2006-01 | 240 | `hpc2n.csv` · `hpc2n.requested.tsv` · `hpc2n.json` |

感谢 Lars Malinowsky 提供 KTH 日志与说明，Victor Hazlewood 提供 SDSC 日志与说明，Ake Sandgren 提供 HPC2N 日志与说明，Michael Jack 协助 HPC2N 日志入档。PWA 首页说明面向研究者公开并要求注明来源及引用论文。KTH、HPC2N 的说明页未见单独授予任意再分发的许可。[PWA 首页](https://www.cs.huji.ac.il/labs/parallel/workload/)及[系统说明](https://www.cs.huji.ac.il/labs/parallel/workload/l_hpc2n/index.html)

SDSC 来自 NPACI JOBLOG，版权归加利福尼亚大学董事会所有。档案列明教育、研究和非营利用途以及保留版权声明、发表时注明来源的条件。使用或复制本地 SDSC 文件时，应一并保留从原 SWF 文件头提取的[完整声明](../results/sdsc.NOTICE.txt)，同文也保存在元数据中。[SDSC 数据使用协议](https://www.cs.huji.ac.il/labs/parallel/workload/l_sdsc_sp2/index.html)

## 回放字段与时间边界

CSV 为 UTF-8，无 BOM。列号从 1 开始，遵循 [SWF 2.2](https://www.cs.huji.ac.il/labs/parallel/workload/swf.html)。每份日志单独计时，不跨系统拼接时钟或用户。

| 列 | 来源与处理 |
|---|---|
| `id` | 当前文件扣除注释与空行后的本地行号，从 1 开始，先编号再过滤，允许缺号 |
| `submit` | SWF 2，距该日志起点的整数秒 |
| `start` | SWF 2 加 SWF 3 的历史等待秒数 |
| `run` | SWF 4，档案记录的历史运行秒数，包含下文明确的上游估算 |
| `units` | SWF 5，实际分配的处理器数，不代表处理器始终忙碌 |
| `request` | SWF 9，提交时申请时长或上限，整数秒，非正值空置 |
| `group` | SWF 12，按保留记录首次出现顺序在单份日志内重编用户号，缺失空置 |

每份 `*.requested.tsv` 的两列为 `id` 和 `requested`，后者取 SWF 8 的申请处理器数，与 CSV 逐行对齐。缺失时留空。**提交时可用的申请宽度取 TSV，时长取 CSV 的 request。** 历史开工、实际分配和事后运行时长不得用来给等待中的作业排序。用固定历史时长模拟不同的申请宽度也需要披露假设，历史记录无法给出换宽度后的真实耗时。

## 保留、剔除与异常

按提交时间负值、等待时间负值、运行时间负值、零运行时间、非正分配、单作业分配超过容量的顺序记首个剔除原因。元数据另存所有重叠标记。保留同秒提交顺序，缺申请时长不删除，不凭状态过滤，不将零时长改成一秒。数据宽度异常或保留记录提交顺序倒退会停止转换。

| 系统 | SWF 实际行数 | 剔除原因及条数 | 保留 | 保留状态及条数 |
|---|---:|---|---:|---|
| KTH | 28,489 | 零时长 8 | 28,481 | 完成 20,535，状态 0 共 7,946 |
| SDSC | 73,496 | 运行与分配均缺失 5,829，零时长 12 | 67,655 | 完成 56,490，取消码 5 共 11,165 |
| HPC2N | 527,371 | 等待缺失 1，零时长 5 | 527,365 | 完成 526,317，状态未知 1,048 |

| 系统 | 保留的申请宽度有效数 | 实际分配等于 / 大于 / 小于申请 | 申请时长缺失 | 运行超过申请时长 | 历史并发峰值 | 超容量秒数 |
|---|---:|---:|---:|---:|---:|---:|
| KTH | 28,481 | 28,262 / 219 / 0 | 0 | 475 | 104 | 20,546 |
| SDSC | 67,655 | 67,655 / 0 / 0 | 35 | 4,291 | 202 | 866,042 |
| HPC2N | 527,365 | 526,598 / 767 / 0 | 0 | 15,827 | 259 | 16,414 |

历史并发按半开区间 `[start, start + run)` 叠加 `units`，同一秒释放与领取先合并。峰值只用于诊断。整段固定宽度、部分提前释放、可用资源变化和档案修正都会影响解释，不能据此提高名义容量，也不能将历史开工序列直接视为满足单资源约束的可行排程。

## 申请字段与估算时长的溯源

**KTH** 的原始提交时间由 PWA 用开工、等待以及原作业号内的时间重建，档案报告其中 46 次做了修正。原始 `treq` 记录 EASY 所用的申请墙钟时间。档案去除了远程 U 节点及一条仅使用远程节点的作业，因而 SWF 头声明 28,490 条，文件实有 28,489 条。运行中可能有节点提前释放。[KTH 转换记录](https://www.cs.huji.ac.il/labs/parallel/workload/l_kth_sp2/index.html)

独立读取 [KTH 原始日志](https://www.cs.huji.ac.il/labs/parallel/workload/l_kth_sp2/KTH-SP2-1996-0.gz)，将申请时间转秒，申请字符串中 T、W、Z 每类取首次出现的显式数量并加末尾未标类型的数字，实际宽度从 `npe` 减去 U 节点。三元组及其重复次数与 SWF 一致，仅多出一条纯远程记录。210 条 `T8` 和 9 条重复节点类型的申请可以解释 219 条差异。该解码为独立推断，不能据此确认原用户意图或每条记录的配对。

**SDSC** 的 [JOBLOG 字段说明](https://www.cs.huji.ac.il/labs/parallel/workload/l_sdsc_sp2/format.txt)明列了提交时的申请处理器数和申请时间。可用记录中申请与分配恰好相等，未取得原始 JOBLOG 行来逐条排除上游代填。档案说明转换时调整了 183 个负等待和 1 个负运行时间，并指出 2 个缺开工的作业可用 CPU 时间近似。SWF 未逐行标识这两条。取消和失败的区分有限。[SDSC 转换记录](https://www.cs.huji.ac.il/labs/parallel/workload/l_sdsc_sp2/index.html)

**HPC2N** 的 Seth 由 120 个双处理器节点组成。申请时长是墙钟上限。PWA 记录了 77 个结束时间缺失后按 CPU 时间估算的运行时长，另有 1,048 条上游标为运行中的作业被设为状态未知。完整日志中单一用户贡献约 58% 的提交，结果对这类活动敏感。[HPC2N 转换记录](https://www.cs.huji.ac.il/labs/parallel/workload/l_hpc2n/index.html)

按 [Maui 44 列格式](https://docs.adaptivecomputing.com/maui/16.3workloadtrace.php)读取[原始日志](https://www.cs.huji.ac.il/labs/parallel/workload/l_hpc2n/HPC2N-2002-0.gz)，用第 9 列提交时间减去 SWF 时间原点 1,027,839,845，第 3 列乘第 32 列得到申请宽度，第 6 列为申请时长，第 22 列乘第 32 列得到实际宽度。四元组按重复次数全量核对，527,371 条均相符。对第 12 列结束时间为零的记录再加入第 11 列减第 9 列所得等待时间，77 个五元组在原始日志和 SWF 两边均各出现一次，且均进入 CSV。只在`hpc2n.estimated.tsv`中列出这 77 个本地编号，未用时长阈值推断。

## 复核

按[输入准备与复现步骤](../results/README.md)准备本地文件。输入压缩包会检查 SHA-256。转换器为每份来源输出用户局部重编号的 CSV、申请宽度 TSV 和元数据 JSON。HPC2N 另有估算时长排除清单。各 JSON 的 source、source_page、upstream_audit 字段记录资料来源和核验范围。

原始日志和作业级衍生表由使用者按来源条件取得。公开仓库仅分发汇总指标与转换、核对代码。
