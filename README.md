# RouteLab · 算法发现与调度回放

[![离线验收](https://github.com/haibaoseal/routelab/actions/workflows/ci.yml/badge.svg)](https://github.com/haibaoseal/routelab/actions/workflows/ci.yml)

**开放 10% 的借用预算，模拟总等待减少 31.59%。哪些作业反而等得更久？**

RouteLab 用 Python 生成和验证候选规则，用 C++17 回放排队与资源占用。每项实验都区分策略能看到的输入、模拟器掌握的真实工时和事后分析使用的信息。实验记录能帮助判断哪些决策值得改，改动会伤害谁，以及换一种编译方式能否降低试验成本。

[SHADOW-04 调度验证](docs/TRACE_SHADOW_V4.md) · [C++17 单头文件](policy/routelab_shadow_policy.hpp) · [基础回放](docs/TRACE_SHADOW.md) · [算法与编译实验](docs/EXPERIMENTS.md) · [Slurm 账本适配](docs/SLURM_REPLAY.md)

## SHADOW-04 · 按时间切分验证

| 离线对照 | 结果 | 如何核对 |
|---|---|---|
| 四个 GPU 集群，61 个队列，265,847 个作业 | 固定先到可运行策略（Fit），借用预算从 0 调至 10%，总等待下降 **31.59%**。7,101 件延后，325 件多等超过 1 小时 | [借用与分组结果](docs/TRACE_SHADOW_V4.md) |
| 单队列借入上限收紧到自身配额的 50% | 多等超过 1 小时的作业从 325 降到 284，配额稳定的 44 个队列中却从 **201 增至 246**。暂缓推广 | [汇总数据](results/shadow_v4.json) |
| 七条完整轨迹，无跨队列借用 | 按开发期选用动态回填，总等待比统一回填少 **11.49%**，仍比统一 Fit 多 **0.86%** | [离线交互页面](RouteLab-Shadow-v4.html) |
| 调度核与可移植策略库 | 联合核 86 批、904 个场景，GCC 和 Clang 的 774 份输出逐字节一致。另在 7 个场景中核对 **130,090 作业次**，策略库逐动作一致。GCC 四类操作微基准 P50 为 45–722 ns | [命令行工具](policy/routelab_shadow_cli.cpp) · [合成测试](tests/test_shadow_v4.py) |

在仓库根目录运行 `python3 -B tools/verify_shadow_v4.py` 可复算汇总、检查开发期选型和离线页面。用[三个合成作业](docs/TRACE_SHADOW_V4.md#先复算再运行一个小例子)可以复现一次借用导致的等待转移。完整轨迹的逐事件对照为历史实验结果。公开版不分发原始作业记录。

## 三分钟上手

**从一次隐藏的队列回退开始。** 打开[逐队列复核示例](docs/WAIT_GATE.md#检查小队列的尾部等待)，用两份小型合成 CSV 生成离线中文报告。100 个作业累计少等 6,700 秒，其中一个队列的 P99 却从 50 秒升至 200 秒。可在本机替换为自己的配对数据，检查受损队列和未启动作业。

**已有两份调度结果时**，用[逐作业等待检查](docs/WAIT_GATE.md)对比两个 CSV。工具会拒绝作业缺失和观察窗不一致的对照，按集群报告尾延迟和受损作业，并返回机器可读的判定。用下面的公开负例可以复现一项总等待下降 65.12% 却触发两处集群风险的方案。预期返回 `hold`，退出码 1。阈值是示例。

```bash
python3 -B tools/wait_gate.py --published fit_5 --max-delayed-bp 200 --max-over-hour-bp 50 --max-delay-s 86400
```

下载仓库后可直接双击以下 HTML 文件，均无需服务端或密钥。

- [RouteLab Shadow 04](RouteLab-Shadow-v4.html) 对照开发期和验证期，切换借入上限、保底卡数、队列分组和抢占规则，查看双编译器延迟分位数。
- [RouteLab Shadow](RouteLab-Shadow.html) 查看真实轨迹汇总。默认 5% 借用额度下，进入「风险复核」查看 Saturn 和 Venus 为何未通过。按集群筛选，调整上限并导出复核 JSON。判定只适用于选中的样本。
- [RouteLab Dispatch](RouteLab-Dispatch.html) 导入有交期和权重的单机 CSV，比较当前可见任务与完整清单。在「逐单影响」中筛选变差的工单，点击编号定位排程，再启用逐单保护重算。筛选不会裁剪导出清单。请勿把多节点 GPU 日志直接作为单机订单导入。

快速验证只需 Python 3.10+ 标准库。以下命令在仓库根目录运行，输出目录须为新目录。

```bash
python3 -B tools/verify_summary.py
python3 -B tools/slurm_trace.py example runs/slurm-demo
python3 -B tools/compile_policy.py runs/policy
```

第一条核对 JSON、场景 CSV 和 HTML 中的数字。第二条生成四个合成任务，把 `runs/slurm-demo/jobs.csv` 导入 Dispatch 即可检查排程。第三条导出标准 C++17 [策略源码与 C 接口](policy/rl_policy.h)。查询当前队列的函数 `rl_pick` 返回就绪表内的下标，输入非法时返回 −1。

## SHADOW-01 · 七条轨迹的基础回放

| 比较 | 离线观察 | 对部署的含义 |
|---|---|---|
| 3 条超算和 4 条 GPU 轨迹，固定资源，K2 对先到可放入 | 2,203,911 条标准化记录，1,100,973 件进入评估。K2 赢 5 条，合计受限等待增加 **7.90%** | 保留基线。检查 SDSC 上的长尾退化 |
| 逐项核对日配额下界与真实开工 | 3,105 件 GPU 作业即使独占本队列也无法按假设开工 | 日粒度配额无法完整解释现场 |
| 事后筛选的 44 个稳定队列，固定先到可放入，只改变借用额度 | 460,477 件作业，5% 相对 0% 的总等待下降 **65.12%**，6,772 件推迟，其中 1,572 件多等超过 1 小时 | 需先验证回收权限、卡型和受损上限 |
| 同一子集、同为 5% 借用 | K2 比预测短作业多等 **183.2 作业小时** | 借用收益不能归给 K2 |

作业等待一律在观察窗末截断，未启动数另报。以上是公开历史负载驱动的反事实仿真。没有更改线上队列，也未测得 GPU 费用节省。[完整结果](results/summary.json) · [72 个借用场景](results/stable.csv) · [固定占用的换序审计](docs/TRACE_EXCHANGE.md)

## 代码导览

| 研究问题 | 可运行实现 | 检验方式 |
|---|---|---|
| 什么失败会改变下一轮候选 | [配对反事实与阈值分裂](engine/h11_generate.py) · [装箱解释器](engine/h11_pack.py) | 96 个开发流，五臂同预算，冻结后独立评估。高损失配对未通过三项主对照 |
| 何时值得单独编译 | [受限表达式](prototypes/cf_popper_v03_d2/ast_dsl.py) · [多后端路由](engine/execution_router.py) | 1,024 棵 AST 的历史计时与差分检查。小负载解释器占优 |
| 如何约束局部改写 | [决策等价](tools/decision_equivalence.py) · [护栏准入和回滚](tools/guard_lifecycle.py) · [原生导出](tools/compile_policy.py) | GCC 与 Clang 各核对 1,152 个开发实例、86,400 次动作 |
| 排序器是否偷看未来 | [可见字段](tools/shadow_policy.h) · [事件回放](tools/shadow_replay.cpp) · [跨队列借用](tools/shadow_borrow.cpp) | [Python 独立重建占用区间](tools/shadow_check.py)，对比编译器的开工表和计数 |
| 如何复核历史提案 | [离线提案适配器](engine/llm_adapter.py) · [中断与恢复](engine/e2_smoke.py) | 只含模拟适配器和本地重放。[研究记录](docs/EXPERIMENTS.md)列明失败与撤回结论 |

## 开发与验证

推荐 Linux x86-64 或 WSL2。发布验证使用 Ubuntu 24.04、Python 3.12、GCC 13 和 Clang 18。标准调度回放使用 GCC 与 Clang，无需 FTLC。完整原生搜索测试还需要可执行的 `/dev/shm`、`/usr/bin/g++`、`/usr/bin/clang++` 与 [FTLC](https://github.com/rysana-os/ftlc) 0.4.26 Linux x64。将校验匹配的可执行文件放入 PATH 或通过 `FTLC_BIN` 指定。仓库不安装编译器，不附带二进制程序。

```bash
python3 -B -m unittest discover -s tests -v
python3 -B lab.py --rules examples/proposals.json --train-only --out train.json
python3 -B diagnose.py --rules examples/proposals.json --out feedback.json
```

公开版在带 FTLC 0.4.26 的 WSL2 环境通过 144 项测试。GitHub CI 使用 GCC 与 Clang，无 FTLC 时跳过需要该工具链的测试。完整[五臂复现步骤](docs/EXPERIMENTS.md)和[七轨迹复现步骤](results/README.md)另列。公开版只保留研究代码、说明、合成测试和汇总数据。请在仓库外或 `runs/` 中处理本地工作负载，避免提交输入、账号配置或模型日志。

数据由 [SenseTime HeliosData](https://github.com/S-Lab-System-Group/HeliosData) 和 [Parallel Workloads Archive](https://www.cs.huji.ac.il/labs/parallel/workload/logs.html) 提供。署名、筛选规则与使用条件见 [GPU](docs/TRACE_GPU.md)、[HPC](docs/TRACE_HPC.md) 和 [SDSC 声明](results/sdsc.NOTICE.txt)。
