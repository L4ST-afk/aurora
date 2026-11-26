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
python3 scripts/aurora.py --repo <repository> verify-lite   # 校验判据层快照（禅院塔·籁）：结构/编号/计数/总量/目录/脱敏/中英同步
```

**判据层验证闸（1.25.0）**：`verify-lite` 校验「判据层快照」这类仓库——它自己按规矩不放运行层代码，
所以验证器住在本 skill，校验对象用 `--repo` 指过去。七道机判闸：五段结构、原编号与风险等级、
卷首计数、README 声明总量、中英目录表逐卷条数、外发指纹扫描、中英同步。全绿 rc=0，任一漂移逐条点名。
⛔ 只报不改——它不替你修文档。验证器自身可证伪：selftest 的 G 批逐闸注入漂移，确认每道闸真会红。

**通用 skill 体检入口（1.26.0）**：`verify-skill` 体检**普通 skill 目录**——外发、打包、交给别人之前，先知道「到了别人机器上会不会坏」。它把 `--repo` 指向的目录转给 `太玉洞Tagnodon/scripts/delivery_check.py` 的八项交付面（P1 触发面／P3 链可达／P4 自检可跑／P6 无凭据／P7 无宿主残留／P8 说明自足／P9 无捆绑资产／P10 无过程件），判据一行不复制、仍归体检器（写代码的不批自己）。

```sh
aurora verify-skill --repo <skill目录> [--report <回执.json>] [--internal]
```

体检器默认找同级太玉洞；也可 `SKILL_AUDIT=/path/to/delivery_check.py` 指过去（指空了不回落）。找不到体检器 ⇒ 硬失败退出 2，⛔ 不留「未体检也放行」的口子。`--internal` 是本机型档：P7/P8/P10 降为「按设计不外发」，只在明确不外发时用。退出码：0 全绿／2 有硬失败或未体检／3 参数错。

## 装一次，之后敲 `aurora`

Mac/Linux 上先装全局入口，省掉每次一长串路径：

```sh
sh scripts/install-cli.sh          # 链到 ~/.local/bin/aurora，不需要 sudo
aurora --version                   # 确认装上
```

装完就是 `aurora status`、`aurora run --task x`，不用再写 `python3 /path/to/aurora.py --repo .`。
入口脚本只是转发（`exec python3 scripts/aurora.py "$@"`），⛔ 不复制任何逻辑，改脚本立刻生效。
`--uninstall` 移除；`AURORA_BIN_DIR` 换安装位置；`AURORA_SKILL_DIR` 换技能目录。

**日常命令**（`aurora status` 默认人读摘要，加 `--json` 给机器；退出码见「DX 档」的表）：

```sh
aurora status [--task <id>]        # 有几张卡、各跑到哪、下一步敲什么
aurora run --task <id>             # 跑（日志实时打到 stderr，--quiet 关）
aurora run --task <id> --resume    # 卡住了续跑（能跳实现器就跳，不重复付钱）
aurora diff --task <id> [--patch]  # commit 前看改了什么
aurora status --portable           # 换机器／换 agent 前查：卡里有没有绝对路径
aurora sources --task <id>         # 各来源读到哪（游标账，⛔ 不是「跑到哪」）
aurora sources --task <id> --fail <名>        # 读不到：只记 last_fail，游标不动
aurora sources --task <id> --ok <名>=<位置>   # 读到了：推进游标并清 last_fail
aurora deliver --task <id> --status confirmed --key <幂等键>
aurora crew [assign|probe|reset]   # 选角／深度探活（可执行文件 + 模型真落档）／重选
```

## 首次接入

第一次进仓库，跑 `setup.py`，⛔ 别手抄 `tasks.example.json`。五段＝体检 → 采集 → 探测 → 落地 → 下一步；
一张 `hello-aurora` 演示卡先走完整条链，让你看见 `ready_to_commit` 再填真卡。

**必须先有船员**：`setup.py` 不许静默跳过角色问话（没船长＝闸是装饰，2026-11-25 真事故）；选角存
`.aurora/crew.json`、`run` 前自动深度探活，三态分开（无评审无豁免⇒拦／卡级 `approval_policy=none`⇒放行但警告／自带评审⇒不拦）。
探活只认回执里落档的 `provider/modelId`，⛔ 不看退出码与 `ok:true`；通道不报身份（opencode／豆包）记
`landing_unverifiable`（放行记账，不冒充核过）。取值只走命名参数，`--dry-run` 在写文件那一层验收，
重复接入默认拒、`--force` 保留你自己加的卡。首次问答（`--interview`）产出草卡不并库。

全量细则（五段细节、船员闸三态、两级探活、随口说角色、多 harness、豆包 harness 两个硬伤、GUI 航海日志三件补救、
探活缓存、评审时间预算）⇒ [references/first-run.md](references/first-run.md)。

**实现席三态（1.29.0 · 用户令）**：`implement_command`（外部手，正常路径）／`implementer: "host"`（宿主代做：
循环 ⛔ 不跑命令、不假装实现成功，等 `evidence/implement.done.json`（`files_changed`／`gates`／`why_host`）到场再
`run --task <id> --resume` 续 build/test/评审；没交接单就停 `implementing`、退出码 3、`result.md` 写明缺什么）／
两者都没有（预检拒 `adapter_missing`）。为什么要有第二种：实测外部慢脑（Loomy 脑＋oc 手）每回合约 2 分钟，
伪 TTY ＋ `--auto` 能落盘，但 1800s 也走不到「写文件」那一步 ⇒ 它当脑不当手。`timeout_seconds < 3600` 且实现器是外部模型时
`dry-run` 出 `slow_brain_timeout` 警告（不拦，只提醒这钱大概率白花）。

**豆包模式**（2026-11-26 加）：宿主是豆包时整船可以跑在豆包上，要分清两条通道——
`doubao`（CLI，全局一档、落档不可自证）与 `doubao_gui`（命令带 `AUR_GUI=1 AUR_SEAT=… AUR_TIER=…`，
一席一会话、档位在界面选，宿主用 `general_computer_use` 派活并读会话标签落档，`needs_gui_probe` 待核）。
派活步骤、三态表、串台与焦点抢占的处置、降级链 ⇒ [references/doubao-mode.md](references/doubao-mode.md)。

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

## 执行规则（执行层契约：spawn／read／collect／kill、事件账本与 resume-brief 见 [executor.md](references/executor.md)）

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
11. **真值表**：任一必需证据失败即 `stuck`；**PASS 不得补偿 FAIL**。裁决只由 `run_task` 的固定代码路径产生，报告与日志不得反向改判。⛔ 但「缺证据」分两种，别混：**必需证据**（build／test／review）缺 ⇒ 失败；**可选证据**（`goal` 的 `goal_check`）缺 ⇒ 记 `ignored_no_check` 警告，按「没声明」处理，⛔ 不补判通过也不停 `stuck`（见 L365）。
12. **任务卡只读主仓库副本**：`load_tasks` 每次从 `.aurora/tasks.json` 加载，worktree 内的任务卡副本不参与裁决——实现器改 worktree 副本无效。⛔ 不另造「不可变 acceptance」机制。
13. **单写者**：同一 task 同时只允许一个 `run`（`.aurora/tasks/<id>/.lock` 上 `flock`，拿不到即退，不改状态）。**状态门**：只有 `pending` 能进 `run`；`stuck` 只能用 `run --resume` 续跑（复用原 worktree 与已写代码；人给的答复另存 `reply.json`，续跑时注入 `$AURORA_REPLY`；**若 acceptance／goal 在 stuck 之后被改过，`--resume` 自己判断：标准变了就按新标准重来**（日志写明 `acceptance changed`，⛔ 不用人记住开关组合）；`--rework` 保留为「标准没变但人就是想丢掉旧 worktree」时用）；`ready_to_commit`／`committed` 一律拒。⛔ 用 `init` 重跑是错的——`init` 换的是卡集，会丢 `worktree` 字段（实测 `worktree already exists`）。这两条同时挡住 git hook 递归与重复调度。
14. **反馈不裁决**：`feedback_command` 只收建议，产物落 `evidence/feedback.md`，退出码不计 `ready`；跑完必须做二次 diff 扫描，worktree 内任何新写入判 `feedback_side_effect` 并阻断。
15. **并行只在 ready 之前**：同卡不可并行（`.lock` 单写者），异卡可并行（worktree／分支／任务目录各自独立）。并行入口是 `scripts/aurora_parallel.py`，它的产出只是「若干张卡各自跑完」，**不是**一个合并裁决；commit 仍然逐卡人工，⛔ 并行器不调 commit、不写 state。`git worktree add/remove` 由 `.aurora/git.lock` 串行化——那是唯一被共享的资源。
16. **成本读数有边界**：`meter` 可从网关日志回填 `receipt.cost_observed`；没有按调用回报用量的适配器，就不能把 `cost_ceiling` 说成运行中硬闸。总额读数和提供方计费规则都要留来源，未知成本不伪装成零。
17. **卡内自迭代（L0，2026-11-23 晚放宽）**：`max_attempts` 是真循环，且**评审与目标也在循环里**。第 1 次跑 `implement_command`，其后每次跑 `fix_command`（没给 `fix_command` 就只试一次，⛔ 不拿同一份代码空转）。每轮跑完 build＋test，**过了才跑评审与 `goal_check`**（测试就红时评审没意义，先省钱），然后判这一轮是否全绿；不全绿且还有剩余次数就进下一轮。逐轮记 `attempts[]`（attempt/stage/step/build/test/review/goal/ok，同时落 `receipt.attempts` 与 `result.md` 的 `Attempts: n/m`）。耗尽写 `reason: attempts_exhausted` ＋ `blocking_stage`（`tests_fail`／`reviews_vote`／`acceptance_vote`／`goal`／`violations`）后 `stuck`。⛔ 放宽的是「评审与目标能靠重试自愈」，不是「实现器挂了也算过」——`step` 非零退出仍判这轮红。
18. **分歧闸（L1）与评审席**：只有三种**可计算**情况升级——`flaky_evidence`（同一证据在 N 次内翻转，`flip_threshold` 默认 2；有 `fix_command` 时「先失败后通过」算自愈不算翻转）、`review_contradicts_tests`（测试全过但 review 没过）、`goal_contradicts_tests`。⛔ 不接受「模型觉得难」作为升级理由。升级后跑 `panel_commands`（2–3 席，最多 3，成本护栏），各席只输出 `verdict: pass|fail|split`；多席不一致或任一 split ⇒ `split`，落 `evidence/escalation.json`。**评审席有分歧检测权、没有通过权**：它不写 `state`、不进 `ready` 合取——`split` **不额外阻断**（卡本来就因评审没过而 stuck），只把诊断落 `evidence/escalation.json` 供人定夺，⛔ 不是通过。没配 `panel_commands` 时记 `no_panel`，不静默跳过。⚠️ 口径修正（2026-11-23 晚）：旧文档说「`split` 一律回到人手上，夜间等于该卡报废」，但代码里 `escalation` 从未进 `ready` 合取——真正让夜间报废的是「评审只在循环外跑一次」，已由规则 17 修掉。
19. **前置预检（花钱前拒）**：`run` 在**建 worktree 与跑实现器之前**先过 `preflight_refusals`——`implement`/`build`/`test` 缺失（`implementer: "host"` 的卡豁免 `implement` 一项，见上「实现席三态」）、`review_commands` 为空（`reviews_pass` 恒 False，`ready` 永不成立）一律拒，写 `reason: preflight_refused` 与 `refusals[]` 后 `stuck`。**`goal` 无 `goal_check` 不拒**（2026-11-23 晚放宽）：goal 本来就不进裁决，缺验证手段只记 `goal_without_check` 警告并按 `ignored_no_check` 处理，⛔ 不补判通过。`approval_policy: "none"` 是显式豁免，不再要求 `review_commands`（卡上若仍写了，记 `reviews_ignored` 警告且不执行）。**每条 refusal 必带一句 `fix:`**（缺么补什么、补哪个字段），`result.md` 逐条打印 `- fix：…`——拒绝要给出路，别只丢一句「不合格」。⛔ 不预判实现难不难、⛔ 不预判测试会不会失败；`max_attempts>1` 但无 `fix_command` 只记警告（实际仍在卡内只跑一次）。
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

## 有限二叉树（1.27.0 · 口径未定时自己往下走）

遇到「两种写法都说得通、用户又不在场」的口径题，**不停船、也不赌**：开一棵有限二叉，两臂都做、都留证据，
用默认臂推进，收束时把整棵树摊开交给用户挑。⛔ 「有限」写在代码里，CLI 不开后门（`--depth 9` 一律拒）：

上限＝二叉／深 2（≤4 叶）／每卡 3 棵／每臂 2 轮，写死在 `forks.py` 常量里，越界即拒（逐条表见机制卷 §二）。

动作序：`plan`（树根＝那句要拍的话）→ `split`（两臂起名）→ `set`（记每臂结果：过闸／告警／红／不可行）→
`close`（无决策就按默认臂继续，输出整棵树＋一张选择题）。改判＝`choose --arm <叶> --redo --reason "…"`，⛔ 无理由不许覆盖。

默认臂由 `score_leaf` 挑：过闸 > 告警 > 红，同级再比尝试数、成本、深度；⛔ 不看「我觉得哪个好」。
**两臂都没过闸＝题本身没解**，交回用户。收束记 `decision.by=crew-default`，⛔ 不是定案——出口必带选择题。

**先问值不值**：`forks advise` 按 `禅院塔 §2.197` 判据⑤ 的算形态执行（算式正本在塔，⛔ 本处复写）；
闸能抓住的错（`--caught`）几乎永远不该分，静默错且代价大（口径进成品）才该分；参数来源必须标明。
**预判**（`predict`）：两臂打标签（`--ta/--tb`）＋历史改判计数，只当过闸臂间的 tie-break，⛔ 不许把红的说成绿的；
`close` 时预登记、`forks audit` 隔期对账、样本不到 3 次不报率。树住 `.aurora/tasks/<id>/forks/`，⛔ 不渗进卡账本。
判据边界见 `references/crew.md` §决策权在船内；机制与坑 [references/forks.md](references/forks.md)。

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

```text
pending ──init──► planning ──预检不过──► stuck(preflight_refused / adapter_missing /
                                            acceptance_commands_missing)
                     │
                     ▼   L0 卡内自迭代，最多 max_attempts 轮
        ┌────────────────────────────────────────────────┐
        │ 第1轮 implement_command                        │
        │ 第2轮起 fix_command  ← 没配 fix_command 只有 1 次机会 │
        │        ▼                                       │
        │ build ──► test    硬门：任一非零退出 ⇒ 本轮判红  │
        │        ▼          都过了才往下（测试就红时评审没意义）│
        │ review 票决 ──► goal_check                     │
        │        ▼                                       │
        │ 本轮全绿？是 ⇒ 跳出；否 ⇒ 还有轮次就下一轮，否则 stuck │
        │                            reason: attempts_exhausted
        │                            blocking_stage: tests_fail /
        │                              reviews_vote / acceptance_vote /
        │                              goal / violations
        └────────────────────────────────────────────────┘
                     ▼
ready_to_commit ──commit --task <id> --yes──► committed
                     ▲  必须在交互终端；非交互须 AURORA_MANUAL_COMMIT=1
                     │  ⛔ 无 push / merge / 部署入口
stuck ──run --resume──┘  复用 worktree；能跳实现器就跳
                          ├─ 验收标准改过 ⇒ 自动按新标准重来
                          ├─ 加 --rework ⇒ 强制丢弃旧 worktree
                          └─ 人给了答复 ⇒ 注入 $AURORA_REPLY
```

**L1 分歧闸**（旁路诊断，不进裁决）：只在三种**可计算**情况下触发——`flaky_evidence`（同一证据 N 次内翻转）、`review_contradicts_tests`（测试全过但 review 没过）、`goal_contradicts_tests`。触发后串行跑 `panel_commands`（2–3 席），结果落 `evidence/escalation.json`。**评审席有分歧检测权、没有通过权**：它不写 `state`、不进 `ready` 合取，`split` 不额外阻断（卡本来就因评审没过而 stuck），只把诊断留给人。

**停 `stuck` 不等于失败。** 回执里有 `resume_kind`（`fix_card`／`awaiting_budget`／`rework`／`awaiting_panel`／`unknown`）和 `waiting_on`（在等谁做什么），回答「续跑算不算合理」。

`cancelled` 可从任意状态进入。状态存于任务目录：`task.json`（状态真源）、`evidence/receipt.json`、
`evidence/result.md`、`evidence/feedback.md`（只在配了 `feedback_command` 时）、`alternative_route.md`、
`.lock`（run 单写者锁）、`loop.log`／`loop.jsonl`（人读／机读双写）。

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

全部字段、默认值、五个容易踩的坑见 **[card-fields.md](references/card-fields.md)**。

写卡时记三条就够：
- 八条必填缺一个 `validate_task` 直接拒（`acceptance` 必须是列表，字符串会被拒）；
- `allowed_paths` 指向的目录必须在仓库里真实存在（git 不跟踪空目录，先种 `.gitkeep`）；
- `goal` 不给 `goal_check` 只记 `ignored_no_check` 警告，⛔ 不停 `stuck` 也不补判通过。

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

## 交接与换 agent（2026-11-24）

这条针对的是一个具体事故形态：agent 用久了，活都做成了，但换一个 agent／换一台机器就迁不过去——因为状态、用法、依赖全长在某个宿主的目录里。本件能保证的只有其中一件：**任务状态跟着仓库走**。

- **`.aurora/` 是仓库内的相对路径**，一张卡的卡集、回执、账本、证据都在 `.aurora/tasks/<id>/` 里。换 agent、换机器、换模型，先读 `status --json` 就能接着干；⛔ 不在 `~/.config`、`~/.local` 之类宿主目录留任何状态。
- **唯一例外是 `worktree` 与 `branch` 字段**——那是机器本地状态（worktree 就在本机盘上），换机器后旧值失效是正常的：`clean` 会按清单回收，`--rework` 重新开。
- **`status --portable`** 扫卡集（`.aurora/tasks.json` 与每张卡的 `task.json`），把卡里的绝对路径与 `~/` 点名出来。搬仓库前跑一次；⛔ 它是**审计不是门禁**，`run` 不会因为它拒跑（老仓库里带绝对路径的旧卡照常能用）。
- **`status` 末尾给三行读数**：`.aurora` 占用、同 `resource_group` 的多卡、`ready_to_commit`／`stuck` 超过 `--stale-days`（默认 7）没动的「陈旧」标记。三行都只是显示，⛔ 不改 `state`、不进裁决。
- **`run` 会在花钱前说一句「同组已有人在跑」**：`resource_group` 的串行原本只在同一个并行器进程内有效，两个并行器同开、或人手动 run 时彼此看不见；现在探一次 `.lock`，活着的同组卡会被点名。⛔ 只警告不拒（两张卡可能只是共享一个本地库，并非同一份资源）。

**为什么不做「认领制」**：先查有没有同类任务、有就认领、没有就开工单，那套属于**调度器**（谁派活、谁排队）。本件是单机 `flock` 执行器，不是分布式调度；把它做成认领制，就要引入跨机注册表与租约，与「零依赖、拷过去就能跑」直接冲突。

## 来源游标与投递三态（2026-11-25）

**⛔ 本件只记事实，不替命令判定。** 两条都针对长程／周期任务的两类记账事故：

**① 游标（`sources`）**：用「上次读到哪」替掉「固定时间窗」。读失败只写 `last_fail`、⛔ 游标不动
（「没读到」≠「今天没有新内容」）；恢复成功才推进 `cursor`。`run` 开跑前把上次读不到的来源与
结果不明的投递打到 stderr 与 `loop.log`，⛔ 不自动重试、⛔ 不进裁决。

**② 投递三态（`deliver`）**：`confirmed`（拿到成功标志与标识）／`maybe`（发出去了但结果不明，
既不前进也不回退，下轮先按同一 key 去查）／`not_sent`（明确没发出去）。落 `evidence/delivery.json`，
⛔ 三态不改 `state`、⛔ 不进 `ready` 合取——它是账，不是裁决。

**③ 用户规则读不到就停**：白名单／保护路径必须是非空字符串列表（`init` 就拒空串）；
卡内副本 `task.json` 解析不了 ⇒ `run` 停 `hard_gate_unreadable`（退出码 8），⛔ 不按默认值继续。
「用户规则硬停、可选字段宽容」是本批口径。

全量细则（游标字段、三态表、幂等与 `delivery_pending`）⇒ [references/sources-and-delivery.md](references/sources-and-delivery.md)。

## 能力边界

worktree 白名单是**约定层约束**，不是 OS 级沙箱。它只限定命令的起始工作目录，不能阻止被执行的命令访问、修改或删除 worktree 之外的文件。本 skill 不宣称具备文件系统隔离能力；需要隔离请使用 VM / 容器 / 系统级沙箱。

**规则读不到时本件选择停，不是猜**：卡内副本坏了、白名单里混了空串，都属于「规则来源不明」。⛔ 不退回默认值继续跑（`hard_gate_unreadable`）；这类停因的证据在 `evidence/receipt.json` 里，修法是重铺 `init` 或按 `status --json` 重建副本。

**白名单管不到的，是「全局副作用」**：`pip install --user`、往 `~/` 下再下一份浏览器、改宿主解释器、写 `/usr/local`——这些都不在 worktree 路径层上，本件**零观测**。它们不触发 `outside_allowlist`（路径没变），也不改指纹，只会在半年后变成「删了宿主一串服务跟着崩」。对策只能写在卡上：卡里的命令自己负责隔离（venv／容器／`PYTHONNOUSERSITE`），⛔ 别指望本件替你拦。这类「方向偏了」的选择由 `review_commands` 与卡上 `forbidden` 负责，本件只保证它们跑过、退出码为 0。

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

离线自检必须覆盖：worktree 约束、白名单、保护路径、成本上限、超时、禁止隐式 commit、未验证测试不得通过、清理可逆性、`goal_check` 通过／失败／缺失三种走向、状态门与单写者锁、反馈副作用阻断、**并行（异卡同跑／真并发重叠／同卡互斥／预算预检）**、**首次接入（干跑不落盘／落地写卡／重跑不覆盖用户卡）**、**单入口透传与计量**、**L0 自愈／attempts 耗尽／resume 复用 worktree／评审席检出 split 但不放行／无 panel 记 no_panel**、**前置预检（goal 缺 check／review 为空提前拒）**、**串行席（两席一致即停／单席记 incomplete／预算切席）**、**账本与指纹**、**首航问话（角色映射／缺船长拒／草卡不污染 tasks.json／草卡缺口点名／非交互不许产半张卡）**、**停因分级（预检 fix 字段／attempts 耗尽归 rework／答复落盘并在 resume 注入 `$AURORA_REPLY`／日志记答复来源）**、**放宽（评审挂掉能在卡内自愈／`approval_policy=none` 记豁免／resume 遇验收标准变更自动按新标准重来／`--rework` 强制丢弃旧 worktree 重来）**、**交接批（`--portable` 空卡集与含绝对路径两向／`forbidden` 真的进 `$AURORA_FORBIDDEN`／同组跨进程活卡被点名／陈旧标记只显示不改 state／`.aurora` 体积有读数）**、**彩蛋与语气（表头不自带说明／同卡两次 `status` 异象一致／`always` 必有、`never` 必无／不泄进 `--json` 与 `--plain`）**、**独立性与语气（同源票默认作废／`multi_session` 全票一致才放行且打标／`single_model_serial` 只作建议／放宽却不给模型二元组 init 即拒／回执写明「不含跨厂商证据」／`--plain` 只去掉语气块、事实行不变）**、**记账批（`--fail` 不动游标／`--ok` 推进并清 last_fail／未声明的来源被拒且不落盘／游标真的进 `$AURORA_SOURCES`／`maybe` 记 `待核` 且 confirmed 幂等／卡内副本坏掉 `hard_gate_unreadable` 停跑）**（用例数见 `python3 scripts/selftest.py` 的 `SUMMARY` 输出）。

> 自检里的外部命令一律 `shlex.quote(sys.executable)`：应用包内的 python 路径带空格，不 quote 会被 `/bin/sh` 截在第一个空格上，整条用例变成 exit 127 的假失败（本次踩过）。

## 放宽档（2026-11-23 晚）

原来的设计是「宁可跑得慢、跑得烦，也绝不翻车」。对大型重构是美德，对「挂机过夜跑个小活」是劝退。
这一轮只放宽**判断体验**，不动**不可逆边界**：

| 以前 | 现在 | 边界有没有松 |
|---|---|---|
| 评审／目标只在循环外跑一次，挂一次就 `stuck` | 每轮都跑，能靠 `fix_command` 自愈，`max_attempts` 真用满 | 没松：`step` 非零退出仍判红 |
| `goal` 缺 `goal_check` ⇒ 预检拒整卡 | 记 `ignored_no_check` 警告，按「没声明」处理 | 没松：⛔ 不补判通过 |
| 必须有 `review_commands`，否则预检拒 | `approval_policy: "none"` 显式豁免，退化为单模型连续尝试 | 没松：回执记 `review_waived`，commit 仍要人工签字 |
| 改了验收标准再 `resume` 会拿旧代码验新标准 | 比 `acceptance_fingerprint`，变了就自动按新标准重来（日志写明原因）；`--rework` 强制丢弃旧 worktree | 更紧了 |
| 评审挂掉直接 `attempts_exhausted` 返回，无诊断 | 停卡前也跑分歧闸，`escalation.json` 一定落盘 | 只加诊断 |

⛔ 没动的：worktree 约束、白名单与保护路径、`cost_ceiling`、`timeout_seconds`、单写者 `flock`、`pending` 状态门、
commit 必须交互终端（`AURORA_MANUAL_COMMIT=1`）、无 push／merge／部署入口、指纹对账。

### GUI 只读航海日志（2026-11-26）

`run` 与 `aurora_parallel.py` 默认自动打开 `http://127.0.0.1:8765/` 的只读航海日志；已有同仓库实例就复用，并行只开一页。明确不要时，本次加 `--no-view`，或设 `AURORA_VIEW=0`。也可手动启动：

```bash
python3 scripts/aurora_view.py --repo <仓库根> --port 8765
```

页面读取 `tasks.json`／`task.json`／`receipt.json`／`ledger.jsonl`／`loop.jsonl`（旧卡回落 `loop.log`），语气块复用 `status` 输出。⛔ 不写 `.aurora`、不参与裁决、不 commit／push；GUI 启动失败只警告，不阻断 `run`。累计耗时取 `ledger.jsonl` 的全部外部命令执行时间，不含排队与人工等待；证据 JSON 损坏会显式报读取异常，不画成「尚无证据」。

## DX 档（2026-11-24）

上一档解决「能不能跑完」，这一档解决「第一次用会不会撞墙」——十四处新手坑的逐条对照
（演示卡、Windows 锁、`status` 人读摘要、`--json`、`AuroraError.fix`、`--resume` 自判断、
`setup.py` 分组、`install-cli.sh`、`--version`、`diff --task`、`loop.jsonl` 等）
见 [dx.md](references/dx.md)。⛔ 那一档不动任何裁决逻辑。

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

## 独立性与语气（2026-11-25，1.13.0）

这一档回答一个被反复问到的问题：**只有一两个模型的人，能不能靠「不断开无上下文的子会话」拿到独立性？**
答案是：能拿到**隔离**，拿不到**独立**。代码只按 `(provider, model)` 二元组判同源，⛔ 不看会话、进程、提示词——
所以同模型开五个子会话，在默认档下五票全废，那张卡在 `majority` 下永远进不了 `ready`。这是设计，不是 bug。

| 档位 | 票怎么算 | 放行判据 | 回执会写什么 |
|---|---|---|---|
| `cross_vendor`（默认） | 与实现器同源 ⇒ 作废 `same_source_as_sailor` | ≥2/3 有效通过票 | 无额外声明 |
| `multi_session` | 同源票**有效**，票面记 `independence: same_vendor` | **全票一致**（不是 2/3）｜同厂商一致性会虚高 | `Independence: same_vendor ⚠️ …本卡放行不含跨厂商证据` |
| `single_model_serial` | 票照跑，但**不入裁决** | 不设 `blocked_reason`；放行靠人签字 | `Independence: advisory_single_model ⚠️ 只作建议` |

**为什么门槛反而更严。** 同模型重复采样买到的是「上下文不互相污染」，买不到「同一权重、同一训练分布、同一盲点」。同模型两次漏掉同一边界条件，票会一致——一致不等于对，所以 `multi_session` 不许用 2/3，只许全票一致。

**「准隔离」还得卡上自己做到**：每席新进程、看不到前席产物、不同指令框架（一席看 diff、一席看验收清单，比同一问题问三遍有用）、随机种子或温度不同。本件只提供票面打标与判据，⛔ 不替你起会话。

**语气层（展示层，细则见 [voice.md](references/voice.md)）**：`status` 摘要下、`run` 靠岸时也多一块「航海日志」（1.25.1，标题分别标 `[status]`／`[run]`）——
船位／星位／天光／呼号／来源账／投递账，借温州→上海这条真航段（瓯江口候潮、台州湾渔网、杭州湾潮急、
长江口浑水、吴淞口引航；`28.0°N`→`31.2°N` 就是航程）。每行末尾挂真值锚点（`[state=implementing]`、
`[lat=31.2]`、`[sources=3 stale=1]`），看不懂隐喻照锚点读。另有克苏鲁异象（中途约 4%、搁浅约 22%，
确定性掷骰）、风物旁白（`atmosphere` 可现场写）、时代带（1912–1999 四段，同一次任务内自洽）、
浙南口气（一半的卡按温州说法写）。⛔ 不替换任何事实：状态名、数字、下一步命令仍原样单独成行，
语气块里每个数字在上面的正经行里都有同一份；`--json`／`--plain`／回执／`result.md` 里一个字都没有，
不参与裁决。关掉用 `status --plain`（或 `AURORA_VOICE=plain`）。

## 诚实缺口（2026-11-23）

- `goal_check` 只认退出码，写成 `echo 0` 仍能过——本件不防作弊，只把作弊留痕到 `receipt.json` 供人审计。
- **游标的语义不在本件**：`cursor` 只是字符串，`--ok` 写成什么由卡上的命令自己解释（时间戳、行号、commit sha 都行）。本件不做「多读 10 分钟重叠」这类策略——那是命令侧的事。
- **投递三态不防撒谎**：`deliver` 只记你报的状态；拿 `ok:true` 前先记 `confirmed`，本件拦不住。它能把「记错」变成「留痕可查」，⛔ 不是校验器。
- **接 cron 时区要双写**（这一条给以后的触发器）：调度配置里的时区只管「几点唤醒」，卡内输入（或 `run` 的参数）里的时区才管「今天／昨天」怎么算。只写一处 ⇒ 准点触发却按服务器时区算日子。本件只收 `$AURORA_TZ` 透传给命令，不做换算。
- **`multi_session` 只隔离上下文，不提供独立性**：它买到的是「多次互相看不见的判断」，买不到「不同来源的判断」。同模型的一致性会虚高，所以判据是全票一致而不是 2/3；⛔ 任何场合不得把同模型多会话说成「多方评审」。
- **本件不替你造隔离**：新进程、独立上下文、不同指令框架都得卡上的命令自己做到；本件只把 `same_vendor` 写进票面与回执，若命令偷偷复用同一个会话，本件看不出来（与「自报是弱证据」同一类缺口）。
- **彩蛋是确定性掷骰，不是真随机**：它按卡标识与状态哈希，因此同一卡会一直看到（或一直看不到）同一句；换卡、换状态才会重掷。想要「每次都见」用 `AURORA_CTHULHU=always`。**静默期也有日志**（1.22.0）：子进程几十秒不吐字时，心跳线程吐风景或「阻塞日志」（迷雾、海带缠桨、锚链卡住），⛔ 只写船此刻的样子、不写裁决——细节见 [references/voice.md](references/voice.md)。
- **航海语气是显示层，不是数据层**：它只读已算好的数字、只加不换，`--json` 完全不受影响；⛔ 不许把语气块里的说法当判据（例如「船位 31.0°N」不代表 `ready`，`state` 才是）。
- 触发层（cron／git hook）与 agent 宿主钩子层（PreToolUse／Stop）**仍未接**，方案与三条红线见
  [references/triggers-and-hooks.md](references/triggers-and-hooks.md)；前置件已齐：`flock` 单写者、`pending` 状态门、commit 交互终端门。⇒ 现在可以接「只调 `run`/`status`/`dry-run`」的触发器；⛔ 触发器不得持有 `AURORA_MANUAL_COMMIT=1`。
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

