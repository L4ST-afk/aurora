# 自检分段映射（2026-12-02：改完再开船又要全量，堵塞严重）

> **这份表回答一件事**：改了哪些文件 ⇒ 该跑自检的哪几段。
> 它是 `selftest.py --only-changed` 的判据正本；⛔ 不是「哪些用例可以跳过」的许可证。

## 一、为什么要有它

一张卡只加两个文件，却要跑 11 分钟全量——因为 `test_command` 只有一条。
实测：全量 813 项里，**62 处子进程、24 处真跑 `aurora.py`**，这些才是时间黑洞；
纯断言的用例几乎不耗时。

## 二、怎么用

```sh
# 按改动自动选段（引擎在 test 阶段调这个）
python3 scripts/selftest.py --only-changed "skills/天明渡Aurora/scripts/aurora.py"

# 手动指定段
python3 scripts/selftest.py --only aurora,review

# 不给参数 ⇒ 全量（默认行为不变）
python3 scripts/selftest.py
```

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
        └─ 不过 ⇒ test 阶段跑 --only-changed 选出的段
```

快道管「要不要现在就跑全量」，本表管「跑全量时先跑哪几段」。
⛔ 不要拿本表当「可以不跑全量」的理由——后台补跑照旧。

## 五点五、第四层（段并行）：**实测判死**（2026-12-02）

> 一句话：**段并行比串行更慢**。已实现（`scripts/selftest_parallel.py`）并实测，
> 结论是「不要用」，原因写在这里以免后人重试。

**做法**：不改 `selftest.py` 内部（`total`/`passed` 是 `main()` 局部变量，798/741 处引用，
段函数化成本极高），改用**子进程 + 段锁**：每段一个独立进程，各建自己的临时世界。

**前提已验**：段锁生效（`--only gate` 与 `--only usage` 同时跑，两段都 rc=0、都没被锁挡）。
安全边界也验了：`host`／`review` 零处写 SKILL_ROOT（只读，可并行）；`aurora` 写
`judgments.md` 与 `zz-selftest-*`（拿全局锁，独占）。

**为什么仍然判死**：

| 项 | 读数 |
|---|---|
| 串行全量 | 约 **11 分钟** |
| 段并行（3 路，10 段） | **超过 20 分钟仍未结束** |

根因：**每个段子进程都要跑一遍完整的 `main()` 前置夹具**（造临时仓、起 GUI、跑
`aurora.py init`）。这些开销被复制了 10 份，远超并行省下的时间。

这与第二层「只省段内」是同一个根因：**段外前置开销是共享的，且无法通过分段消除**。

**踩到的真 bug（已修，保留价值）**：段锁逻辑写对了，但 `entrypoint()` 先拿锁、
`main()` 才解析参数 ⇒ 拿锁时 `ACTIVE_SEGMENTS` 还是 `None`，全部走全局锁，并行失效。
修法：`_parse_segments_from_argv()` 把参数解析提到拿锁之前。

**结论**：`selftest_parallel.py` 保留（它记录了这条路怎么走、边界在哪），
但**默认不要用**。要真提速，得先把 `main()` 的前置夹具与段解耦——那是重构，不是并行。

## 六、诚实缺口

- 段是按**模块**切的，不是按「用例 → 覆盖路径」精确映射。改 `aurora.py` 仍会跑
  `aurora` 段整段（含与本次改动无关的用例）。要更细得建用例级映射表，成本高得多。
- 跨模块耦合的用例（如 `aurora` 段里跑 `capacity`）会被重复计入两段；这是有意的
  （宁可多跑，不许漏）。
- 本表需随代码演进维护：新增 `scripts/*.py` 时若不登记，会走判据 2 全量——安全但不快。
