---
name: 天明渡Aurora
description: "受控的工程长程执行：在隔离 worktree 和临时分支里执行明确任务，按验收标准编译、测试、修复和独立复核，到预算或审查门未通过就停，默认只提交、不合并、不推送。当用户说夜间执行任务、无人值守写代码、跨会话续跑工程任务、或要把实现交给明确预算与证据闸时使用。机器名 aurora-crossing；旧触发名 long-running-coding-loop、overnight-coding-loop 仅作兼容检索。"
agent_created: true
metadata:
  vaccineOrigin: local
  label: 工程续航
---

# 天明渡Aurora · 工程续航

**一句话定位**：夜里把工程任务送进受控航次，天明只交一份可核验的结果。

天明渡不是更强的编程模型。它是一个可恢复的执行器：

```text
任务卡
  -> 隔离 worktree
  -> 实现或修复
  -> 编译与测试
  -> 独立审查
  -> 临时分支 commit
  -> 人工合并门
```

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

## 首次接入

第一次进一个仓库，跑 `setup.py`，不要先手抄 `tasks.example.json`。五段：体检（python/git/仓库/是否已接入）→ 采集（allowed/protected/实现命令）→ 探测（工作区、worktree 可写、离线自检）→ 落地（写 `.aurora/tasks.json` 与 `.aurora/FIRST_RUN.md`）→ 下一步（几条可直接粘的命令）。

- 一张 **`hello-aurora` 演示卡**会真的跑完一次航次（写文件→build→test→review→goal_check），让你先看见 `ready_to_commit` 长什么样，再上真卡。
- **取值只走命名参数**（`--from`／`--implement`／`--allow`／`--protect`／`--jobs`），不靠「按顺序喂答案」——插一问就静默错位。`--yes` 完全不提问；非 TTY 自动等同 `--yes` 并明说一句。
- `--dry-run` 的闸在**真正写文件那一层**，并打印「0 → N」的卡数计数验收；干跑不建目录、不写卡。
- 重复接入默认拒（exit 3）；`--force` 才重写，且**保留你自己加的卡**（只替换同名卡），旧卡集先备份成 `.aurora/tasks.json.bak-<时间戳>`。
- ⛔ 向导不收集凭据、不写 token、不跑你的实现命令。
- **首航问话（`--interview`）**：按「水手／船长／大副／二副」四题把角色翻成卡字段，产出草卡 `.aurora/first-sail.json`（⛔ 不直接塞进 `tasks.json`，因为 build/test/acceptance 还要你改）。问话脚本与判据见 [references/首航问话.md](references/首航问话.md)。**铁律：只有船长进 `review_commands`（有通过权），大副二副只进 `panel_commands`（无通过权）**——三席全塞进 review 会让每张卡都要求三方全过，更慢更贵且不等于更可靠。角色是「一条命令」，不是模型名；`model_group` 只是透传给网关的标签。缺船长直接报错（否则 `reviews_pass` 恒 False）。`--yes`／非 TTY 下表不出必填题，此时点名缺哪个命名参数、⛔ 不产半张卡；草卡落地时用 `stub_gaps()` 把还缺几格当场点出来。填完船长要拿一个必然失败的实现试跑一次，确认它会给出非 0——恒 0 的船长让整道闸变装饰。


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

- `禅院塔Zojuta`：通用工程经验的判据正本。
- `大观亭Duconspectia`：库级巡检、评估和批量优化编排。
- `太玉洞Tagnodon`：skill 写作、交付和疫苗判据。
- `灯盏糕Danzaghe`：skill 外发打包。

## 一次航次的硬规则

1. 每个任务必须有：
   - `id`
   - `description`
   - `acceptance`
   - `allowed_paths`
   - `protected_paths`
   - `max_attempts`
   - `timeout_seconds`
   - `cost_ceiling`
2. 实现、测试、审查不能互相当裁决者。
3. 测试代理只能改允许的测试证据；实现代理不能把任务改成 `done`。
4. 工作在临时 git worktree 和临时分支里。
5. 源工作区不合并；不运行 `git add -A`。
6. 默认不提交、不合并、不推送。
7. 只有显式 `--yes` 的 commit 命令能提交，**且必须在交互终端**；非交互调用须 `AURORA_MANUAL_COMMIT=1`（人工当次签字）。
8. 达到预算、超时、重试上限或审查未通过时停在 `stuck`。
9. 临时 worktree 和分支完成后必须清理；commit 可保留在临时分支。
10. 证据不足时不补判为通过。
11. **真值表**：任一必需证据失败即 `stuck`；**PASS 不得补偿 FAIL**；缺证据等同失败（含「声明了 `goal` 却没给 `goal_check`」）。裁决只由 `run_task` 的固定代码路径产生，报告与日志不得反向改判。
12. **任务卡只读主仓库副本**：`load_tasks` 每次从 `.aurora/tasks.json` 加载，worktree 内的任务卡副本不参与裁决——实现器改 worktree 副本无效。⛔ 不另造「不可变 acceptance」机制。
13. **单写者**：同一 task 同时只允许一个 `run`（`.aurora/tasks/<id>/.lock` 上 `flock`，拿不到即退，不改状态）。**状态门**：只有 `pending` 能进 `run`；`stuck` 只能用 `run --resume` 续跑（复用原 worktree 与已写代码）；`ready_to_commit`／`committed` 一律拒。⛔ 用 `init` 重跑是错的——`init` 换的是卡集，会丢 `worktree` 字段（实测 `worktree already exists`）。这两条同时挡住 git hook 递归与重复调度。
14. **反馈不裁决**：`feedback_command` 只收建议，产物落 `evidence/feedback.md`，退出码不计 `ready`；跑完必须做二次 diff 扫描，worktree 内任何新写入判 `feedback_side_effect` 并阻断。
15. **并行只在 ready 之前**：同卡不可并行（`.lock` 单写者），异卡可并行（worktree／分支／任务目录各自独立）。并行入口是 `scripts/aurora_parallel.py`，它的产出只是「若干张卡各自跑完」，**不是**一个合并裁决；commit 仍然逐卡人工，⛔ 并行器不调 commit、不写 state。`git worktree add/remove` 由 `.aurora/git.lock` 串行化——那是唯一被共享的资源。
16. **观测成本不裁决**：`meter` 只把网关日志算成 `receipt.cost_observed`（`cost_source=gateway-log`），⛔ 不改 `state`／`ready`／`cost`。超上限只警告，由人定夺。
17. **卡内自迭代（L0）**：`max_attempts` 是真循环，不是装饰。第 1 次跑 `implement_command`，其后每次跑 `fix_command`（没给 `fix_command` 就只试一次，⛔ 不拿同一份代码空转）。每轮重跑 build＋test，逐轮记 `attempts[]`（attempt/stage/step/build/test/ok，同时落 `receipt.attempts` 与 `result.md` 的 `Attempts: n/m`）。耗尽写 `reason: attempts_exhausted` 后 `stuck`。
18. **分歧闸（L1）与评审席**：只有三种**可计算**情况升级——`flaky_evidence`（同一证据在 N 次内翻转，`flip_threshold` 默认 2；有 `fix_command` 时「先失败后通过」算自愈不算翻转）、`review_contradicts_tests`（测试全过但 review 没过）、`goal_contradicts_tests`。⛔ 不接受「模型觉得难」作为升级理由。升级后跑 `panel_commands`（2–3 席，最多 3，成本护栏），各席只输出 `verdict: pass|fail|split`；多席不一致或任一 split ⇒ `split`，落 `evidence/escalation.json`。**评审席有分歧检测权、没有通过权**：它不写 `state`、不进 `ready` 合取——`split` 只把卡停在 `stuck` 等人定夺，⛔ 不是通过。没配 `panel_commands` 时记 `no_panel`，不静默跳过。
19. **前置预检（花钱前拒）**：`run` 在**建 worktree 与跑实现器之前**先过 `preflight_refusals`——`implement`/`build`/`test` 缺失、`review_commands` 为空（`reviews_pass` 恒 False，`ready` 永不成立）、`goal` 无 `goal_check`（必然 `missing_check`）一律拒，写 `reason: preflight_refused` 与 `refusals[]` 后 `stuck`。⛔ 不预判实现难不难、⛔ 不预判测试会不会失败；`max_attempts>1` 但无 `fix_command` 只记警告（实际仍在卡内只跑一次）。
20. **评审席串行＋盲评**：一次只开一席，出现 `verdict: split` 立即停（`panel_stop: split_found`），两席一致即停（`agreement`），两席互斥即停（`disagreement`）。后席只拿 `AURORA_PANEL_SEAT` 与同一份证据，⛔ 不拿前席 verdict 喂它（否则「席位数＝独立意见来源」是假的）。可选 `panel_budget`（秒）为整组预算，超了停并记 `panel_stop: budget_exhausted`。**只有单席或唯一一席 unknown ⇒ `verdict: panel_incomplete`**，⛔ 不把单席当合议、⛔ 不把 incomplete 当 settled。
21. **执行账本与被测指纹**：每条外部命令追加一行 `evidence/ledger.jsonl`（stage／command／exit／ok／timeout／elapsed／`source: live`／`counts_toward_ready`）；`receipt.fingerprint` 记 worktree 相对 HEAD 的改动＋未跟踪文件内容的 sha256 前缀——**这是被测内容指纹，⛔ 不是 commit hash**（实现器改的是未提交内容，同一 HEAD 会撞键）。账本只记事实，⛔ 不参与裁决。

## 并行

```bash
python3 scripts/aurora_parallel.py --repo . --jobs 2            # 全部 pending
python3 scripts/aurora_parallel.py --repo . --jobs 2 --tasks a,b
python3 scripts/aurora_parallel.py --repo . --jobs 2 --budget 3.0
```

- `--jobs` 默认 2、上限 4：并行放大的是「任务真的互不干扰」这一假设，不是算力。
- `--budget` 只做**上限之和**预检（所选卡 `cost_ceiling` 相加 > 预算即 `budget_refused` 拒启）。真实 token 计量本件不做；要真实计量，须让命令走一个能记账的网关，并把数字当旁证、⛔ 不进裁决。
- 同一 `resource_group` 的卡在并行器里**串行**：真正的并发事故通常不是文件冲突，而是两个任务抢同一个端口、本地库或账号。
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

并行/长跑时 `cost` 一律传 0，成本闸等于开着的——这是已知缺口。想让「花了多少」有据可查，就跑计量器：

```bash
python3 scripts/aurora.py meter --repo . --task <id> --log ~/.magpie/usage.jsonl
```

- 只认两样：日志里能对上 `--id-key`（默认 `task_id`）的行、行里有 `--cost-key`（默认 `cost`，也认 `usage.cost` 等常见名）。
- 产物：`evidence/meter.json`（按阶段拆分）+ `receipt.cost_observed` + `cost_source: gateway-log`。
- ⛔ 不写 `state`、不写 `ready`、不覆盖 `cost`；超 `cost_ceiling` 只打印警告。理由：让外部服务的数字改判，等于把裁决权交出去。
- 没有 id 字段的日志行默认跳过；确实整份属于这张卡时才用 `--include-untagged`。
- 日志格式不固定，本件不猜：字段对不上就 `--cost-key usage.total_cost` 之类调，或先 `--dry-run` 看命中几条。

## 状态

```text
pending -> planning -> implementing -> testing -> fixing
         -> reviewing -> ready_to_commit -> committed
pending/implementing/testing/reviewing/fixing -> stuck
any state -> cancelled
```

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

```json
{
  "id": "search-pagination",
  "description": "为 GET /api/search 增加分页。",
  "acceptance": [
    "page=2 返回第二页且包含稳定 next_page",
    "超出最后一页返回空列表"
  ],
  "allowed_paths": ["src/search/", "tests/search/"],
  "protected_paths": [".env", "secrets/", "package-lock.json"],
  "goal": "分页上线后，列表页不再一次拉全量，第二次点击拿到第二页。",
  "goal_check": "python3 scripts/check_goal_pagination.py",
  "implement_command": "python3 scripts/implement-placeholder.py",
  "build_command": "python3 -m compileall src",
  "test_command": "python3 -m unittest discover tests",
  "review_commands": [],
  "fix_command": "python3 scripts/fix-placeholder.py",
  "panel_commands": ["oc minimax/minimax-m3", "oc spark/loomy156-x2.6"],
  "flip_threshold": 2,
  "max_attempts": 5,
  "timeout_seconds": 1800,
  "cost_ceiling": 10.0
}
```

`model_group`（可选）只作为环境变量 `$AURORA_MODEL_GROUP` 传给命令，本件不解释它的含义——这是给 magpie 这类网关/路由层的接口位，不是本件的判据。

`implement_command` 和 `test_command` 是由调用方配置的外部执行器，不由 skill 假设成某个模型或供应商。

**四个新字段（2026-11-23 加，均可选）**：`fix_command`（第 2 轮起接手的修错执行器，没给就只有 1 次机会）、`panel_commands`（分歧闸升级后跑的评审席，**最多 3 席，超了 `validate_task` 直接拒**）、`flip_threshold`（≥1，同一证据翻转多少次算 flaky，默认 2）、`panel_budget`（≥1 秒，评审席整组墙钟预算，超了记 `panel_incomplete`）。它们都是外部命令，本件不解释其语义。

未配置外部实现器时，`run`只会做一次真实环境检查并记录 `adapter_missing`，不会输出 PASS。

**`goal` / `goal_check`（可选，2026-11-23 加）**：`goal` 只作人可读的终局描述，⛔ 不进裁决；裁决只认 `goal_check` 这条外部命令的退出码，它在 review 之后跑、进 `ready` 合取，退出码与输出摘要写进 `receipt.json`（留证供人审计）。声明了 `goal` 却没给 `goal_check` ⇒ `missing_check` ⇒ 停 `stuck`；两字段都没有 ⇒ 旧卡兼容路径，照常只按 build/test/review 判，`dry-run` 会打印提示。

⚠️ `goal_check` 写成 `echo 0` 一样能过——脚本只认退出码。这条改造**不防作弊，只把作弊从「无声」变「可审计」**。要求 `goal_check` 验证用户可见结果（真实接口返回、真实文件产物），⛔ 不验实现内部步骤。

**`feedback_command`（可选，2026-11-23 加）**：在 review 之后单独跑，耗 `timeout_seconds`，产物只落 `evidence/feedback.md`；退出码**不计** `ready`、不驱动任何状态转移。跑完立刻做二次 diff 扫描，worktree 内出现任何新写入即记 `feedback_side_effect` ⇒ 阻断 `ready_to_commit`、反馈标 `adopted: false`。反馈命令本身写成会改代码的脚本＝自伤，不是被允许的用法。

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

## 门面与命名

- 机器名：`aurora-crossing`
- 正名：`天明渡Aurora`
- 附属标签：`工程续航`
- 拉丁槽：`Aurora` 是拉丁语黎明真词；本件只用词义旁证，不声明完整拉丁化功能名。

名字、意象落位和诚实缺口见
[references/naming.md](references/naming.md)。

## 验收

```bash
python3 scripts/selftest.py
python3 scripts/aurora.py --help
```

离线自检必须覆盖：worktree 隔离、白名单、保护路径、成本上限、超时、禁止隐式 commit、未验证测试不得通过、清理可逆性、`goal_check` 通过／失败／缺失三种走向、状态门与单写者锁、反馈副作用阻断、**并行（异卡同跑／真并发重叠／同卡互斥／预算预检）**、**首次接入（干跑不落盘／落地写卡／重跑不覆盖用户卡）**、**单入口透传与计量**、**L0 自愈／attempts 耗尽／resume 复用 worktree／评审席检出 split 但不放行／无 panel 记 no_panel**、**前置预检（goal 缺 check／review 为空提前拒）**、**串行席（两席一致即停／单席记 incomplete／预算切席）**、**账本与指纹**、**首航问话（角色映射／缺船长拒／草卡不污染 tasks.json／草卡缺口点名／非交互不许产半张卡）**（现为 48 例，`SUMMARY 48/48`）。

## 诚实缺口（2026-11-23）

- `goal_check` 只认退出码，写成 `echo 0` 仍能过——本件不防作弊，只把作弊留痕到 `receipt.json` 供人审计。
- 触发层（cron／git hook）**仍未接**，但前置件已齐：`flock` 单写者、`pending` 状态门、commit 交互终端门。⇒ 现在可以接「只调 `run`/`status`/`dry-run`」的触发器；⛔ 触发器不得持有 `AURORA_MANUAL_COMMIT=1`。
- `stuck` 的重跑入口是 `run --resume`（复用原 worktree）；`init` 是换卡集，⛔ 不当重跑用。`resume` 目前**无条件**复用旧 worktree，不检查半成品是否与卡的新 `acceptance` 一致——改了验收标准再 resume，会拿旧代码去验新标准。
- `feedback_command` 已实现，但「只读」仍是约定：脚本只能在跑完后查出 side effect 并阻断，⛔ 无法事前阻止反馈命令改文件。
- **并行只保证「互不写同一个 worktree」，不保证互不干扰**：抢端口、抢本地库、抢账号这些由你声明的 `resource_group` 兜，而声明是人工的——漏标就是事故。
- `--budget` 是**上限之和预检**，不是真实计量；真实 token 成本本件测不到。`receipt.cost` 仍来自调用方 `--cost`，并行器一律传 0，等于并行时成本闸是关的（只有单卡 `cost_ceiling` 事后再挡）。
- **L1 的 `flaky_evidence` 判据仍然粗**：只比同一命令在 N 次内的 pass/fail 翻转索引，分不清「真不稳定」和「依赖外部随机资源（端口／时间／网络）」。误升级的代价是多跑一次评审席（≤3 席），不是误放行——所以宁可误升级。
- **评审席只检测、不裁决**，这是刻意设计但确实带来效率损失：`split` 一律回到人手上，夜间无人值守时等于这张卡当轮报废。L2（深度 1、每卡 ≤2 路并行分叉、最后给人选）尚未实现。
- **缓存（T1）仍未实现**：账本里 `source` 恒为 `live`，`cached` 只是预留字段。三席外部评审一致判「缓存键不完整＝旧 PASS 冒充新 PASS」，故本轮只把账本与指纹（它的前置件）做上。
- **串行席的「盲」是环境隔离，不是代码强制**：本件只做到不把前席 verdict 拼进后席的 env／文件；若卡上命令自己读 `escalation.json` 或前席写下的文件，仍会被带偏。`escalation.json` 在 panel 之后才落盘，算一道兜底。
- **指纹的覆盖边界**：未跟踪文件只读 ≤512 KB 的正文，超过的文件只记文件名——大二进制或超大生成物不会进指纹，同一 HEAD 下换掉它们不会被发现。
- `judgment_cases` 不设顶层字段；`expected` 若进版本库，worktree 从 HEAD 检出时实现器读得到（答案键污染）。

