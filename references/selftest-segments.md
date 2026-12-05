# 自检分段映射（2026-12-02：改完再开船又要全量，堵塞严重）

> **这份表回答一件事**：改了哪些文件 ⇒ 该跑自检的哪几段。
> 它是 `selftest.py --only-changed` 的判据正本；⛔ 不是「哪些用例可以跳过」的许可证。

## 一、为什么要有它

一张卡只加两个文件，却要跑 11 分钟全量——因为 `test_command` 只有一条。
实测：全量 813 项里，**62 处子进程、24 处真跑 `aurora.py`**，这些才是时间黑洞；
纯断言的用例几乎不耗时。

## 二、怎么用

分段默认关闭。仅当设置 `AURORA_SELFTEST_SEGMENTS=1`，`--only` 和 `--only-changed`
才选择分段。未打开开关时，这两个参数会报告 `SELFTEST_SEGMENTS full`，并与普通全量自检共用同一把锁。

```sh
# 默认全量
python3 scripts/selftest.py

# 实验模式：按改动自动选段
AURORA_SELFTEST_SEGMENTS=1 python3 scripts/selftest.py --only-changed scripts/aurora.py

# 实验模式：手动指定段
AURORA_SELFTEST_SEGMENTS=1 python3 scripts/selftest.py --only aurora,review
```

实验模式仍有跨段夹具依赖。单独运行 `--only host` 会缺少 `parallel` 段定义的船员和收卡夹具，
出现 `UnboundLocalError`。需要验证宿主席时可用默认全量自检。

## 三、判据（三条，缺一即升全量）

1. **改动碰到「核心」⇒ 全量**：`selftest.py` 自己、`runtime_policy.py`、`review_policy.py`、
   `crew*.py`、`filelock.py`。这些是判据层，改它们等于改尺子，必须全量验。
2. **改动不在任何段的覆盖里 ⇒ 全量**：宁可慢，不许漏。
3. **`--only-changed` 只减「跑哪些段」，⛔ 不减判据**：段内断言一条不少，
   红照旧判红、照旧重试。

## 四、段与覆盖（按模块分，不按用例名分）

| 段 key | 覆盖文件（前缀匹配） | 大致内容 |
|---|---|---|
| `aurora` | `scripts/aurora.py` | 引擎主链、状态流转、预检、靠岸 |
| `capacity` | `scripts/aurora_capacity.py` | 航道、批次、独航、资源 |
| `parallel` | `scripts/aurora_parallel.py` | 撞坞聚簇、串行、派单 |
| `view` | `scripts/aurora_view.py` | GUI、人话、通知 |
| `review` | `scripts/review_bridge.py`, `scripts/review_policy.py` | 评审契约、证据包、票面 |
| `crew` | `scripts/crew*.py` | 船员、席位、探活、能力闸 |
| `host` | `scripts/host_seat.py` | 宿主席、签字、交接单 |
| `gate` | `scripts/pr_gate.py`, `pr-policy.json` | PR 准入闸 |
| `usage` | `scripts/usage_ledger.py`, `scripts/fake_model.py` | 用量账、假模型 |
| `patrol` | `scripts/patrol.py` | 轻巡狩 |
| `docs` | `*.md`, `references/`, `judgments/` | 文档类：只跑文档一致性段 |

**未列出的文件** ⇒ 全量（判据 2）。

## 五、与快道的关系

两层是**串联**的，不互相替代：

```
改动 → 快道判（risk:low + smoke + 白名单/惰性新增）
        ├─ 过 ⇒ 前台只跑 smoke，全量后台补跑
        └─ 不过 ⇒ test 阶段照常跑，启用实验分段时才按 --only-changed 选段
```

快道管「要不要现在就跑全量」，本表管「跑全量时先跑哪几段」。
⛔ 不要拿本表当「可以不跑全量」的理由——后台补跑照旧。

## 五点五、第四层（段并行）：**实测判死**（2026-12-02）

> 一句话：**段并行比串行更慢**。已实现（`scripts/selftest_parallel.py`）并实测，
> 结论是「不要用」，原因写在这里以免后人重试。

**做法**：不改 `selftest.py` 内部（`total`/`passed` 是 `main()` 局部变量，798/741 处引用，
段函数化成本极高），改用**子进程 + 段锁**：每段一个独立进程，各建自己的临时世界。

**实验模式下已验**：段锁生效（`--only gate` 与 `--only usage` 同时跑，两段都 rc=0、都没被锁挡）。
文件写入检查中，`host`／`review` 未写入 SKILL_ROOT，`aurora` 会写
`judgments.md` 与 `zz-selftest-*`。这些检查只涉及文件写入，跨段夹具仍需单独验证。

**为什么仍然判死**：

| 项 | 读数 |
|---|---|
| 串行全量 | 约 **11 分钟** |
| 段并行（3 路，10 段） | **超过 20 分钟仍未结束** |

根因：**每个段子进程都要跑一遍完整的 `main()` 前置夹具**（造临时仓、起 GUI、跑
`aurora.py init`）。这些开销被复制了 10 份，远超并行省下的时间。

这与第二层「只省段内」是同一个根因：**段外前置开销是共享的，且无法通过分段消除**。

入口在拿锁前确定实际选段。仅实验模式中手动指定单个只读段时使用该段自己的锁。
按改动自动选段、手动选择多段、选择 `aurora` 段和全量自检沿用同一把全量锁。

**结论**：`selftest_parallel.py` 保留（它记录了这条路怎么走、边界在哪），
但**默认不要用**。要真提速，得先把 `main()` 的前置夹具与段解耦——那是重构，不是并行。

## 五点六、锁被占 ≠ 红：宿主自己在跑自检时，引擎这一轮不算测试失败（2026-12-04）

`selftest.py` 用 `flock` 守一份自检锁，撞锁时打印 `SELFTEST_INCONCLUSIVE reason=concurrent_selftest`
并 `return 3`。**exit=3 同时也是 `runner_exception` 的号**——按号段判「可重试」就把真红也放过去了。

判据只有一条，两个条件同时成立：`exit == 3` **且** 输出含 `SELFTEST_INCONCLUSIVE` 与
`concurrent_selftest`（`aurora.py::selftest_busy_result`）。命中后引擎先等
`AURORA_SELFTEST_BUSY_WAIT`（默认 90s）重跑一次；仍被占 ⇒ `blocking_stage: selftest_busy`、
按 `awaiting_*` 语义**不消耗 attempt**，⛔ 不落 `tests_fail`。

两条现场纪律：

- ⛔ 别手动删 `.aurora-selftest.lock`：`flock` 随进程退出释放，文件残留是常态；真正占锁的是**还活着的进程**
  （`pkill` 不彻底时最常见）。
- 宿主想跑全量又怕撞锁 ⇒ 先确认没有引擎在跑同一张卡的 test，别用「杀了再跑」的方法抢锁。

## 五点七、船卡的默认自检口径：最低限度（2026-12-04 用户令）

每张卡的 `test_command` 只跑**这一轮改动**能影响到的部分：

- 有具体路径 ⇒ `selftest.py --only-changed <路径…>`（选段判据见 §三）。
- 只改了单个函数／单个探针 ⇒ 直接单跑那个探针（秒级），把读数写进 `evidence/implement.done.json`。
- **全量只跑两次**：收尾落正本前一次、宿主亲自动手那轮一次。⛔ 不在卡内每轮跑
  `--only aurora`（约 12 分钟，一晚四张卡就是四十分钟纯等待）。

卡面写成全量 ⇒ 按「改卡」处理（supersede 重发），⛔ 不让卡自己去扛全量；这不是放宽验收，
验收仍是 `build + test + 评审 + goal` 的合取，只是把「test」钉在改动面上。

## 六、诚实缺口

- 段是按**模块**切的，不是按「用例 → 覆盖路径」精确映射。改 `aurora.py` 仍会跑
  `aurora` 段整段（含与本次改动无关的用例）。要更细得建用例级映射表，成本高得多。
- 跨模块耦合的用例（如 `aurora` 段里跑 `capacity`）会被重复计入两段；这是有意的
  （宁可多跑，不许漏）。
- 本表需随代码演进维护：新增 `scripts/*.py` 时若不登记，会走判据 2 全量——安全但不快。
