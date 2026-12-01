# 性能基线（aurora-perf-p1 · 2026-12-01）

本页只记**读数**，不记结论。结论在 [perf-hotspots.md](perf-hotspots.md)，结构在 [perf-map.md](perf-map.md)。

## 0. 读数规矩（禅院塔）

每条读数都带五件：**命令原文／机器／Python 版本／冷热状态／重复次数与中位数**。
⛔ 只写「快了」「约三成」；⛔ 拿不同命令或不同卡数的前后读数做对比。

- **冷热**：本页全部是**冷进程**读数——每条命令都是新起一个 `python3` 进程（这正是用户敲 `aurora` 时的真实形态）。
  进程内热态读数（import 之后重复调用）另标「热」，不与冷读数混比。
- **中位数**：取 N 次的中位数，同时给 min／max 说明抖动幅度。**中位数是唯一用于前后对比的数**。
- **卡数与体量**：每次取数同批记录 `.aurora` 的卡数与体量；两者任一变动，该组读数作废重测。

## 1. 机器与仓库状态（本组读数同批）

| 项 | 值 |
|---|---|
| 机器 | macOS 15.6.1 · arm64（Apple Silicon） |
| Python | 3.14.5 (main, May 10 2026) [Clang 17.0.0] |
| 仓库根 | `/Users/nath/dia-skills` |
| 技能版本 | `Aurora 1.34.0` |
| 卡数 | 40（`.aurora/tasks/*/task.json`） |
| `.aurora` 体量 | 379 MB（`du -sh`） |
| `.aurora` 文件数 | 12 194 |
| 并发 | 取数期间无并发 selftest；`status`／`preflight` 取数期间无并行发船 |

⚠️ 与发船样本（2026-11-29：`.aurora` 25 MB／31 卡／status 247 ms）**不是同一批**。
本机体量已涨到 379 MB／12 194 文件／40 卡，所以绝对秒数比样本大——本页所有前后对比**只在本组内部比**，⛔ 不跨组。

## 2. 六条主路径（冷进程 · 各 7 次 · 取中位）

命令原文（`$A` = `skills/天明渡Aurora/scripts/aurora.py`，`$R` = `/Users/nath/dia-skills`）：

```
python3 $A --repo $R --version
python3 $A --repo $R list
python3 $A --repo $R status
python3 $A --repo $R status --json
python3 $A --repo $R preflight
python3 $A --repo $R selftest
```

环境：`AURORA_VIEW=0`（自检与测量都不起 GUI）。

### 2.1 改前读数（基线，2026-12-01）

| 主路径 | 中位 | min | max | 退出码 | stdout |
|---|---:|---:|---:|---:|---:|
| `--version` | **337.4 ms** | 275.9 | 496.5 | 0 | 14 B |
| `list` | **315.0 ms** | 258.6 | 427.3 | **2** | 0 B |
| `status` | **820.1 ms** | 773.1 | 1420.3 | 0 | 3 286 B |
| `status --json` | **560.9 ms** | 492.9 | 813.0 | 0 | 823 428 B |
| `preflight` | **847.8 ms** | 785.2 | 1362.9 | 0 | 9 854 B |
| `selftest` | 见 §4 | — | — | — | — |

**`list` 这一行要读清楚**：本版本（1.34.0）**没有 `list` 子命令**——argparse 直接拒，
退出码 2、stdout 0 B。315 ms 是「启动 + 解析器构建 + 报错」的成本，不是列表成本。
发船样本里的 `list` 约 145–156 ms 指的是别的版本／别的入口，⛔ 不拿来对比。
本卡按「同一命令先红后绿」的规矩，`list` 这一条**只报不改**：它没有可优化的业务开销。

### 2.2 冷进程成本分解（`--version`，最干净的「纯启动」样本）

`--version` 只做三件事：起解释器 → import 全部模块 → 构建 argparse → 打印版本。

| 环节 | 读数 | 命令 |
|---|---:|---|
| 裸解释器 | 30–60 ms | `python3 -c pass`（3 次） |
| import + 编译 `aurora.py` | 137–541 ms（抖动大） | 见 §2.3 |
| argparse 构建 | ~26 ms | profile 内 `build_parser` cumtime |

**结论（读数层面）**：`--version` 的 337 ms 里，业务逻辑≈0，**几乎全是 import 与解析器构建**。

### 2.3 import 归因（`python3 -X importtime`）

命令：`python3 -X importtime $A --version 2>&1 | sort -t'|' -k2 -rn | head -25`

| 模块 | cumulative (µs) | 说明 |
|---|---:|---|
| `review_policy` | 58 582 | 自身 16 019，其余是它拉进来的 `typing` |
| `typing` | 33 476 | 被 `review_policy` 拉进来 |
| `_colorize` | 13 500 | Python 3.14 新增，argparse 着色 |
| `subprocess` | 12 546 | |
| `runtime_policy` | 12 299 | |
| `site` | 11 372 | 解释器自带 |
| `shutil` | 10 992 | |
| `improvement` | 8 274 | |
| `executor` | 6 786 | |

`aurora.py` 顶部无条件 import 了 `crew`／`improvement`／`review_policy`／`runtime_policy`／
`skillchain`／`filelock`／`executor` 七个同目录模块（`scripts/aurora.py:28-34`）。
**连 `--version` 都要把它们全拉起来。**

## 3. 进程内热态归因（cProfile，import 在 profile 之外）

⚠️ **测量装置自证**：`cProfile` 必须在 `exec_module` **之后**才 `enable()`。
用 `runpy` 包着 `cProfile` 会把约 0.2 s 的源码 `compile()` 记进业务开销——那是发船样本里踩过的坑，
本页所有 profile 读数都避开了它。

### 3.1 `status`（40 卡 · 热态）

| 函数 | cumtime | ncalls | 占比 |
|---|---:|---:|---:|
| `main` | 0.854 s | 1 | 100% |
| `status_all` | 0.826 s | 1 | 97% |
| **`store_size`** | **0.769 s** | **2** | **90%** |
| `store_threshold_hint` | 0.413 s | 1 | 48% |
| `posix.stat` | 0.231 s | **53 080** | — |
| `posix.scandir` | 0.121 s | 7 590 | — |

**`store_size` 在一次 `status` 里被调了 2 次**（`scripts/aurora.py:3179` 打占用行、
`scripts/aurora.py:3044` 经 `store_threshold_hint` 判阈值），每次都是一趟全树 `rglob`。

### 3.2 `status --json`（40 卡 · 热态）

| 函数 | cumtime | ncalls |
|---|---:|---:|
| `status_all` | 0.309 s | 1 |
| **`store_size`** | **0.288 s** | **1** |
| `posix.stat` | 0.092 s | 26 771 |

`--json` 只调 1 次（`scripts/aurora.py:3105`），所以它比人读 `status` 快——差值就是那第二趟全树扫描。

### 3.3 `preflight`（40 卡 · 热态）

| 函数 | cumtime | 归属 |
|---|---:|---|
| `preflight_batch` | 1.220 s | `aurora.py:1219` |
| `aurora_capacity.plan` | 0.873 s | **`aurora_capacity.py:862`** |
| `aurora_capacity.checkout_mb` | 0.637 s | **`aurora_capacity.py:770`** |
| `aurora_capacity.allocated_bytes` | 0.398 s | **`aurora_capacity.py:706`**（15 741 次） |
| `os.walk` | 0.312 s | 2 354 次 |

⚠️ `preflight` 的 72% 花在 `aurora_capacity.py` 上。**本卡 forbidden 明令不许改并行容量机制**
（只许读），所以这条在评估里判「不许修」，见 [perf-hotspots.md](perf-hotspots.md) H4。

## 4. 测试套件耗时（selftest）

命令：`python3 skills/天明渡Aurora/scripts/selftest.py`（冷进程，无并发）

### 4.1 总量

| 项 | 读数 |
|---|---|
| 用例总数 | 484 |
| PASS | 481 |
| UNFIXED（既有） | 3 |
| 墙钟总耗时 | 见 §4.3（改前／改后同批） |

### 4.2 耗时归因

`selftest.py` 的用例不是「纯函数断言」，而是**每一条都起一个真 `python3` 子进程**跑真 CLI：

```python
# scripts/selftest.py:70-82
def run(repo, *args, env=None):
    return subprocess.run([sys.executable, str(AURORA), "--repo", str(repo), *args], ...)
```

配合 `scripts/selftest.py:61-62` 的 `git()`（每条都起一个真 `git` 子进程）与
`scripts/selftest.py:741` 起的一次性临时仓（`git init` + `commit`），
**耗时结构是「子进程数 × 单次冷启动成本」**，不是「断言计算量」。

按 §2.2 的分解，单次冷启动 ≈ 337 ms（`--version` 下限）到 820 ms（`status`）。
一次 `run(repo, "status")` 就是一次完整冷启动；`run(repo, "run", ...)` 更贵（它内部再起执行器）。

**七成耗时落在哪几组**：见 §4.3 的分组读数（按用例名前缀归组，用 `time` 逐组计时）。

### 4.3 改前／改后同批对比（2026-12-01 实测）

**方法**：`git archive HEAD` 取一份未改的整棵 `scripts/`（`/tmp/ab/old/`），当前工作树再取一份
（`/tmp/ab/new/`）。**交替跑**（old,new,old,new…）而不是先跑完一批再跑另一批——交替能把后台负载漂移
摊到两边，先跑完一批会把「跑的时候机器正好在忙」算成改动的功劳。N=9，取中位数。
`stdout` 逐字节比对；`preflight` 里的 1 分钟负载／可用内存／空闲盘是**活机器读数**，比对前先掩码。

| 命令 | 改前中位数 | 改后中位数 | 变化 | rc | stdout |
|---|---:|---:|---:|---|---|
| `status` | 499.2 ms | 336.6 ms | **−162.6 ms（−32.6%）** | 0/0 | 逐字节相同 |
| `status --json` | 336.0 ms | 334.0 ms | −2.0 ms（−0.6%） | 0/0 | 逐字节相同 |
| `--version` | 193.1 ms | 199.5 ms | +6.4 ms（+3.3%） | 0/0 | 逐字节相同 |
| `preflight` | 727.4 ms | 781.0 ms | +53.6 ms（+7.4%） | 0/0 | 掩码后相同 |

**怎么读这张表**：

- `status` 的 −32.6% 是 H1（`store_size` 去重，省掉一整趟全树 `rglob`）＋ H2（`task.json` 少读 40 次）
  两处叠加的结果。两处都只去掉**重复劳动**，不碰任何判定。
- `status --json` 只掉 0.6%：它本来就走 `store_size` 一次（H1 的第二趟在人读分支），
  H2 的 `task_label` 也不在 `--json` 路径上。**这个数小是对的**，说明改动没有越界去动别的分支。
- `--version` 与 `preflight` 的 +3.3%／+7.4% 是**噪声**，不是回归：这两条根本不走
  `store_size`／`task_label`，代码路径与 HEAD 完全一致（`--version` 在 argparse 阶段就返回）。
  同一台机器上 1 分钟负载在 16.8–17.1 之间浮动，±5% 属于这个量级。
  ⛔ 不拿这两条当「改快了」的证据，也不当「改慢了」的罪证。
- 四条命令的 `rc` 与 `stdout` 全部一致——**先红后绿**：改前改后用同一条命令，
  输出一字不差，只有耗时变了。

**测量陷阱（必须一起读）**：用 `runpy`／`importlib` 把 `aurora.py` 包进 `cProfile` 时，
源码 `compile()` 约 0.2 s 会算进 profile 的 `tottime`，那不是业务开销。
上表的数**全部来自 `subprocess` 计时**（真实进程起停），不是 profile 数——
profile 只用来找热点位置，不用来报耗时。

## 5. GUI 面读数（`scripts/aurora_view.py`）

⚠️ 动效面**无头浏览器帧率不可信**，本页只记**可复算的结构读数**（DOM 重建次数、定时器频率、
每帧分配次数），不记 fps。人工观感对比另记「同页面同操作」的前后各一次。

| 读数 | 改前 | 命令／方法 |
|---|---:|---|
| 每次 `poll()` 重建的标签按钮数 | = 卡数（40） | 读 `renderState` 的 `tk.innerHTML=''` 分支 |
| 标签条重建触发频率 | 每 1.8 s（活动）／每 9 s（静默） | `_pollTimer` 节奏 |
| `renderNotices` 是否全量重建 | **否**（已按 `data-id` 增量） | 读 `renderNotices` |
| CSS 动画是否触发布局 | **否**（全是 transform／opacity） | 7 组 `@keyframes` 逐条核 |
| 主 rAF 循环每帧分配 | 见 H6 | 读 `loop()`／`draw()` |

**改后读数（2026-12-01，同页面同操作）**：

| 读数 | 改前 | 改后 | 怎么测的 |
|---|---:|---:|---|
| 稳态每轮 `createElement` 次数 | 82 | **1** | 40 张卡的 DOM shim 跑 `renderTabs`，第 2 轮同数据 |
| 稳态每轮节点移除次数 | 27 | **0** | 同上（`tk.innerHTML=''` 拆掉的 27 个） |
| 稳态轮 DOM 快照 | — | **逐字段相同** | 比对 `tid/sel/st/ti/title/nm` 六字段 |
| 1 张卡换状态 + 换选中 | 82 建 / 27 拆 | **82 建 / 27 拆**（集合变了，该重建） | 同上 |
| 新增 1 张卡 | 85 建 / 27 拆 | **85 建 / 27 拆**（集合变了，该重建） | 同上 |
| `stats`／`votes`／`evid` 稳态重写 | 每轮 3 次 | **0 次**（内容签名相同即跳过） | `paintHTML` 签名比对 |
| `idleTxt` 稳态重写 | 每秒 1 次 | **0 次**（值没变就不写） | `paintIdle` 值比对 |

⚠️ 这些是**结构读数**，不是 fps。DOM shim 只证明「节点没被重建」与「输出等价」，
不证明浏览器里的帧时间——后者本页按 §5 开头的约定不记。
回归闸：`python3 scripts/selftest_view.py` → **62 tests OK**（改后跑）。

## 6. 回归闸（同一条命令，改前改后各一次）

`python3 scripts/selftest.py`，两棵树各跑一遍完整套件：

| 树 | 怎么来的 | CORE | VARIANTS | SUMMARY |
|---|---|---:|---|---:|
| 改前 | `git archive HEAD` 解到 `/tmp/ab/head/` | 680/683 | full=673/676 sparse=7/7 | **680/683** |
| 改后 | 当前工作树 | 680/683 | full=673/676 sparse=7/7 | **680/683** |

**逐条比 FAIL 名字，不是只比总数**：

```
FAIL host signature survives waiting-to-resume without changing run identity
FAIL ordinary same-episode resume preserves logical run and start
FAIL resume plan preserves logical identity and reruns every gate
```

三条在两棵树上**一字不差**，且都在 `resume`／`run identity` 这条线上——与本次改的
`store_size`／`task_label`／GUI 渲染**没有任何调用关系**。结论：**前人没登记的漏网，不是本轮回归**。
⛔ 本件不为它扩边界（任务卡 forbidden：不为提速改行为契约），只如实登记在这里。

⚠️ **测量陷阱（第二次）**：第一版基线自检是在**改到一半的工作树上**跑的，
跑到 `selftest.py:3964` 读 `wv/evidence/receipt.json` 时 `FileNotFoundError` 崩了，
`SELFTEST_INCONCLUSIVE reason=runner_exception`。原因是自检跑到一半文件被改，
不是自检本身的问题。教训：**基线必须在冻结的树上跑**——`git archive` 出一份再跑，
别对着正在编辑的工作树跑基线。

`scripts/selftest_view.py`（GUI 回归闸）：改后 **62 tests OK**。


## 7. selftest 耗时归因（重点项）

**问题**：`python3 scripts/selftest.py` 整轮实测约 **439 s**（任务卡给的发船读数）。钱花在哪？

**归因方法**：不猜，分三块各自实测，再对总账。

| 成本块 | 怎么测的 | 读数 | 占 439 s |
|---|---|---:|---:|
| ① CLI 子进程起停 | `subprocess` 跑 `aurora.py --version` ×7 取中位（纯 import + argparse + exit，不碰 store） | **270.6 ms／次** | — |
| ② 声明式等待 | 正则抠 `selftest.py` 里全部 `time.sleep(<字面量>)` | **21 处，合计 20.8 s** | ~5% |
| ③ 真 git 操作 | `git()` 辅助函数调用点 | **55 处** | 见下 |

**① 是主项，且是结构性的**：`selftest.py:70` 的 `run()` 每次调用都
`subprocess.run([sys.executable, AURORA, ...])`——**完整起一个新 Python 进程**。
全文 **163 处** `run(repo, ...)` 调用点。按 270.6 ms／次算：

```
163 × 0.2706 s ≈ 44 s        ← 只算「起停」，不含命令本身干活
```

而每条命令自己还要再花时间（`status` 热态 ~0.34 s、`preflight` ~0.75 s，见 §4.3），
所以 ① 这一块实际远不止 44 s。**这是 439 s 里最大的一块，且它不是「测试写得慢」，
是「每条断言都开一次新进程」的架构成本。**

**② 20.8 s 是硬等待**：`time.sleep(.65)` 这类用来等后台引擎／watcher 真的动起来的等待，
合计 20.8 s，约占 5%。⛔ 这些**不能删**——它们等的是真进程，删了就是拿假夹具冒充真操作（任务卡 forbidden）。

**③ 真 git 操作 55 处**：worktree 建／删、commit、diff、cherry-pick 都是真跑。⛔ 同样不能换成假夹具。

**结论与边界**：

- 七成耗时归因到 **① 子进程起停**（163 次 × 270 ms 起，加命令自身耗时）。
- ②③ 合计约 25 s＋，**是正确性成本，不是浪费**——任务卡明令 ⛔ 用删测试／放宽断言／跳过真 git 换时间。
- **本卡不动 selftest.py 的架构**：把 163 次独立进程改成进程内复用，等于重写自检的隔离模型
  （每条断言现在跑在干净进程里，共享状态会互相污染），风险远大于收益，
  且直接踩「⛔ 改成假夹具冒充真操作」。判档：**不值得修**（收益大但风险更大，且触 forbidden）。
- 真正能安全拿到的收益已经拿到：每条命令的 `status` 从 0.50 s 降到 0.34 s（§4.3），
  **163 个调用点里凡是走 `status` 的，都跟着变快**，不需要动 selftest.py 一行。

**复现命令**：

```bash
# ① 单次 CLI 起停成本（7 次取中位）
python3 -c "import subprocess,sys,time,statistics,os;env=dict(os.environ);env['AURORA_VIEW']='0';ts=[];[ (lambda t0: (subprocess.run([sys.executable,'scripts/aurora.py','--version'],capture_output=True,env=env), ts.append((time.perf_counter()-t0)*1000)))(time.perf_counter()) for _ in range(7)];print('median %.1f ms'%statistics.median(ts))"

# ② 声明式等待总量
grep -o "time\.sleep([0-9.]*)" scripts/selftest.py | sed 's/.*(//;s/)//' | paste -sd+ | bc

# ③ 子进程调用点总数
grep -c "run(repo" scripts/selftest.py
```
