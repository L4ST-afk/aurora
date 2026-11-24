---
name: 天明渡Aurora
description: "按任务卡运行可恢复的工程执行：在临时 worktree 中实现、构建、测试，由两名或三名独立评审分别核验验收结果与代码审查；多数票只放行到 ready，硬性检查失败仍阻断。适用于无人值守实现、跨会话续跑和需要预算、超时、路径与证据边界的工程任务。机器名 aurora-crossing。"
agent_created: true
metadata:
  vaccineOrigin: local
  label: 工程续航
---

# 天明渡Aurora · 工程续航

**一句话定位**：把长任务拆成可中断、可续跑、可核验的执行单元，结果和未完成项都落在任务回执里。

天明渡不是更强的编程模型。它是一个可恢复的执行器。

**三句话看懂它**：

1. **一张卡＝一件活。** 你写清楚「做什么、改哪些文件、怎么算做完」，它去干。
2. **干在临时 worktree 里，不碰你的工作区。** 跑通了停在 `ready_to_commit` 等你签字，⛔ 不自动提交、不 push。
3. **没跑通就停在 `stuck`，但代码不丢。** `--resume` 接着跑，能跳过的步骤会跳过（不重复付模型钱）。

```text
任务卡
  -> 临时 worktree
  -> 实现与修复（L0：最多 max_attempts 轮）
  -> 构建和测试（硬门）
  -> 多方验收票决
  -> 多方代码审查票决
  -> ready_to_commit
  -> 单独的提交授权
```

状态怎么一步步走、卡在哪一环会停在 `stuck`，见下面的[状态流转图](#状态流转一张卡怎么走完一夜)。字段怎么填见[任务卡字段速查](#任务卡字段速查)。

**机器入口**：

```bash
python3 scripts/setup.py --repo <repository>          # 首次接入（体检→采集→探测→落地→下一步）
python3 scripts/aurora.py --repo <repository> init --file tasks.example.json
python3 scripts/aurora.py --repo <repository> dry-run
python3 scripts/aurora.py --repo <repository> run --task <id>
python3 scripts/aurora.py --repo <repository> status --task <id>
python3 scripts/aurora.py --repo <repository> commit --task <id> --yes
python3 scripts/aurora.py --repo <repository> clean --task <id>
python3 scripts/aurora_parallel.py --repo <repository> --jobs 2
python3 scripts/aurora.py selftest
python3 scripts/aurora.py setup --repo <repository>   # 同上，透传给 setup.py
python3 scripts/aurora.py meter --repo <repository> --task <id> --log <usage.jsonl>   # opt-in 计量
```

## 装一次，之后敲 `aurora`

Mac/Linux 上先装全局入口，省掉每次一长串路径：

```sh
sh scripts/install-cli.sh          # 链到 ~/.local/bin/aurora，不需要 sudo
aurora --version                   # 确认装上
```

装完就是 `aurora status`、`aurora run --task x`，不用再写 `python3 /path/to/aurora.py --repo .`。
入口脚本只是转发（`exec python3 scripts/aurora.py "$@"`），⛔ 不复制任何逻辑，改脚本立刻生效。
`--uninstall` 移除；`AURORA_BIN_DIR` 换安装位置；`AURORA_SKILL_DIR` 换技能目录。

**日常三条命令**：

```sh
aurora status                      # 有几张卡、各跑到哪了（不给 --task 就列全部）
aurora status --task <id>          # 一张卡的详情 + 下一步该敲什么
aurora run --task <id>             # 跑
aurora diff --task <id>            # commit 前看改了什么（--patch 看完整 diff）
aurora run --task <id> --resume    # 卡住了续跑（能跳实现器就跳，不重复付钱）
```

`status` 默认是人读摘要；要机器可读加 `--json`（写前写后都认）。退出码见「DX 档」那节的表。

## 首次接入

第一次进一个仓库，跑 `setup.py`，不要先手抄 `tasks.example.json`。五段：体检（python/git/仓库/是否已接入）→ 采集（allowed/protected/实现命令）→ 探测（工作区、worktree 可写、离线自检）→ 落地（写 `.aurora/tasks.json` 与 `.aurora/FIRST_RUN.md`）→ 下一步（几条可直接粘的命令）。

- 一张 **`hello-aurora` 演示卡**会走完实现、构建、测试、验收评审和代码评审，让你先看见 `ready_to_commit` 与回执，再填真任务卡。
- **取值只走命名参数**（`--from`／`--implement`／`--allow`／`--protect`／`--jobs`），不靠「按顺序喂答案」——插一问就静默错位。`--yes` 完全不提问；非 TTY 自动等同 `--yes` 并明说一句。
- `--dry-run` 的闸在**真正写文件那一层**，并打印「0 → N」的卡数计数验收；干跑不建目录、不写卡。
- 重复接入默认拒（exit 3）；`--force` 才重写，且**保留你自己加的卡**（只替换同名卡），旧卡集先备份成 `.aurora/tasks.json.bak-<时间戳>`。
- ⛔ 向导不收集凭据、不写 token、不跑你的实现命令。
- **首次接入问答（`--interview`）**：收实现命令、两到三条独立评审命令和可选修复命令，产出草卡 `.aurora/first-sail.json`，不直接并入 `tasks.json`。评审命令分别运行在 `acceptance_review` 和 `review` 阶段，末行必须输出 JSON：`{"reviewer_id":"配置中的 ID","verdict":"pass|fail|abstain"}`。两名评审需两票通过；三名评审至少两票通过。配置只记录调用方声明的身份与路由，Aurora 不声称能独立证明模型供应商身份。


## 何时用 / 不用

用在：

- 工作量明确、验收标准可运行验证的工程任务。
- 需要跨轮次实现、修复、测试和证据留痕。
- 希望夜间运行，但预算、分支、路径和合并权仍由人控制。
- 需要把工人、测试和审查分成独立角色。

不用在：

- 没有可验证验收标准的开放性任务。
- 需要立即改源工作区未提交内容的任务。
- 需要直接合并、推送或释放生产凭据的任务。
- 只做库级巡检、skill 交付打包或通用经验检索。

它不替代：

通用工程经验的判据正本、库级巡检与批量优化编排、skill 写作与交付判据、外发打包——分别由各自工具承担，本件不重复实现。

## 执行规则

1. 每个任务必须有：
   - `id`
   - `description`
   - `acceptance`
   - `allowed_paths`
   - `protected_paths`
   - `max_attempts`
   - `timeout_seconds`
   - `cost_ceiling`
2. 实现命令不能给自己的改动投票；验收票与代码审查票分阶段收集。
3. 测试代理只能改允许的测试证据；实现代理不能把任务改成 `done`。
4. 工作在临时 git worktree 和临时分支里。
5. 源工作区不合并；不运行 `git add -A`。
6. 多数票只把任务推进到 `ready_to_commit`；提交仍需单独授权，不合并、不推送。
7. 只有显式 `--yes` 的 commit 命令能提交，**且必须在交互终端**；非交互调用须 `AURORA_MANUAL_COMMIT=1`（人工当次签字）。
8. 达到单命令超时、配置的总运行时限、重试上限或评审票数不足时停在 `stuck`。
9. 清理不强删有未提交改动的 worktree；必须先明确处置其内容。
10. 证据不足时不补判为通过。
11. **真值表**：任一必需证据失败即 `stuck`；**PASS 不得补偿 FAIL**；缺证据等同失败（含「声明了 `goal` 却没给 `goal_check`」）。裁决只由 `run_task` 的固定代码路径产生，报告与日志不得反向改判。
12. **任务卡只读主仓库副本**：`load_tasks` 每次从 `.aurora/tasks.json` 加载，worktree 内的任务卡副本不参与裁决——实现器改 worktree 副本无效。⛔ 不另造「不可变 acceptance」机制。
13. **单写者**：同一 task 同时只允许一个 `run`（`.aurora/tasks/<id>/.lock` 上 `flock`，拿不到即退，不改状态）。**状态门**：只有 `pending` 能进 `run`；`stuck` 只能用 `run --resume` 续跑（复用原 worktree 与已写代码；人给的答复另存 `reply.json`，续跑时注入 `$AURORA_REPLY`；**若 acceptance／goal 在 stuck 之后被改过，裸 `--resume` 会被 `acceptance_changed` 拒**——要么把标准改回去，要么加 `--rework` 明确丢弃旧 worktree 按新标准重来）；`ready_to_commit`／`committed` 一律拒。⛔ 用 `init` 重跑是错的——`init` 换的是卡集，会丢 `worktree` 字段（实测 `worktree already exists`）。这两条同时挡住 git hook 递归与重复调度。
14. **反馈不裁决**：`feedback_command` 只收建议，产物落 `evidence/feedback.md`，退出码不计 `ready`；跑完必须做二次 diff 扫描，worktree 内任何新写入判 `feedback_side_effect` 并阻断。
15. **并行只在 ready 之前**：同卡不可并行（`.lock` 单写者），异卡可并行（worktree／分支／任务目录各自独立）。并行入口是 `scripts/aurora_parallel.py`，它的产出只是「若干张卡各自跑完」，**不是**一个合并裁决；commit 仍然逐卡人工，⛔ 并行器不调 commit、不写 state。`git worktree add/remove` 由 `.aurora/git.lock` 串行化——那是唯一被共享的资源。
16. **成本读数有边界**：`meter` 可从网关日志回填 `receipt.cost_observed`；没有按调用回报用量的适配器，就不能把 `cost_ceiling` 说成运行中硬闸。总额读数和提供方计费规则都要留来源，未知成本不伪装成零。
17. **卡内自迭代（L0，2026-11-23 晚放宽）**：`max_attempts` 是真循环，且**评审与目标也在循环里**。第 1 次跑 `implement_command`，其后每次跑 `fix_command`（没给 `fix_command` 就只试一次，⛔ 不拿同一份代码空转）。每轮跑完 build＋test，**过了才跑评审与 `goal_check`**（测试就红时评审没意义，先省钱），然后判这一轮是否全绿；不全绿且还有剩余次数就进下一轮。逐轮记 `attempts[]`（attempt/stage/step/build/test/review/goal/ok，同时落 `receipt.attempts` 与 `result.md` 的 `Attempts: n/m`）。耗尽写 `reason: attempts_exhausted` ＋ `blocking_stage`（`tests_fail`／`reviews_vote`／`acceptance_vote`／`goal`／`violations`）后 `stuck`。⛔ 放宽的是「评审与目标能靠重试自愈」，不是「实现器挂了也算过」——`step` 非零退出仍判这轮红。
18. **分歧闸（L1）与评审席**：只有三种**可计算**情况升级——`flaky_evidence`（同一证据在 N 次内翻转，`flip_threshold` 默认 2；有 `fix_command` 时「先失败后通过」算自愈不算翻转）、`review_contradicts_tests`（测试全过但 review 没过）、`goal_contradicts_tests`。⛔ 不接受「模型觉得难」作为升级理由。升级后跑 `panel_commands`（2–3 席，最多 3，成本护栏），各席只输出 `verdict: pass|fail|split`；多席不一致或任一 split ⇒ `split`，落 `evidence/escalation.json`。**评审席有分歧检测权、没有通过权**：它不写 `state`、不进 `ready` 合取——`split` **不额外阻断**（卡本来就因评审没过而 stuck），只把诊断落 `evidence/escalation.json` 供人定夺，⛔ 不是通过。没配 `panel_commands` 时记 `no_panel`，不静默跳过。⚠️ 口径修正（2026-11-23 晚）：旧文档说「`split` 一律回到人手上，夜间等于该卡报废」，但代码里 `escalation` 从未进 `ready` 合取——真正让夜间报废的是「评审只在循环外跑一次」，已由规则 17 修掉。
19. **前置预检（花钱前拒）**：`run` 在**建 worktree 与跑实现器之前**先过 `preflight_refusals`——`implement`/`build`/`test` 缺失、`review_commands` 为空（`reviews_pass` 恒 False，`ready` 永不成立）一律拒，写 `reason: preflight_refused` 与 `refusals[]` 后 `stuck`。**`goal` 无 `goal_check` 不拒**（2026-11-23 晚放宽）：goal 本来就不进裁决，缺验证手段只记 `goal_without_check` 警告并按 `ignored_no_check` 处理，⛔ 不补判通过。`approval_policy: "none"` 是显式豁免，不再要求 `review_commands`（卡上若仍写了，记 `reviews_ignored` 警告且不执行）。**每条 refusal 必带一句 `fix:`**（缺么补什么、补哪个字段），`result.md` 逐条打印 `- fix：…`——拒绝要给出路，别只丢一句「不合格」。⛔ 不预判实现难不难、⛔ 不预判测试会不会失败；`max_attempts>1` 但无 `fix_command` 只记警告（实际仍在卡内只跑一次）。
20. **评审席串行＋盲评**：一次只开一席，出现 `verdict: split` 立即停（`panel_stop: split_found`），两席一致即停（`agreement`），两席互斥即停（`disagreement`）。后席只拿 `AURORA_PANEL_SEAT` 与同一份证据，⛔ 不拿前席 verdict 喂它（否则「席位数＝独立意见来源」是假的）。可选 `panel_budget`（秒）为整组预算，超了停并记 `panel_stop: budget_exhausted`。**只有单席或唯一一席 unknown ⇒ `verdict: panel_incomplete`**，⛔ 不把单席当合议、⛔ 不把 incomplete 当 settled。
21. **执行账本与被测指纹**：每条外部命令追加一行 `evidence/ledger.jsonl`（stage／command／exit／ok／timeout／elapsed／`source: live`／`counts_toward_ready`）；`receipt.fingerprint` 记 worktree 相对 HEAD 的改动＋未跟踪文件内容的 sha256 前缀——**这是被测内容指纹，⛔ 不是 commit hash**（实现器改的是未提交内容，同一 HEAD 会撞键）。账本只记事实，⛔ 不参与裁决。
22. **停因分级与人的答复（2026-11-23 加）**：停 `stuck` 不等于这活失败了。回执与 `task.json.evidence` 统一补两个字段：`resume_kind`（`fix_card`／`awaiting_budget`／`rework`／`awaiting_panel`／`unknown`）与 `waiting_on`（一句「在等谁做什么」）。分级**不改裁决**，只回答「续跑算不算合理」。人要给话就 `reply --task <id> --text "…"`：答复落 `.aurora/tasks/<id>/reply.json`（`from`／`text`／`at`），⛔ 不写 `tasks.json`（卡集仍是裁决正本）；`run --resume` 读到就注入 `$AURORA_REPLY` 给所有后续阶段，`loop.log` 记明来源（没答复则记「裸续跑」）。

## 并行

```bash
python3 scripts/aurora_parallel.py --repo . --jobs 2            # 全部 pending
python3 scripts/aurora_parallel.py --repo . --jobs 2 --tasks a,b
python3 scripts/aurora_parallel.py --repo . --jobs 2 --budget 3.0
```

- `--jobs` 默认 2、上限 4：并行放大的是「任务真的互不干扰」这一假设，不是算力。
- `--budget` 只做**上限之和**预检（所选卡 `cost_ceiling` 相加 > 预算即 `budget_refused` 拒启）。真实 token 计量本件不做；要真实计量，须让命令走一个能记账的网关，并把数字当旁证、⛔ 不进裁决。
- 同一 `resource_group` 的卡在并行器里**串行**（只在同一个并行器进程内有效；两个并行器同开，各持自己的锁，同组卡仍会并发）：真正的并发事故通常不是文件冲突，而是两个任务抢同一个端口、本地库或账号。
- 输出按卡加前缀（`[task-id] ...`），每卡另有 `loop.log`；末行汇总只读 `task.json` 的 state，不产生裁决。

## 外部网关接口（magpie 等）

本件不内化任何网关，只把阶段身份放进环境变量，交给命令侧自己决定：

| 变量 | 值 |
|---|---|
| `AURORA_TASK_ID` | 当前卡 id |
| `AURORA_STAGE` | `implement` / `build` / `test` / `review` / `goal` / `feedback` |
| `AURORA_MODEL_GROUP` | 卡上 `model_group`（未声明则不存在该变量） |

所以一条命令可以写成「按阶段选组」的形式，例如：

```bash
# implement 段用强模型组，review 段固定交给另一家族
[ "$AURORA_STAGE" = review ] && magpie claude group/review && claude -p "$TASK_PROMPT"
```

这样做的好处是**裁决独立从提示词约束升级成路由约束**：实现和审查不仅要求「不是一个代理」，还可以要求「不是同一个模型家族」。但这条仍由你自己保证——本件只看退出码。

⛔ 本件不 import magpie、不调它的 HTTP 接口、不代它做额度轮换：一旦内化，就从一个「可替换的容器」变成「绑死某个网关」，第 7 条区别（无供应商绑定）就没了。要真实成本计量，走「网关记账 + 本件只当旁证」的路，别让它直接改判 `ready`。

## 计量（opt-in）

~~并行/长跑时 `cost` 一律传 0，成本闸等于开着的~~ → **口径修正（2026-11-24）**：成本闸现在是**逐轮判**的——每轮开始前查账本累计花费，超了这轮就不启动（`blocked_reason=cost_ceiling`）。并行器不再传 `--cost 0`（那等于把未知写成 0），改为按卡自身上限挡；卡没写正数上限直接拒启。累计花费记在 `.aurora/tasks/<id>/ledger.json`，跨进程有效。想让「花了多少」有据可查，跑计量器：

```bash
python3 scripts/aurora.py meter --repo . --task <id> --log ~/.magpie/usage.jsonl
```

- 只认两样：日志里能对上 `--id-key`（默认 `task_id`）的行、行里有 `--cost-key`（默认 `cost`，也认 `usage.cost` 等常见名）。
- 产物：`evidence/meter.json`（按阶段拆分，观测来源记在 `meter.json.cost_source: gateway-log`）+ `receipt.cost_observed`。
- ⛔ 不写 `state`、不写 `ready`、不覆盖 `cost`，**也不改 `receipt.cost_source`**（那个字段说的是「裁决用成本从哪来」，一次旁证观测不该把它改写成 gateway-log）；超 `cost_ceiling` 只打印警告。理由：让外部服务的数字改判，等于把裁决权交出去。
- 没有 id 字段的日志行默认跳过；确实整份属于这张卡时才用 `--include-untagged`。
- 日志格式不固定，本件不猜：字段对不上就 `--cost-key usage.total_cost` 之类调，或先 `--dry-run` 看命中几条。

## 状态流转（一张卡怎么走完一夜）

```
 pending
    │  init --file <卡集.json>
    ▼
 planning ──── 预检不过 ────► stuck
    │                          reason: preflight_refused
    │                                  adapter_missing
    │                                  acceptance_commands_missing
    ▼
 ┌─ L0 卡内自迭代（最多 max_attempts 轮）─────────────────────────────┐
 │                                                                  │
 │   第 1 轮  implement_command                                      │
 │   第 2 轮起 fix_command        ← 没配 fix_command 就只有 1 次机会  │
 │        │                                                         │
 │        ▼                                                         │
 │   build ──► test              硬门：任一非零退出 ⇒ 本轮判红        │
 │        │                                                         │
 │        │ 都过了才往下（测试就红时评审没意义，先省钱）              │
 │        ▼                                                         │
 │   review 票决 ──► goal_check                                     │
 │        │                                                         │
 │        ▼                                                         │
 │   本轮全绿？                                                     │
 │     │                                                            │
 │     ├─ 是 ──────────────────────────────► 跳出循环                │
 │     │                                                            │
 │     └─ 否 ──► 还有剩余轮次？                                      │
 │                ├─ 是 ──► 下一轮（回到顶部）                       │
 │                └─ 否 ──► stuck                                   │
 │                          reason: attempts_exhausted              │
 │                          blocking_stage: tests_fail              │
 │                                          reviews_vote            │
 │                                          acceptance_vote         │
 │                                          goal                   │
 │                                          violations             │
 └──────────────────────────────────────────────────────────────────┘
    │
    ▼
 ready_to_commit ──► committed
    ▲                  ▲
    │                  │ commit --task <id> --yes
    │                  │ 必须在交互终端；非交互须 AURORA_MANUAL_COMMIT=1
    │                  │ ⛔ 无 push / merge / 部署入口
    │
    └── stuck ──► run --resume（复用 worktree；能跳实现器就跳）
                  ├─ 验收标准改过 ⇒ 自动按新标准重来
                  ├─ 加了 --rework ⇒ 强制丢弃旧 worktree
                  └─ 人给了答复 ⇒ 注入 $AURORA_REPLY
```

**L1 分歧闸**（旁路诊断，不进裁决）：只在三种**可计算**情况下触发——`flaky_evidence`（同一证据 N 次内翻转）、`review_contradicts_tests`（测试全过但 review 没过）、`goal_contradicts_tests`。触发后串行跑 `panel_commands`（2–3 席），结果落 `evidence/escalation.json`。**评审席有分歧检测权、没有通过权**：它不写 `state`、不进 `ready` 合取，`split` 不额外阻断（卡本来就因评审没过而 stuck），只把诊断留给人。

**停 `stuck` 不等于失败。** 回执里有 `resume_kind`（`fix_card`／`awaiting_budget`／`rework`／`awaiting_panel`／`unknown`）和 `waiting_on`（在等谁做什么），回答「续跑算不算合理」。

`cancelled` 可从任意状态进入。

状态存于任务目录：

```text
.aurora/tasks/<task-id>/task.json
.aurora/tasks/<task-id>/evidence/receipt.json
.aurora/tasks/<task-id>/evidence/result.md
.aurora/tasks/<task-id>/evidence/feedback.md      # 只在配了 feedback_command 时出现
.aurora/tasks/<task-id>/alternative_route.md
.aurora/tasks/<task-id>/.lock                     # run 单写者锁
.aurora/tasks/<task-id>/loop.log
```

`task.json` 是状态真源，日志和报告只能说明，不可反向改判任务状态。`evidence/feedback.md` 同样是**说明性证据**，⛔ 不得被当作裁决输入。

`alternative_route.md` 是实现器提「更省事的路线」的唯一落点，**写在任务目录、不写 worktree**（写进 worktree 会被 `changed_paths` 判 `outside_allowlist` 直接阻断）。它只作论据：⛔ 不改 `acceptance`／`goal_check`，⛔ 不进裁决。

## 任务卡格式

最小可用的一张卡（跑得起来，八条必填全在）：

```json
{
  "id": "search-pagination",
  "description": "为 GET /api/search 增加分页。",
  "acceptance": ["page=2 返回第二页且包含稳定 next_page"],
  "allowed_paths": ["src/search/", "tests/search/"],
  "protected_paths": [".env", "secrets/"],
  "implement_command": "python3 scripts/implement-placeholder.py",
  "build_command": "python3 -m compileall src",
  "test_command": "python3 -m unittest discover tests",
  "review_commands": ["python3 scripts/review.py"],
  "max_attempts": 3,
  "timeout_seconds": 1800,
  "cost_ceiling": 10.0
}
```

`fix_command`、`goal_check`、`panel_commands`、`approval_policy` 这些是可选的，按需加。全部字段、默认值、容易踩的坑见[任务卡字段速查](#任务卡字段速查)。

### 任务卡字段速查

**必填**（缺一个 `validate_task` 直接拒）：

| 字段 | 作用 |
|---|---|
| `id` | 卡名，`run --task <id>` 用它 |
| `description` | 这件事是什么 |
| `acceptance` | 验收条目（**必须是列表**，字符串会被拒） |
| `allowed_paths` | 白名单，改到外面就判 `outside_allowlist` |
| `protected_paths` | 保护路径，碰了就判 `protected_path` |
| `max_attempts` | 最多试几轮，L0 循环的上限 |
| `timeout_seconds` | 单条命令的超时 |
| `cost_ceiling` | 成本上限 |

**执行命令**（外部执行器，本件只看退出码，不假设是哪个模型或供应商）：

| 字段 | 作用 |
|---|---|
| `implement_command` | 第 1 轮跑。没配 ⇒ 记 `adapter_missing` 后停，⛔ 不会输出 PASS |
| `fix_command` | 第 2 轮起接手修错。没配 ⇒ 只有 1 次机会 |
| `build_command` | 硬门，非零退出本轮判红 |
| `test_command` | 硬门，同上 |
| `review_commands` | 评审命令列表，各自退出码都要过（`legacy_all` 下） |
| `goal_check` | 目标验证，review 之后跑，进 `ready` 合取 |

**可选调参**：

| 字段 | 默认 | 作用 |
|---|---|---|
| `approval_policy` | `legacy_all` | `legacy_all` 全部评审都要过／`majority` 2–3 席票决／`none` **显式豁免**（不需要独立评审，退化为单模型连续尝试；回执记 `review_waived: true`，commit 仍要人工签字） |
| `goal` | — | 只作人可读的终局描述，⛔ 不进裁决 |
| `panel_commands` | — | 分歧闸升级后跑的评审席，**最多 3 席，超了直接拒** |
| `flip_threshold` | `2` | ≥1，同一证据翻转多少次算 flaky |
| `panel_budget` | — | ≥1 秒，评审席整组墙钟预算，超了记 `panel_incomplete` |
| `feedback_command` | — | 只收建议，见下 |
| `total_timeout_seconds` | — | 整卡总时限，跨轮次累计 |
| `model_group` | — | 只作为 `$AURORA_MODEL_GROUP` 传给命令，本件不解释其含义（给网关/路由层的接口位） |
| `reviewer_ids` | — | 评审身份声明，与 `review_commands` 一一对应，配合 `majority` 用 |
| `reviewer_models` | — | 每席的 `{provider, model}` 二元组，与 `reviewer_ids` 一一对应。与 `sailor_model` 完全相同的那票**作废**（同源自评不算独立评审） |
| `sailor_model` | — | 实现器的 `{provider, model}`。缺它或 `reviewer_models` ⇒ 身份校验跳过，回执记 `identity_check: skipped_no_model_declared` |
| `require_model_selfreport` | `false` | 置 `true` 时要求评审产物首行写 `MODEL=<provider/model>`，不符或缺失该票作废。⚠️ **自报是弱证据**（模型自己写的，可以撒谎），只拦「换模型」事故，⛔ 不是强身份证明 |

**四个容易踩的坑**：

1. **`allowed_paths` 指向的目录必须在仓库里真实存在**。git 不跟踪空目录，worktree 里就不会有它，实现器往里写会直接失败（`step=1`，`blocking=tests_fail`）。新建目录时先种一个文件（哪怕是 `.gitkeep`）再提交。
2. **`goal` 不给 `goal_check`** ⇒ 记 `ignored_no_check` 警告，按「没声明」处理（2026-11-23 晚放宽：不再停 `stuck`，⛔ 也不补判通过）。两字段都没有 ⇒ 旧卡兼容路径，照常只按 build/test/review 判，`dry-run` 会打印提示。
3. **`goal_check` 写成 `echo 0` 一样能过**——脚本只认退出码。这条**不防作弊，只把作弊从「无声」变「可审计」**。要求它验用户可见结果（真实接口返回、真实文件产物），⛔ 不验实现内部步骤。
4. **`clean` 遇到脏 worktree 不会删**（2026-11-24 加）。worktree 里有未提交改动时，`clean` 打印文件清单、退出码 **10**、worktree 与分支原样保留。`--force` 单独不够——必须在交互终端里输入 `yes` 才回收；非交互（stdin 不是 tty）一律不动盘。想保住改动就先 `git -C <worktree> stash` 或 commit。这条防的是「早上 clean 一下，昨天的半成品没了」。
5. **`feedback_command` 写成会改代码的脚本＝自伤**。它在 review 之后单独跑，耗 `timeout_seconds`，产物只落 `evidence/feedback.md`；退出码**不计** `ready`、不驱动任何状态转移。跑完立刻做二次 diff 扫描，worktree 内出现任何新写入即记 `feedback_side_effect` ⇒ 阻断 `ready_to_commit`、反馈标 `adopted: false`。

## 三方证据

成功需要三类证据分别成立：

| 证据 | 来源 | 判定 |
|---|---|---|
| diff 范围 | git 状态与白名单 | 是否只改允许路径，是否碰保护路径 |
| 测试证据 | build/test 命令的 exit 与输出摘要 | 是否真的运行且通过 |
| 审查证据 | review_commands 的退出码 | 是否有独立审查方通过 |
| 目标证据（可选） | `goal_check` 的退出码与输出摘要 | 目标是否达成；声明了 goal 却缺这条＝失败 |

任一证据缺席、模糊或失败，都不能进入 `ready_to_commit`。**PASS 不得补偿 FAIL**：测试通过不能抵消目标未达成，反之亦然。`feedback_command` 与 `evidence/feedback.md` **不在此表**——它们是说明，不是证据。

## 任务卡怎么写（六问自检）

写卡之前先自答这六问，⛔ 不要另建第二套校验器（`validate_task` 只守字段齐备与类型）：

1. **步骤**：这件事人来做，第一步到第几步？
2. **要留意的地方**：哪些坑你会不假思索地避开？（这些正是 agent 不知道的）
3. **用到的工具**：需要哪些应用、命令、数据源？
4. **怎么检查**：做对了怎么看出来？对不上时信哪个？
5. **信息从哪来**：输入从哪个系统、哪个字段来？
6. **反馈从哪来**：出问题谁会发现、从哪条记录发现？

答不全不阻断执行（旧卡兼容），但缺项的地方就是 `goal_check` 该补的地方。答得好的产物写进 `description` 与 `goal`，⛔ 不落 `brief.md` 这类第二真源。

**判断类样例（`judgment_cases`）**：本件不设顶层字段。需要判例时，把它写进 `review_commands` 所用的 fixture 里（由命令消费），`aurora.py` 仍只按退出码判定——⛔ 不引入自然语言裁决层，否则离线自检无法机械验证。

## 成本与不可逆动作

脚本硬核：

- 超过 `cost_ceiling`立即停，不再启动下一轮。
- 超过 `timeout_seconds`立即终止当前子进程。
- 超过 `max_attempts`进入 `stuck`。
- commit 不可隐式发生；必须显式 `--yes`，且在交互终端（非交互须 `AURORA_MANUAL_COMMIT=1`）。
- 无 push、merge、生产部署入口。
- 只在临时 worktree 上运行外部命令。
- 同一 task 单写者（`flock`）；只有 `pending` 能进 `run`。

不可逆工作不能交给默认无人值守路径。只有人实际把选择落成参数时才允许提交。

## 立意边界

天明渡Aurora 是**受控工程任务的可恢复长程执行工位**，不是自主编码代理。执行可无人值守，放行须有可审计的多方判据：默认不合并、默认不推送、不自行扩大权限或预算；预算、尝试数、票数三项任一越线即停在原地等人，而不是自行降级绕过。

## 能力边界

worktree 白名单是**约定层约束**，不是 OS 级沙箱。它只限定命令的起始工作目录，不能阻止被执行的命令访问、修改或删除 worktree 之外的文件。本 skill 不宣称具备文件系统隔离能力；需要隔离请使用 VM / 容器 / 系统级沙箱。

## 门面与命名

- 机器名：`aurora-crossing`
- 正名：`天明渡Aurora`
- 附属标签：`工程续航`
- 拉丁槽：`Aurora` 是拉丁语黎明真词；本件只用词义旁证，不声明完整拉丁化功能名。

名字取「夜航抵岸」这一意象：`Aurora` 是拉丁语黎明真词，只作检索锚与黎明旁证，不宣称是「天明渡」的完整拉丁译名，也不含「渡」「工件」「工程循环」之义。中文意象只落在本件的状态机与交付边界，不外推到船运史。

## 验收

```bash
python3 scripts/selftest.py
python3 scripts/aurora.py --help
```

离线自检必须覆盖：worktree 约束、白名单、保护路径、成本上限、超时、禁止隐式 commit、未验证测试不得通过、清理可逆性、`goal_check` 通过／失败／缺失三种走向、状态门与单写者锁、反馈副作用阻断、**并行（异卡同跑／真并发重叠／同卡互斥／预算预检）**、**首次接入（干跑不落盘／落地写卡／重跑不覆盖用户卡）**、**单入口透传与计量**、**L0 自愈／attempts 耗尽／resume 复用 worktree／评审席检出 split 但不放行／无 panel 记 no_panel**、**前置预检（goal 缺 check／review 为空提前拒）**、**串行席（两席一致即停／单席记 incomplete／预算切席）**、**账本与指纹**、**首航问话（角色映射／缺船长拒／草卡不污染 tasks.json／草卡缺口点名／非交互不许产半张卡）**、**停因分级（预检 fix 字段／attempts 耗尽归 rework／答复落盘并在 resume 注入 `$AURORA_REPLY`／日志记答复来源）**、**放宽（评审挂掉能在卡内自愈／`approval_policy=none` 记豁免／resume 遇验收标准变更拒跑／`--rework` 丢弃旧 worktree 重来）**（用例数见 `python3 scripts/selftest.py` 的 `SUMMARY` 输出）。

> 自检里的外部命令一律 `shlex.quote(sys.executable)`：应用包内的 python 路径带空格，不 quote 会被 `/bin/sh` 截在第一个空格上，整条用例变成 exit 127 的假失败（本次踩过）。

## 放宽档（2026-11-23 晚）

原来的设计是「宁可跑得慢、跑得烦，也绝不翻车」。对大型重构是美德，对「挂机过夜跑个小活」是劝退。
这一轮只放宽**判断体验**，不动**不可逆边界**：

| 以前 | 现在 | 边界有没有松 |
|---|---|---|
| 评审／目标只在循环外跑一次，挂一次就 `stuck` | 每轮都跑，能靠 `fix_command` 自愈，`max_attempts` 真用满 | 没松：`step` 非零退出仍判红 |
| `goal` 缺 `goal_check` ⇒ 预检拒整卡 | 记 `ignored_no_check` 警告，按「没声明」处理 | 没松：⛔ 不补判通过 |
| 必须有 `review_commands`，否则预检拒 | `approval_policy: "none"` 显式豁免，退化为单模型连续尝试 | 没松：回执记 `review_waived`，commit 仍要人工签字 |
| 改了验收标准再 `resume` 会拿旧代码验新标准 | 比 `acceptance_fingerprint`，变了就拒跑；`--rework` 明确重来 | 更紧了 |
| 评审挂掉直接 `attempts_exhausted` 返回，无诊断 | 停卡前也跑分歧闸，`escalation.json` 一定落盘 | 只加诊断 |

⛔ 没动的：worktree 约束、白名单与保护路径、`cost_ceiling`、`timeout_seconds`、单写者 `flock`、`pending` 状态门、
commit 必须交互终端（`AURORA_MANUAL_COMMIT=1`）、无 push／merge／部署入口、指纹对账。

## DX 档（2026-11-24）

上一档解决「能不能跑完」，这一档解决「第一次用会不会撞墙」。七条全是对着实测出来的新手坑改的，
⛔ 不动任何裁决逻辑。

| 以前的坑 | 现在 |
|---|---|
| `tasks.example.json` 里 `implement_command`／`build_command`／`test_command` 全是 `null`，照抄第一次就被预检拒 | 换成能直接跑到 `ready_to_commit` 的演示卡，卡里注明「这是演示」 |
| `aurora.py`／`selftest.py` 裸 `import fcntl`，Windows 上连 `--help` 都跑不出来 | 新增 `scripts/filelock.py`：POSIX 走 `fcntl.flock`，Windows 走 `msvcrt.locking`，零依赖 |
| `status` 把 `task.json` 原样 dump，几十行字段 | 默认人读摘要（跑到哪／卡在哪／下一步敲什么），`--json` 才吐原始 |
| 没有 `--json`，退出码只有 0/2/3 | 全局与子命令都认 `--json`；退出码细分见下表 |
| `task not found` 就四个字 | `AuroraError` 自带 `fix`：打错 id 列出可选 id，没 init 指向 init |
| 标准改过要人记着补 `--rework` | `--resume` 自己判断，标准变了自动重来；`--rework` 降级为「强制重来」 |
| `setup.py` 20 个参数平铺，航海隐喻与真名混着 | 分三组（常用／进阶／三个角色），真名做主名、航海名做别名 |
| 每次都要敲 `python3 /长/路径/aurora.py --repo .` | `sh scripts/install-cli.sh` 装全局 `aurora`，之后 `aurora status` |
| 没有 `--version`，不知道自己装的哪版 | `aurora --version` |
| `status` 必须给 `--task`，想知道有几张卡得先 `ls` | 不给 `--task` 就列出所有卡的一行摘要 |
| resume 一律重跑实现器，评审挂了也再烧一遍模型 | 上一轮实现/build/test 都过、只卡评审时跳过实现器；worktree 被改过就不跳 |
| commit 前想看改动得自己 `cd` 进 worktree 再 `git diff` | `diff --task <id>`，`--patch` 看完整 diff |
| 日志只有「时间戳 中文」，耗时和重试得人肉算 | `loop.jsonl` 每行一条 JSON，attempt 事件带各阶段耗时；`loop.log` 格式不变 |

### 退出码

| 码 | 含义 |
|---|---|
| `0` | 成功（`ready_to_commit`／`committed`／查询类命令正常返回） |
| `2` | 通用失败（未细分的错误） |
| `3` | 需人工签字（`commit` 缺 `--yes` 或非交互终端） |
| `4` | 预检拒（卡本身不成立，还没花钱） |
| `5` | 重试用尽（测试红／评审红／目标未达成） |
| `6` | 越界（改动越过 `allowed_paths`／`protected_paths`） |
| `7` | 并发冲突（同一张卡已有 run 在跑） |
| `8` | 状态门拒（当前状态不允许这个动作） |
| `9` | 验收标准变更（`--resume` 时标准被改过） |

⛔ 没动的：worktree 约束、白名单与保护路径、`cost_ceiling`、单写者锁语义、`pending` 状态门、
commit 必须交互终端、无 push／merge／部署入口、指纹对账。实现器非零退出仍判红。

## 诚实缺口（2026-11-23）

- `goal_check` 只认退出码，写成 `echo 0` 仍能过——本件不防作弊，只把作弊留痕到 `receipt.json` 供人审计。
- 触发层（cron／git hook）**仍未接**，但前置件已齐：`flock` 单写者、`pending` 状态门、commit 交互终端门。⇒ 现在可以接「只调 `run`/`status`/`dry-run`」的触发器；⛔ 触发器不得持有 `AURORA_MANUAL_COMMIT=1`。
- ~~`resume` 无条件复用旧 worktree，改了验收标准再 resume 会拿旧代码验新标准~~ → **已修（2026-11-23 晚，2026-11-24 再调）**：`resume` 比 `acceptance_fingerprint`（acceptance＋goal＋goal_check 的 sha256 前缀）。标准变了不再拒跑，而是**自动**丢弃旧 worktree 与分支、按新标准从头实现，并在日志里说明原因；`--rework` 保留为「标准没变但我想强制重来」。
- `feedback_command` 已实现，但「只读」仍是约定：脚本只能在跑完后查出 side effect 并阻断，⛔ 无法事前阻止反馈命令改文件。
- **并行只保证「互不写同一个 worktree」，不保证互不干扰**：抢端口、抢本地库、抢账号这些由你声明的 `resource_group` 兜，而声明是人工的——漏标就是事故。
- `--budget` 仍是**上限之和预检**，不是真实计量；真实 token 成本本件测不到，只能读实现器自报的花费行。**但闸已不是开着的**（2026-11-24 修）：`cost_ceiling` 逐轮判、累计花费跨进程记在 `ledger.json`；并行器按卡自身上限挡，卡无上限拒启。残留缺口是「自报可以撒谎」——所以它是预算闸，不是审计。
- **L1 的 `flaky_evidence` 判据仍然粗**：只比同一命令在 N 次内的 pass/fail 翻转索引，分不清「真不稳定」和「依赖外部随机资源（端口／时间／网络）」。误升级的代价是多跑一次评审席（≤3 席），不是误放行——所以宁可误升级。
- **评审席只检测、不裁决**，这是刻意设计。~~`split` 一律回到人手上，夜间无人值守时等于这张卡当轮报废~~ → **口径修正（2026-11-23 晚）**：`escalation` 从未进 `ready` 合取，`split` 不额外阻断；真正让夜间报废的是「评审只在循环外跑一次」，已随规则 17 修掉（评审与目标现在每轮都跑，能靠 `fix_command` 自愈）。L2（深度 1、每卡 ≤2 路并行分叉、最后给人选）仍未实现。
- **缓存（T1）仍未实现**：账本里 `source` 恒为 `live`，`cached` 只是预留字段。三席外部评审一致判「缓存键不完整＝旧 PASS 冒充新 PASS」，故本轮只把账本与指纹（它的前置件）做上。
- **串行席的「盲」是信息流通的约定，不是代码强制**：本件只做到不把前席 verdict 拼进后席的 env／文件；若卡上命令自己读 `escalation.json` 或前席写下的文件，仍会被带偏。`escalation.json` 在 panel 之后才落盘，算一道兜底。
- **指纹的覆盖边界**：未跟踪文件只读 ≤512 KB 的正文，超过的文件只记文件名——大二进制或超大生成物不会进指纹，同一 HEAD 下换掉它们不会被发现。
- `judgment_cases` 不设顶层字段；`expected` 若进版本库，worktree 从 HEAD 检出时实现器读得到（答案键污染）。

