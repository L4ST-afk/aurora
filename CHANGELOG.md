# Changelog

## 未发版 · CI（2026-11-23）

- **新**：`.github/workflows/selftest.yml` —— 此前本仓没有任何 CI，50 例自检只在本机手动跑。现在 Linux 与 macOS 各配 Python 3.11／3.12 跑 `scripts/selftest.py`（Windows 不在矩阵内：`fcntl.flock` 是 Unix 专有，口径见 `安装说明.md` 的平台限制段），另跑一条命令行面算术：`--help` 必须退出 0，`status` 缺 `--task` 必须退出非 0（不许半写卡片）。
- **加**：工作流级 `permissions: contents: read`、`concurrency` 取消同分支旧跑、单作业 15 分钟时限、第三方 action pin 到 commit SHA。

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

