# 从 Slurm 本地账本回放独占节点的任务

[导入器](../tools/slurm_trace.py) 读取本地 `sacct` 导出和已有业务表，生成 [RouteLab Dispatch](../RouteLab-Dispatch.html) 可打开的 `jobs.csv`。只依赖 Python 3.10+ 标准库，无需编写模拟器。它不连接调度器、不上传日志、不提交作业。已验证的是合成文件与本地页面共用的排程引擎，未连接生产 Slurm、Kubernetes 或 vLLM。

**只适用于一个专用节点的完整独占队列。** 每个作业从开始到结束连续占用整台机器，任务独立、不可抢占，释放时间和业务条款不随排序改变。若原来是多节点池，事后只选某节点上的作业会遗漏当时的其他候选。存在依赖、预约、共享 CPU/GPU、许可证等额外约束或日志不全时，请停止。导入器能检出部分矛盾，无法从账本证明这些前提。

## 用合成数据试跑

在仓库根目录运行，输出必须是新目录。第一条命令生成四个合成任务，可将生成的 jobs.csv 直接导入页面。

```powershell
python -B tools/slurm_trace.py example runs/slurm-demo-01
node tools/dispatch_lab.js runs/slurm-demo-01/jobs.csv ready
```

第二条是可选的命令行检查。默认规则顺序为 101、103、104、102，加权拖期为 6。样本目录还包含两份原始合成输入和 `import.json`。

## 从已有记录准备两份输入

以下为有权读取完整专用分区账本时的 Linux 导出示例。替换分区及时间窗，选取从空队列到再次排空的完整批次。先用 `sacct --helpformat` 核对本地版本。若缺少 `Exclusive` 等必需字段，请勿补造。不要按完工状态筛除失败记录。`--allocations` 只取作业分配，`--duplicates` 保留重复记录供检查，`--parsable2` 使用竖线分隔且行尾无竖线。[Slurm sacct 官方手册](https://slurm.schedmd.com/sacct.html)

```bash
TZ=UTC LC_ALL=C SLURM_TIME_FORMAT='%Y-%m-%dT%H:%M:%S%z' \
sacct --local --allusers --allocations --duplicates --parsable2 \
  --partition=dedicated01 --starttime=2026-01-02T00:00:00 --endtime=2026-01-03T00:00:00 \
  --format=Cluster,Partition,JobID,JobIDRaw,NodeList,NNodes,Exclusive,Submit,Eligible,Start,End,ElapsedRaw,State,ExitCode,DerivedExitCode,Suspended,Restarts \
  > sacct.psv
```

请使用仅本地可读的新文件路径。两份输入均要求 UTF-8、保留表头、固定列序、1 至 100 行数据，每文件不超过 128 KiB。字段不带引号或空白，不允许空行。绝对时间精确到整秒，须带 UTC 标记 `Z` 或 `+0000`，如 `2026-01-02T09:00:00+0000`。不能把本地时钟直接加上 UTC 标记。

将已有订单或服务承诺记录按下列列序导出为 `business.csv`。示例仅展示一条业务记录。

```csv
Cluster,JobID,Submit,KnownUTC,DeadlineUTC,Weight
demo,101,2026-01-02T08:59:59Z,2026-01-02T08:59:59Z,2026-01-02T09:00:55Z,2
```

按集群、作业号和提交时刻一对一匹配。`KnownUTC` 为交期和权重均已确定的时间，须不晚于 `Eligible`。`DeadlineUTC` 取任务原有的软交期，`Weight` 取每秒拖期的业务损失权重。缺任一项即不能计算该目标。禁止用 `Start`、`End` 或实测耗时倒推交期，也不使用 `Priority` 代替权重。Slurm 的 `DEADLINE` 是终止状态，`Timelimit` 是运行时限，`sbatch --deadline` 还可能导致作业被移除。[sacct 字段和状态](https://slurm.schedmd.com/sacct.html) · [sbatch 期限语义](https://slurm.schedmd.com/sbatch.html#OPT_deadline)

## 转换和复核

确认上述前提后执行。两个来源参数填写可追溯的本地制度或快照版本，限字母、数字、点、下划线和连字符，以字母或数字开头，最长 128 字符。不要填写凭据或个人信息。

```powershell
python -B tools/slurm_trace.py convert sacct.psv business.csv runs/slurm-import-01 --deadline-source sla-v1 --weight-source cost-v1 --confirm-single-node
```

| 输出列 | 定义 | 允许范围 |
|---|---|---|
| id | 普通 JobID，与 JobIDRaw 相同 | 唯一，1 至 10 位正整数，无前导零 |
| r | Eligible 减批次最早 Eligible | 0 至 1,000,000 秒 |
| p | ElapsedRaw，须等于 End 减 Start | 1 至 10,000 秒 |
| d | DeadlineUTC 减同一时间原点 | 0 至 1,000,000 秒 |
| w | Weight | 整数 1 至 1,000 |

`Eligible` 表示可运行时刻，`ElapsedRaw` 按秒报告。`Exclusive=NODE` 要求节点独占。[Slurm 作业字段](https://slurm.schedmd.com/sacct.html#SECTION_Job-Accounting-Fields) 导入仅接受同一集群、分区和节点，`NNodes=1`，`COMPLETED`，两项退出码皆 `0:0`，暂停和重启皆为零。检查 `Submit ≤ Eligible ≤ Start < End` 和执行区间无重叠。步骤、数组、异构作业、重复编号、未匹配行、空值、时间不一致或超范围值使整批失败，不裁剪、不缩放、不删除异常行。按可运行时间和数值作业号排序以避免用历史启动顺序打破平局。

`import.json` 记录来源、文件摘要、任务数、时间原点、转换规则和假设。请与 CSV 一起保存在本地。真实输入与输出可能包含敏感标识。可运行 `python -B -m unittest discover -s tests -p test_slurm_trace.py -v` 检查导入器。

**解释边界。** 若任务动态到达，使用 `ready`。仅在决策前已知完整清单时使用 `announced`。实测耗时在当时通常未知。本回放假设换序后耗时固定且可供规则使用，页面也不会重现历史空闲、限流和调度开销。单条日志无法识别换序后的真实反事实结果。指标仅用于这一工作负载假设下的本地比较，不能直接解释为上线收益。
