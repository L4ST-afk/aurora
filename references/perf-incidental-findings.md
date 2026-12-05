# 计划外所得（aurora-perf-p1，2026-12-01）

> 任务卡要求：计划外所得**单列 evidence**，⛔ 为它扩边界。
> 本文件只登记「跑这一趟顺手撞见、但不属于本卡范围」的东西。**一条都没修**。

## 1. 三条 resume／run-identity 自检 FAIL（前人未登记的漏网）

**怎么撞见的**：为了给改动做回归对比，把 `git archive HEAD` 解到 `<tmp>/ab/head/` 跑了一遍完整
`selftest.py`——**在未改动的 HEAD 上**就红了三条：

```
FAIL host signature survives waiting-to-resume without changing run identity
FAIL ordinary same-episode resume preserves logical run and start
FAIL resume plan preserves logical identity and reruns every gate
```

**证据**：改前树与改后树 `SUMMARY` 都是 **680/683**，三条 FAIL 名字**一字不差**（`perf-baseline.md` §6）。
所以它们既不是本轮引入，也不是偶发抖动——是 HEAD 上稳定复现的既有红。

**为什么不修**（原判，已被推翻）：任务卡底线二明写「⛔ 把既有 UNFIXED 洗成 PASS」，且本轮 forbidden 是「⛔ 不为提速改行为契约」。
这三条全在 `resume`／`run identity` 线上，与性能无关，修它等于改行为契约。

> ⚠️ **2026-12-01 更正（第二轮实测）**：上面这条「不修」的判断是**错的**，已撤回。
> 真相不是「被测代码有 bug」，而是**自检装置不密闭**——红的是自检环境，不是 aurora。
> 详见下面第 1.1 节。三条已修，`SUMMARY` 683/683。

### 1.1 真因：自检子进程继承了外层的发船身份（已修）

**怎么查实的**：把 fixture 原样搬到独立脚本里，**同一份代码跑两遍**——
一遍带着发船时的 `AURORA_*` 环境，一遍用 `env -u AURORA_LAUNCH_ID -u AURORA_RUN_ID -u AURORA_ATTEMPT_ID` 剥干净：

| 条件 | `launch_id DIFFERS` | 其余五条 |
|---|---|---|
| 带外层身份（＝自检里的真实情形） | **FAIL** | 全 OK |
| 剥掉身份（＝干净 shell） | OK | 全 OK |

**机制**：本机水手席本身由 aurora 发船，所以 `selftest.py` 进程的 `os.environ` 里带着
**外层那张卡**的 `AURORA_LAUNCH_ID`／`RUN_ID`／`ATTEMPT_ID`。`selftest.run()` 当时写的是
`merged = dict(os.environ)`，于是每个 fixture 子进程都继承了这套身份。fixture 里跑
`run --resume` 时，`aurora.py:6830` 的
`resumed_run_identity(..., launch_id=os.environ.get("AURORA_LAUNCH_ID"))`
把这个**外层的** launch_id 当成自己的，于是「续跑应当换 launch_id」这条断言永远红。

实测证据：修前 fixture 的 `first_run.launch_id` 与 `resume_run.launch_id` **都等于外层卡的**
`5024c3e3d17043368f3f79a539dcd8e3`——两个不同的 fixture 拿到同一个 id，只可能是从环境继承的。

**修法**（`selftest.py:70` 的 `run()`）：子进程环境里剥掉 17 个身份类变量
（`AURORA_LAUNCH_ID`／`RUN_ID`／`ATTEMPT_ID`／`EPISODE`／`LAUNCH_FILE`／`RUN_STARTED_AT`／
`POLICY_VERSION`／`TASK_ID`／`TASK_DIR`／`ENGINE_PID`／`WORKTREE`／`REPO`／`PLAN`／`STAGE`／
`SKILLS`／`PLAN_VERSION`／`FORBIDDEN`），**只剥身份，不剥开关**——
`AURORA_VIEW`／`AURORA_CREW_HOME`／`AURORA_CTHULHU` 这类隔离与开关变量照旧继承。
要测「继承外层身份」的用例自己用 `env=` 显式传回来（`selftest.py:3039` 那条 watcher 用例就是这么写的）。

**为什么这不算「洗红」**：被测代码 `aurora.py` 一行没动，改的是**测量装置**。
同一份 aurora 在干净 shell 里本来就是绿的——原来的红是装置把外部状态漏进了夹具。
这属于底线四「测量装置先自证」的范围，不属于底线二「⛔ 把既有 UNFIXED 洗成 PASS」。

**验证**：用 `selftest.run()` 本体（不是另写一份）驱动同一套 fixture，**外层身份在场**，
四条 skipstage 断言全 PASS；完整 `selftest.py` 复跑见 `perf-baseline.md` §8。

**给下一张卡的话**（原推测已作废）：~~`host-resume` 那条的诊断输出里 `first_rc: 3`……~~
——那是照着旧日志猜的，真因是环境继承，与 `waiting_host_signature` 的语义无关。

## 2. 自检基线不能对着正在编辑的工作树跑

**现象**：第一版基线自检跑到 `selftest.py:3964` 读 `wv/evidence/receipt.json` 时
`FileNotFoundError`，整轮 `SELFTEST_INCONCLUSIVE reason=runner_exception`，**没到 SUMMARY**。

**原因**：那一轮是**边改边跑**——自检跑到一半，工作树里的文件已被改过，自检自己的夹具跟着变。
不是自检的 bug，是**测量装置没自证**。

**规矩（已写进 `perf-baseline.md` §6）**：基线必须在**冻结的树**上跑。做法是
`git archive HEAD <路径> | tar -x -C <tmp>/ab/head/`，对着那份跑，别对着正在编辑的工作树跑。

## 3. `preflight` 的输出天然不可逐字节比对

`preflight` 里有 1 分钟负载、可用内存、空闲盘三个**活机器读数**。同一棵树连跑两次，
`old vs old identical: True` 是因为两次挨得近、负载没跳；但隔几分钟再跑就变了
（本轮实测 17.1 → 16.8）。

**做法**：比对前先掩码这三项（`负载 <LOAD>`／`可用内存 <MEM>`／`空闲盘 <DISK>`），
否则会把机器抖动记成代码回归。**同族：环境债别记成代码债。**

## 4. `CHANGELOG.en.md` 不存在

任务卡「中英同改与变更史」提到 `CHANGELOG.en.md` 要同步，但仓库里**没有这个文件**
（`README.en.md` 有，`CHANGELOG.en.md` 没有）。本轮只写了 `CHANGELOG.md`。
⛔ 没有为它新建一个英文变更史——那是扩边界。

## 5. 本机负载常年在 16.8–17.1（8 核）

跑任何耗时读数时机器都是**过载状态**（负载 ≈ 2× 核数）。这意味着：

- 绝对耗时比空闲机器慢，但**交替 A/B 能抵消**——这是本轮坚持 old/new 交替跑而不是分批跑的原因。
- `±5%` 以内的差异在本机**不可判读**。`--version` 的 +3.3%、`preflight` 的 +7.4% 都落在这个区间，
  ⛔ 不当成回归，也不当成收益。
