# Changelog

## 1.10.0 — 2026-11-24（闸门与身份批）

四条真缺口，全部带判据。自检 91 → **109/109**（新增 18 条，原 91 条一条没删）。

**D1 · 成本闸从「入口查一次」改成「逐轮判」。**
此前 `cost_ceiling` 只在 `run_task` 入口查一次，且并行器一律传 `--cost 0`——等于成本闸一直开着。现在：每轮开始前查账本累计花费，超了**这一轮不启动**（`blocked_reason=cost_ceiling`，账本记 `skipped_reason`，退出码 2）；累计花费记在 `.aurora/tasks/<id>/ledger.json`，跨进程有效；并行器不再传 `--cost 0`（那等于把未知写成 0），改为按卡自身上限挡，卡没写正数上限直接拒启（`cost_ceiling_unset`，exit 4）。
**残留缺口**：花费来自实现器自报，可以撒谎——所以它是预算闸，不是审计。

**D2 · 尝试次数跨进程记账。**
此前 `attempts = []` 是进程内变量，每次 `--resume` 从零数，`max_attempts` 只管得住第一次那一轮。现在账本记 `episodes` 与累计 attempts，`--resume` 接着数；用尽则拒（`skipped_reason=max_attempts`，exit 5）。
**换段只有三种来由**：换卡集重开、人改了验收标准、人明确 `--rework`——每种都写进 `ledger.episodes` 并打日志；**裸 `--resume` 不换段**。累计花费不随换段清零（上限是这张卡的）。账本写入走临时文件 + `os.replace` 原子换名，SIGKILL 中途仍留合法 JSON。

**D3 · `clean` 遇到脏 worktree 不删。**
此前 `git worktree remove` 不带 `--force`，git 自己会拒删，但只抛 stderr，不给人文件清单和选项。现在：打印未提交文件清单、退出码 **10**、worktree 与分支原样保留，并给出两条出路（先 stash/commit，或 `--force` 交互确认丢弃）。`--force` 单独不够——必须在交互终端输入 `yes`；非交互（stdin 不是 tty）一律不动盘。干净 worktree 照常回收。

**D5 · 评审票的身份机械校验。**
此前「评审席与实现器是否真由不同模型执行」只靠卡片配置约定，无机械验身份。现在四件：
1. **`MODEL=` 首行自证**（借自「九山书会Sodalitas」第 5 次事故：`--model X` 实测会被静默忽略，不报错、内容正常、实际换了档）。卡片置 `require_model_selfreport: true` 时要求评审产物首行写 `MODEL=<provider/model>`，不符或缺失该票作废。⚠️ **自报是弱证据**（模型自己写的，可以撒谎），只拦「换模型」事故，⛔ 不是强身份证明——这条口径写在代码注释里。
2. **provider + model 二元组同源检测**：`reviewer_models` 与 `sailor_model` 完全相同的那票作废（同源自评不算独立评审）。缺字段 ⇒ 跳过校验（旧卡兼容），回执记 `identity_check: skipped_no_model_declared`。
3. **放行判据写死 ≥2/3 有效通过票**：`valid_total` 必须等于注册席位数（缺票不算有效票），`pass_count * 3 >= valid_total * 2` 才放行。
4. **票落账本**：每票写 `ledger.json` 的 `review_votes`，含 `reviewer_id`/`verdict`/`valid`/`reason`/`provider`/`model`/`selfreported_model`/`at`。

**四个 `blocked_reason` 各不相同**（同一句原因盖住四种情形＝分支没写全）：`review_quorum_not_reached`（缺票）／`review_tie`（平票）／`review_identity_mismatch`（同源）／`review_model_mismatch`（自报不符）。selftest 有一条专门断言这四个值互不相同。

**文档同步**：SKILL.md 两处「并行时 cost 一律传 0，成本闸等于开着」的旧口径已标为修正（177 行、465 行）；字段速查表补 `reviewer_models`／`sailor_model`／`require_model_selfreport`；坑清单加第 4 条（clean 脏保护）。


## 1.9.2 — 2026-11-24（口径与交付面批）

文档面批：修正本件的能力措辞、明确定位，并记录交付面脚本。⛔ 本条只记文档面；代码侧改动由同批其他工作流完成。

**1. D4 文档口径修正：清掉「隔离」类措辞，加能力边界声明。**

此前 SKILL.md 与 README 多处写「worktree 隔离」，暗示本件具备文件系统隔离能力——它没有：worktree 白名单只是约定层约束，只限定命令的起始工作目录，不能阻止被执行的命令访问、修改或删除 worktree 之外的文件。本轮：

- 清掉所有描述本件能力的「隔离」类措辞：SKILL.md 的自检覆盖清单、「放宽档」与「DX 档」两处「没动的」清单、README 的「舱界隔离」与「隔离与确定性」、README.en 的「isolated worktrees」等，均改为「约束／约定」类中性表述；
- SKILL.md 新增**能力边界声明**：worktree 白名单是约定层约束，不是 OS 级沙箱；本 skill 不宣称具备文件系统隔离能力；需要隔离请使用 VM / 容器 / 系统级沙箱；
- 串行席的「盲」是诚实缺口条目：保留原意，措辞改为「本件只做到不把前席 verdict 拼进后席的 env／文件」，不再用「环境隔离」这一说法。

**2. 新增「立意边界」一节。**

SKILL.md 在「成本与不可逆动作」之后新增「立意边界」：天明渡Aurora 是受控工程任务的可恢复长程执行工位，不是自主编码代理；执行可无人值守，放行须有可审计的多方判据——默认不合并、默认不推送、不自行扩大权限或预算；预算、尝试数、票数三项任一越线即停在原地等人，而不是自行降级绕过。

**3. 新增交付面脚本（此处记录，实现属同批代码侧工作流）。**

- `scripts/pack.py`：交付打包，剔除 `.perch/`、`__pycache__/`、`*.pyc`、`.DS_Store`；
- `scripts/check_delivery.py`：体量／交付面／引用／P7／禁用词五件闸。

**4. 代码侧改动（同批，其他工作流完成）。**

D1 预算硬停、D2 尝试数跨进程持久、D3 clean 脏保护、D5 多票身份校验，均由同批代码侧改动完成；本条不展开实现细节。

自检用例数此处不写死（代码侧仍在改动），见 `python3 scripts/selftest.py` 的 `SUMMARY` 输出。

## 1.9.1 — 2026-11-24（文档可读性批）

只改文档，⛔ 不动代码逻辑。两条都是「第一次读的人会卡在哪」。

**1. 状态流转补图。** 原来只有四行箭头，看不出 L0 自迭代是个循环、看不出卡在哪一环会停在
`stuck`。现在有一张完整的 ASCII 图：`pending → planning →` 预检不过直接 `stuck`；L0 循环框
里画出「第 1 轮 implement／第 2 轮起 fix → build → test 硬门 → review → goal_check → 本轮
全绿？」以及「否 → 还有轮次？」的两条出路；`stuck` 的三个续跑入口（验收标准改过自动重来／
`--rework` 强制重来／人给了答复注入 `$AURORA_REPLY`）也画进去了。L1 分歧闸单独一段说明：
它是旁路诊断，有检测权没有通过权。

**2. 字段收拢成速查表。** 原来 `approval_policy`、`model_group`、`fix_command`、
`panel_commands`、`flip_threshold`、`panel_budget`、`goal`／`goal_check`、`feedback_command`
散成六七段密集文字，夹在 JSON 示例后面。现在收成三张表：必填／执行命令／可选调参，每个字段
一行「默认值 + 作用」。原来那些段落里的信息一条没丢，只是重新组织了。

**3. 开篇加三句话心智模型。** 一上来就是箭头链，读者不知道「卡」是什么、「stuck」意味着什么。
现在先给三句：一张卡＝一件活／干在临时 worktree 里不碰你的工作区／没跑通停在 `stuck` 但代码
不丢。然后才是箭头链，并指向状态图和字段速查。

**4. JSON 示例精简。** 原来 18 个字段全塞在示例里，读者分不清哪些必填。现在只留八条必填 +
四条核心命令，跑得起来；可选字段指向速查表。

**顺手发现一个真坑并写进文档**：`allowed_paths` 指向的目录必须在仓库里真实存在。git 不跟踪
空目录，worktree 里就不会有它，实现器往里写直接失败（`step=1`，`blocking=tests_fail`）。
这是写文档一致性自检时实测撞出来的——我第一版自检就栽在这。

自检 87 → 91 例，新增四条守住文档：SKILL.md 里有最小卡示例、示例带全部必填字段、示例真能
跑到 `ready_to_commit`、状态图里提到的状态名在代码里都存在。后两条是防「文档与代码脱节」——
以后改字段忘了同步文档，自检会红。

正本与镜像同步。

## 1.9.0 — 2026-11-24（借鉴批）

前两批修「撞不撞墙」和「敲得累不累」，这一批修**花钱和看不见**。三条都从同类工具
（Temporal／Dagster 的阶段续跑、Aider 的 diff、结构化日志）借来，⛔ 不动裁决。

**1. 按阶段续跑：续跑不再重复付实现费。**
以前 resume 一律 `attempts` 归零 → `attempt=1` → 无条件重跑实现器。哪怕代码早写好了、
测试也过了、只是评审挂了，续跑还是把模型再烧一遍。半夜评审挂一次，早上 `--resume`
又付一遍实现费。

现在 `can_skip_implement()` 判四个条件，全满足才跳，⛔ 少一条就老实重跑：
1. 上一轮实现器成功（`step == 0`）——否则代码可能是半成品。
2. 上一轮 build 和 test 都过（`build == 0 and test == 0`）——证明这份代码是好的。
3. 上一轮卡在评审或目标，不是卡在测试——测试红说明代码有问题，得让实现器修。
4. worktree 指纹与上一轮一致——人可能手工改过文件，改过就不认旧结论。

**只跳实现器，不跳 build/test**：实现器是模型调用，一次几毛到几块；build/test 是
shell 命令，几秒。所以「重跑 build/test 复核」几乎免费，「重跑实现器」是真花钱。
跳过的这一轮回执记 `implementation.skipped = true`，⛔ 不悄悄跳；日志明说原因。

配套：stuck 回执补 `fingerprint`（以前只有成功路径写，停卡路径没有，续跑时无从对账）。

**2. `diff` 子命令：commit 前看得见改动。**
以前得自己 `cd .aurora/worktrees/<id>` 再 `git diff`——而 `commit_task` 里明明已经算过
`changed_paths` 和 `worktree_fingerprint`，数据都在手上，就是没给入口。
现在 `diff --task <id>` 给每个文件的增删行数，`--patch` 给完整 diff，`--json` 给机器可读。
新增文件（untracked）单独列，因为 `git diff` 看不到它们。⛔ 只读，不动 worktree。

**3. 结构化日志：`loop.jsonl` 与 `loop.log` 双写。**
以前 `log()` 只写「时间戳 中文消息」，「这张卡在 build 上花了多久、重试几轮、每轮卡在哪」
只能靠 grep 中文。Aurora 的卖点是可核验，日志却是最不可核验的部分。

现在双写：`loop.log` **格式一字未变**（人半夜起来第一眼该看到中文），同时往
`loop.jsonl` 追加一条 JSON。关键事件带结构化字段：`attempt` 事件有 `elapsed`
（step/build/test 各阶段秒数）、`ok`、`skipped_implement`；`stop` 事件有 `blocking_stage`；
`result` 事件有 `state` 和 `fingerprint`。⛔ 21 个老调用点一行都没改——`log()` 的
`**fields` 是可选参数。

自检 77 → 87 例，新增十条：首轮跑一次实现器并卡在评审、resume 跳过实现器、
回执记 skipped、worktree 被改过就不跳（反例）、diff 列改动、diff --patch 出真 patch、
diff 打错 id 给出路、jsonl 每行合法 JSON、attempt 事件带耗时、loop.log 人读格式没被带跑。
正本与镜像同步。

**没动的**：worktree 隔离、白名单与保护路径、`cost_ceiling`、单写者锁语义、`pending` 状态门、
commit 必须交互终端、无 push／merge／部署入口、指纹对账。实现器非零退出仍判红。

## 1.8.8 — 2026-11-24（Mac/Linux 体验批）

上一批修「第一次用会不会撞墙」，这一批修「在 Mac/Linux 上敲起来累不累」。
四条都是实测出来的日常摩擦，⛔ 不动裁决。

**1. 每次都得敲一长串路径。** `python3 ~/dia-skills/skills/天明渡Aurora/scripts/aurora.py --repo . status`
——手打一次就想放弃。新增 `scripts/aurora` 转发脚本 + `scripts/install-cli.sh`，
链到 `~/.local/bin/aurora`（不需要 sudo，XDG 标准位置）。之后就是 `aurora status`。
转发脚本只做 `exec python3 scripts/aurora.py "$@"`，⛔ 不复制逻辑，改脚本立刻生效；
`--uninstall` 移除，`AURORA_BIN_DIR`／`AURORA_SKILL_DIR` 可覆盖。
装完会打印该往 `.zshrc`／`.bashrc` 加哪一行，⛔ 不擅自改你的 shell 配置。

**2. 没有 `--version`。** 人没法确认自己装的是哪版、是不是改过的那份。现在 `aurora --version`。

**3. `status` 必须给 `--task`。** 想知道「我这儿有几张卡、各跑到哪了」得先 `ls` 目录再一张张查。
现在不给 `--task` 就列全部，一行一张，stuck 的带上停因与卡在哪一环。

**4. 入口脚本没有可执行位。** `scripts/aurora.py` 是 `-rw-r--r--`，`./aurora.py` 跑不了。
`install-cli.sh` 会 `chmod +x`，自检里也断言了入口脚本可执行。

自检 73 → 77 例，新增四条：`--version`、`status` 列表、入口脚本存在且可执行、入口脚本真能转发参数与退出码。
正本与镜像同步。

**没动的**：worktree 隔离、白名单与保护路径、`cost_ceiling`、单写者锁语义、`pending` 状态门、
commit 必须交互终端、无 push／merge／部署入口、指纹对账。实现器非零退出仍判红。

## 1.8.7 — 2026-11-24（DX 批）

修上手体验：上一批解决「能不能跑完」，这一批解决「第一次用会不会撞墙」。
七条全是对着实测出来的新手坑改的，⛔ 不动任何裁决逻辑。

**1. 示例卡以前是坏的。** `tasks.example.json` 里 `implement_command`／`build_command`／
`test_command` 全是 `null`，照抄的人第一次跑就被预检拒（`adapter_missing,
acceptance_commands_missing`）。新手的第一个动作就是抄示例，结果第一次就被拒。
现在换成能直接跑到 `ready_to_commit` 的演示卡，卡里写明「这是演示，换成你自己的」。

**2. `fcntl` 硬依赖，Windows 上连 `--help` 都跑不出来。** `aurora.py` 与 `selftest.py` 都裸
`import fcntl`，CI 矩阵只能把 Windows 排除在外——把已知缺口写进 CI 而不是修掉。
新增 `scripts/filelock.py`：POSIX 走 `fcntl.flock`，Windows 走 `msvcrt.locking`，
零第三方依赖。语义差异在文件头写清了（Windows 锁字节区间、同进程不可重入），
本件「一进程一把锁」的用法不依赖可重入。

**3. `status` 以前吐原始 JSON。** 就是把 `task.json` 原样 dump，几十行字段，人想知道的三件事
一件都没回答。现在默认输出人读摘要：跑到哪了、卡在哪一环、下一步敲什么命令。
`--json` 才吐原始记录。

**4. 没有 `--json`，没法进 CI。** 全仓零命中，退出码只有 0/2/3。现在：
- 全局 `--json` 与子命令 `--json` 都认（写前写后都行，argparse 同名 dest 覆盖问题已修）
- 退出码细分：`4` 预检拒／`5` 重试用尽／`6` 越界／`7` 并发冲突／`8` 状态门拒／
  `9` 验收标准变更（保留 `2` 通用失败、`3` 需人工签字）

**5. 报错不给出路。** 以前 `task not found` 就四个字。现在新增 `AuroraError`，错误自带 `fix`：
打错 id 会列出卡集里现有的 id；没 `init` 会指向 `init`；状态门会按当前状态给出对应命令。

**6. `--resume`／`--rework` 组合反直觉。** 以前标准改过就拒跑，要人再补一个 `--rework`。
但「标准改了」机器自己看得见，没理由让人记住两个开关的组合。现在 `--resume` 自己判断：
标准变了自动按新标准重来并在日志里说明；`--rework` 降级为「标准没变但我想强制重来」。
`--rework` 单独给也当 resume 处理。

**7. `setup.py` 20 个参数平铺。** 航海隐喻（`--sailor`／`--captain`／`--mate`）和真名
（`--implement`／`--reviewer-a`）混在一起。现在分三组：常用／进阶／三个角色，
`--implement` 等真名做主名、航海名做别名，epilog 给「最小可用」一行命令和概念分层说明。
顺手修掉两处写死的「离线 50 例」（实际早已 64 例）。

自检 64 → 73 例，新增九条全部对着上面这些坑。正本与镜像同步。

**没动的**：worktree 隔离、白名单与保护路径、`cost_ceiling`、单写者锁语义、
`pending` 状态门、commit 必须交互终端、无 push/merge/部署入口、指纹对账。
实现器非零退出仍判红。

## 1.8.6 — 2026-11-23（晚）

放宽判断体验：让「挂机过夜跑个小活」真能跑完，而不可逆边界一点不动。

**根因**：`escalation` 从未进 `ready` 合取，所以「`split` 让夜间报废」是文档口径错误。真正的夜间杀手是
**评审与 `goal_check` 只在尝试循环之外跑一次**——build/test 一过就跳出循环，评审挂一次直接 `stuck`，
`max_attempts` 一次都没用上。等于「稍有不顺就报废」，正是「重装装甲车买菜」的体感来源。

- **评审与目标进循环**：每轮跑完 build＋test，过了才跑评审与 `goal_check`（测试就红时评审没意义，先省钱），
  再判这轮是否全绿；不全绿且还有次数就进下一轮跑 `fix_command`。`attempts[]` 每轮多记 `review`／`goal`。
  ⛔ 没松：`step` 非零退出仍判这轮红，实现器挂了不算过。
- **停卡也出诊断**：分歧闸抽成 `evaluate_escalation`，`attempts_exhausted` 那条早退路径也会跑一次，
  `evidence/escalation.json` 一定落盘；回执新增 `blocking_stage`（`tests_fail`／`reviews_vote`／
  `acceptance_vote`／`goal`／`violations`），人一眼看出是卡在哪一环。
- **`goal` 缺 `goal_check` 不再拒整卡**：从预检阻断降为警告，按 `ignored_no_check` 处理（goal 本来就不进裁决）。
  ⛔ 不补判通过。
- **`approval_policy: "none"`**：显式豁免独立评审，退化为单模型连续尝试。回执记 `review_waived: true`；
  卡上若仍写了 `review_commands` 记 `reviews_ignored` 警告且不执行。commit 仍要人工签字。
- **resume 补验收标准对账**（补 1.8.5 遗留缺口）：新增 `acceptance_fingerprint`（acceptance＋goal＋goal_check
  的 sha256 前缀），落 `receipt.acceptance_fingerprint`。`run --resume` 发现标准被改过就拒跑并提示；
  新增 `--rework` 明确丢弃旧 worktree 与分支、按新标准从头实现。这一条是**收紧**，不是放宽。
- 自检 60 → 64 例（评审挂掉能在卡内自愈／`approval_policy=none` 记豁免／resume 遇验收变更拒跑／`--rework` 重来）。
- 文档：SKILL.md 新增「放宽档」对照表，并修正「`split` 夜间报废」这条错误口径。

## 1.8.5 — 2026-11-23

外部素材（一次公开视频，Always-On AI Agent 的系统设计）落地两条判据，顺带修掉自检里的几个真 bug：

- **拒绝要给修法**：`preflight_refusals` 的每条阻断项都带 `fix` 字段（该补哪个字段、怎么补），`receipt.refusals[]` 与 `result.md` 逐条打印 `- fix：…`。「不合格」不再是终点，拒绝本身就是一张待办。
  另修：`save_task` 落 evidence 时，enrich 判定要求 `payload.state == "stuck"`，而 evidence 摘要自身不带 state，于是 `resume_kind`／`waiting_on` 从来没落进 `task.json`。现在由调用方把这张卡的状态传进去。
- **停因分级＋人的答复有位置**：新增 `STUCK_META`（`fix_card`／`awaiting_budget`／`rework`／`awaiting_panel`／`unknown`）与 `waiting_on` 一句话。新增 `reply` 子命令：答复落 `.aurora/tasks/<id>/reply.json`（`from`／`text`／`at`），⛔ 不写 `tasks.json`；`run --resume` 读到即注入 `$AURORA_REPLY`，`loop.log` 记明「等到了谁／裸续跑」。停在「等外部」和「做不下去」从此可分辨，续跑也不必拿同一份旧卡再跑一遍。
- **评审席预算没生效**：`panel_budget` 里 `started = time.time()` 与 `elapsed = time.monotonic() - started` 相减，得出一个巨大的负剩余时间，预算永远用不完。改为一律 `time.monotonic()`。
- **计量器越界改裁决字段**：`aurora_meter.py` 原先连 `receipt.cost_source` 一起改写成 `gateway-log`。那个字段说的是「裁决用成本从哪来」，观测来源改放 `meter.json.cost_source`，回执侧只加 `cost_observed`。
- **自检修三处假失败**：投票命令把 JSON 的双引号塞进 shell 双引号里，命令行在第一个 `"` 处被截断、票全变 unknown（改成只含单引号的 `json.dumps({...})`）；超时用例未 quote `sys.executable`，应用到带空格的 python 路径时整条命令变 exit 127；setup 的 `--implement` 与 `--sailor, --implement` 重复注册（`argparse` 直接抛错，整段用例链断掉）。
- 文档口径：草卡名统一为 `.aurora/first-sail.json`（SKILL.md 与 `setup.py` 的 help 曾写 `first-run.json`，与 README／安装说明／实际落盘不一致）。
- 自检 50 → 60 例（预检 fix／attempts 耗尽分级／答复落盘与注入／resume 记录答复来源）。

## 1.8.4 — 2026-11-23

外部代码审查（GitHub Copilot CLI 只读模式，0 高／6 中／2 低），逐条抽验后修 5 条、改 2 处文档口径：

- **提交闸补指纹对账**：`commit_task` 以前只重查路径，`ready_to_commit` 之后 worktree 再被改，照样提交没验收过的内容。现在与 `receipt.fingerprint` 比对，不等即拒（`content_changed_after_review`），要求先 `run --resume` 重验。1.7.0 装了指纹却只在记录侧用，等于装了锁没上闩。
- **`--task` 走 id 校验**：`task_dir()` 拒空值、`/`、`\\`、`..`。此前 `status`／`clean` 直接把参数拼进路径，可读到存储目录外的 `task.json`，再照它删 worktree 与分支。
- **被忽略路径进复核**：`changed_paths` 走 `ls-files --exclude-standard`，看不见 `.gitignore` 的未跟踪文件；新增 `ignored_paths()`，提交前把落在白名单外的被忽略文件拦住（`ignored_path_outside_allowlist`），只拦不提交。
- **超时输出解码**：`text=True` 下 `TimeoutExpired.stdout` 仍是 `bytes`（已在本机复现），直接进 receipt 会让 `json.dumps` 抛 TypeError，航次收不了尾。改为统一解码后截取。
- **数值字段类型校验**：`max_attempts`／`timeout_seconds`／`cost_ceiling` 给成字符串时原本在比较处抛 TypeError、主入口吐 traceback。现在在校验段直接点名。
- **`clean` 的 `branch -D` 看返回码**：删不掉不再打印 `worktree cleaned`。
- 文档口径：`resource_group` 的串行**只在同一个并行器进程内**成立（两个并行器同开各持一把锁）；安装说明补平台限制（`fcntl` 使 Windows 直接失败）。
- 自检 48 → 50 例（路径穿越被拒、改动发生在验收后 commit 被拒）。

## 1.8.2 — 2026-11-23

首读盲判（`blindread.js` ⭢ 两席外部模型无上下文作答，不同家族）：

- 第 1 席（MiniMax）：指到「角色称谓换喻密集」这一具体形状 ⭢ 删 `甲批`／`丙批` 内部代号，首句改成「约束来自卡上的验收命令与人工 commit 门」，说清受谁控制。
- 第 2 席（gpt-6.1-sol）：指到「三种可计算的分歧没列举」（读不懂）与「没有它之前不要对外说」这半句（内部口径漏进 README）⭢ 三种触发逐条列名，删那半句。
- 第 3 席（gpt-6-sol，改后版）：指到「允许路径和保护路径」无主语、「恒 0 的船长让整道闸变装饰」比喻搭不上、「独立测试与审查」是抽象名词清单 ⭢ 三处改成有施事的句子。
- 按复判规矩只判改动段，⛔ 不全文重跑（那是给评审喂疲劳）。

## 1.8.1 — 2026-11-23

- **非交互不再产半张卡**：`--yes`／非 TTY 下必填题没有默认可给，原先落成一句 `ValueError("角色没填全")`。现在直接点名缺 `--sailor`／`--captain` 并给出完整命令行，一张卡都不写。
- **草卡缺口当场点名**（`stub_gaps()`）：build/test/acceptance 仍是 TODO 时逐条列出「还缺几格，直接 init 会被前置预检拒」，⛔ 不猜命令该怎么写。
- **问话开头打印四件事**：命令而非模型名／只有船长有通过权／水手两条命令／全都能跳过。原先实现只打了一句，与 `references/首航问话.md` §一的四句话不一致。
- 文档补 `首航问话.md` 的**失效边界**（单人船／边际成本被喻体抹平／问不到承重格）与角色映射的成立理由（头衔的权威等级＝是否参与 `ready` 与运算），并给出「填完船长当场验一次船」的判据。
- 自检 46 → 48 例（草卡缺口点名、非交互点名缺参数）。

## 1.8.0 — 2026-11-23

- **首航问话**：`setup.py --interview` 按「水手／船长／大副／二副」四题把角色翻成卡字段（`card_from_roles` 纯函数，可单测），四题都能跳过、`--yes` 不提问。
- **硬边界写进代码**：只有船长进 `review_commands`（有通过权）；大副二副只进 `panel_commands`（分歧闸触发才开、只检测不裁决）。缺船长直接 `ValueError`——不给「三席全过」这种更慢更贵的默认。
- 产出草卡 `.aurora/first-sail.json`（`build/test/acceptance` 留 TODO，⛔ 不直接污染 `tasks.json`），并打印 `init --file` 的下一步。
- 新增 `references/首航问话.md`：五题脚本（含可选的「靠岸验货」`goal`＋`goal_check`）、角色→字段表、⛔ 别问清单（不问凭据、不问模型选择、不问 max_attempts）。
- 自检 43 → 46 例（角色映射、缺船长拒、草卡不污染卡集）。

## 1.7.0 — 2026-11-23

甲／乙／丙三批（外部评审 `_rev1123-cost` 挑单后全批）：

- **甲 前置预检**：`preflight_refusals` 在**建 worktree 与跑实现器之前**拒掉确定性「永远不可能 ready」的卡——缺 `implement`/`build`/`test`、`review_commands` 为空（`reviews_pass` 恒 False）、`goal` 无 `goal_check`；写 `reason: preflight_refused` 与 `refusals[]`。`max_attempts>1` 但无 `fix_command` 只警告。`dry-run` 同步打印。
- **乙 评审席串行＋盲评**：一次只开一席，`split` 立即停、两席一致即停、两席互斥即停；后席只拿 `AURORA_PANEL_SEAT`，⛔ 不拿前席 verdict。新增可选 `panel_budget`（整组秒数），超了 `panel_stop: budget_exhausted`；单席或唯一 unknown ⇒ `verdict: panel_incomplete`（⛔ 不当合议、⛔ 不当 settled）。
- **丙 执行账本＋被测指纹**：每条外部命令追加 `evidence/ledger.jsonl`（stage／command／exit／ok／timeout／elapsed／`source: live`／`counts_toward_ready`）；`receipt.fingerprint`＝worktree diff＋未跟踪内容的 sha256 前缀（⛔ 不是 commit hash），`result.md` 增 Fingerprint 行。账本不参与裁决。
- 自检 36 → 43 例（预检两例、串行一致/单席/预算、账本、指纹；`panelsplit` 改为「首席即 split ⇒ 停 1 席」，`goalmissing` 改为「预检即拒」）。
- SKILL 硬规则 18 → 21 条，任务卡字段补 `panel_budget`；诚实缺口补三条（缓存未实现／盲评靠环境隔离／指纹 512 KB 边界）。

## 1.6.0 — 2026-11-23

乙批前置（L0 卡内自迭代 + L1 分歧闸 + resume）：

- **L0 真循环**：`max_attempts` 此前全文只在 `validate_task` 出现、`run_task` 零引用——等于没有重试。现在第 1 次跑 `implement_command`，第 2 次起跑 `fix_command`（无 `fix_command` 则只试一次），每轮重跑 build＋test，逐轮记 `attempts[]`，日志打 `attempt n/m`；耗尽写 `reason: attempts_exhausted` 后 `stuck`。
- **新增可选卡字段**：`fix_command`、`panel_commands`（**≤3 席，超了校验直接拒**，成本护栏）、`flip_threshold`（≥1，默认 2）。
- **L1 分歧闸**（放在 feedback 段之前，三个 trigger 全是可计算量）：`flaky_evidence`（同一证据翻转，有 `fix_command` 时「先失败后通过」算自愈不算翻转）、`review_contradicts_tests`、`goal_contradicts_tests`。⛔ 不接受「模型觉得难」当升级理由。
- **评审席只检测、不裁决**：各席输出 `verdict: pass|fail|split`，多席不一致或任一 split ⇒ `split`，落 `evidence/escalation.json`；`panel` 永不写 `state`、不进 `ready` 合取——`split` 仍停在 `stuck`。无 `panel_commands` 时记 `no_panel`。
- **`run --resume`**：修掉「`init` 重跑丢 `worktree` 字段 ⇒ `worktree already exists`」的坏路径（实测 `run1 stuck → init → run2 exit 2`）。`resume` 复用原 worktree 与已写代码，是 `stuck` 的唯一正确续跑入口。1.2.0 里「重跑须人工 `init` 重置」一句作废。
- `receipt` 增 `attempts`／`escalation`；`result.md` 增 `Attempts: n/m`、`Escalation:` 行。
- 自检 31 → 36 例：fix 自愈、attempts 耗尽、resume 不撞 worktree、panel 检出 split 但不放行、无 panel 记 `no_panel`。
- SKILL 硬规则 16 → 18 条（改第 13 条状态门口径），补任务卡新字段说明；诚实缺口加三条（`resume` 不校验旧代码对新验收、flaky 判据粗、评审席不放行的效率损失与 L2 未实现）。

## 1.5.0 — 2026-11-23

- **单入口透传**：`aurora.py setup` / `aurora.py meter` 把参数原样交给子脚本。走 `sys.argv` 手动分发，⛔ 不塞进主讲机解析器（`REMAINDER` 在子命令后遇选项会吞参数，flag 重名会搅乱语义）。
- **opt-in 计量** `scripts/aurora_meter.py`：读网关用量日志（JSONL 或数组），按 `--id-key` 过滤、按 `--cost-key`（含 `usage.cost` 等嵌套名）取成本，写 `evidence/meter.json` + `receipt.cost_observed` + `cost_source=gateway-log`。
- 硬边：不改 `state`／`ready`／`cost`（写前写后做键快照比对，被改动就拒写）；超 `cost_ceiling` 只警告。日志格式不猜——对不上就调 key 或先 `--dry-run`。
- 自检 29 → 31 例：`aurora.py setup` 透传不自行解析参数、meter 回填且不动裁决字段。
- SKILL 硬规则 15 → 16 条；新增「计量（opt-in）」段。

## 1.4.0 — 2026-11-23

- **首次接入向导** `scripts/setup.py`（骨架照文林箧 setup.sh 的 5 段：体检／采集／探测／落地／下一步）：给一张真能跑通的 `hello-aurora` 演示卡、写 `.aurora/FIRST_RUN.md`、打印可直接粘的命令。
- 两条照抄的硬规矩：**取值只走命名参数**（防「按顺序喂答案」在插问时静默错位；`--yes` 不提问、非 TTY 自动等同 `--yes` 并明说）；**先探测再落盘**（`--dry-run` 的闸在真正写文件那层，并打印卡数计数验收）。
- 安全边：重复接入默认拒（exit 3），`--force` 才重写；旧卡集备份为 `tasks.json.bak-<时间戳>`；**保留用户自己加的卡**，只替换同名卡；卡过 `aurora.validate_task` 同一套校验。⛔ 不收凭据、不跑外部实现命令。
- 自检 26 → 29 例：干跑不落盘、落地写卡与说明、重跑拒 + `--force` 保留用户卡。

## 1.3.0 — 2026-11-23

- **并行调度**：新增 `scripts/aurora_parallel.py`（挑 `pending` 卡、`--jobs` 默认 2／上限 4、`--tasks` 指定、`--budget` 上限之和预检、按 `resource_group` 串行同组、逐卡前缀输出、末行汇总）。⛔ 不裁决、不 commit、不写 state。
- **git 串行化**：`worktree add/remove` 与 `branch -D` 包进 `.aurora/git.lock`（`flock` 阻塞），只在 git 那几百毫秒持有；跑命令时不持锁。
- **网关接口位**：所有外部命令收到 `AURORA_TASK_ID`／`AURORA_STAGE`／`AURORA_MODEL_GROUP`；新增可选卡字段 `model_group`（非空字符串校验）。本件只提供名字，不解释、不调用任何网关（magpie 等由命令侧自理）。
- 自检 22 → 26 例：异卡并行各自 worktree、真并发重叠（用起止时间戳判）、同卡第二次 `run_locked`、预算预检 `budget_refused`。
- SKILL 硬规则 14 → 15 条；新增「并行」「外部网关接口」两段；诚实缺口补并行三条（只防同 worktree 不防端口/库冲突、`--budget` 非真实计量、并行时 `--cost` 一律 0 等于成本闸关闭）。

## 1.2.0 — 2026-11-23



- **单写者锁**：`run` 在 `.aurora/tasks/<id>/.lock` 上 `flock` 非阻塞独占；拿不到即退（`run_locked`），⛔ 不改状态。
- **状态门**：只有 `pending` 能进 `run`；`stuck`／`ready_to_commit`／`committed` 一律拒（`state_gate`），重跑须人工 `init` 重置。这两条同时挡住 git hook 递归与重复调度。
- **`feedback_command`（可选）**：review 之后单独跑，产物只落 `evidence/feedback.md`，退出码不计 `ready`、不驱动状态；跑完做二次 diff 扫描，worktree 内任何新写入记 `feedback_side_effect` 并阻断。
- **commit 人机门**：`--yes` 之外还要求交互终端；非交互调用须 `AURORA_MANUAL_COMMIT=1`（人工当次签字）。`--yes` 不再是可在 cron 里预置的标志位。
- 自检由 16 例扩到 22 例（新增：非交互 commit 拒、状态门、锁、反馈副作用、反馈非零退出不阻断）。
- SKILL 硬规则扩到 14 条；README／README.en 同步；诚实缺口改写（触发层前置件已齐，可接只调 `run`/`status`/`dry-run` 的触发器）。

## 1.1.0 — 2026-11-23

- 加可选目标层：`goal`（人读终局）＋`goal_check`（外部命令）。`goal_check` 在 review 之后跑，退出码并入 `ready` 合取，退出码与输出摘要写进 `receipt.json`。
- 真值表进硬规则：任一必需证据失败即 `stuck`；PASS 不得补偿 FAIL；声明 `goal` 却无 `goal_check` ＝ `missing_check` ＝ 失败。
- `dry-run` 打目标层缺失/未声明的提示；任务卡六问自检模板与 `judgment_cases` 降级说明写进 SKILL（不新增子命令、不新增顶层判据字段）。
- `alternative_route.md` 限定写任务目录、不进裁决（写进 worktree 会被 `outside_allowlist` 阻断）。
- 自检加 5 例（goal_check 通过／失败／缺失三种走向＋receipt 留证）。
- 改动依据：两席外部独立评审指出「acceptance 从未接线」为本病根；本版只做接线，不做 P2/P3/P4/P5 概念扩充。

## 1.0.0 — 2026-11-22

- Created the independent `天明渡Aurora` skill.
- Added the `aurora-crossing` CLI entrypoint.
- Added isolated worktrees, temporary branches, task states, hard limits, allowlists, and protected paths.
- Added auditable JSON/Markdown receipts.
- Added offline selftests and negative cases.

